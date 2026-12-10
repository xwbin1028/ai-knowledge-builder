"""
商品名称确认服务.

职责: 从问题与历史中确认标准商品名, 必要时生成反问.
边界: 不负责向量检索与答案生成.
"""
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import JsonOutputParser

from app.constants.item_name_constants import (
    ITEM_NAME_CANDIDATE_THRESHOLD,
    ITEM_NAME_CONFIRM_THRESHOLD,
    ITEM_NAME_OPTIONS_TOPK,
)
from app.constants.prompt_constants import PROMPT_REWRITTEN_QUERY_AND_ITEM_NAMES
from app.infra.llm.providers import llm_provider
from app.infra.persistence.history_repository import history_repository
from app.infra.vectorstore.milvus_gateway import milvus_gateway
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.load_prompt import load_prompt
from app.shared.runtime.logger import function_log, logger

# item_name 检索参数
_CANDIDATE_LIMIT: int = 10
_RESULT_LIMIT: int = 5


@function_log(func_name="确认商品名称", return_names=["state"])
def confirm_item_name(state: QueryGraphState) -> QueryGraphState:
    """
    确认商品名称.

    业务逻辑:
        1. 读取并校验 session_id 与 original_query
        2. 查询有效历史对话
        3. 调模型识别 item_names 并改写问题
        4. 在 Milvus 中检索候选商品名
        5. 按阈值选出确认列表或可选列表
        6. 回写 state 并保存 user 聊天记录

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入 item_names 或 answer 的状态.

    Raises:
        ValueError: session_id 或 original_query 为空.
        RuntimeError: 模型调用或 Milvus 检索失败.
    """
    # 1. 读取并校验 session_id 与 original_query
    session_id, original_query = get_confirm_input(state)

    # 2. 查询有效历史对话
    history_list: list[dict[str, Any]] = get_valid_history(session_id)

    # 3. 调模型识别 item_names 并改写问题
    llm_result: dict[str, Any] = recognize_item_names(history_list, original_query)
    model_item_names: list[str] = normalize_item_names(llm_result.get("item_names"))
    rewritten_query: str = str(llm_result.get("rewritten_query") or original_query)

    # 4. 在 Milvus 中检索候选商品名
    milvus_result: dict[str, list[dict[str, Any]]] = search_item_names(model_item_names)

    # 5. 按阈值选出确认列表或可选列表
    selected_item_names: dict[str, list[str]] = select_item_names(milvus_result)

    # 6. 回写 state 并保存 user 聊天记录
    apply_item_name_result(state, selected_item_names, rewritten_query)
    save_user_message(
        session_id=session_id,
        original_query=original_query,
        rewritten_query=rewritten_query,
        item_names=state.get("item_names", []),
    )
    return state


def get_confirm_input(state: QueryGraphState) -> tuple[str, str]:
    """
    校验并返回 session_id 与 original_query.

    Args:
        state: 查询流程状态.

    Returns:
        tuple[str, str]: 会话 ID 与原始问题.

    Raises:
        ValueError: session_id 或 original_query 为空.
    """
    session_id: str = str(state.get("session_id") or "").strip()
    original_query: str = str(state.get("original_query") or "").strip()
    if not session_id or not original_query:
        raise business_error(ValueError, session_id, "session_id 或 original_query 为空")
    return session_id, original_query


def get_valid_history(session_id: str) -> list[dict[str, Any]]:
    """
    获取带商品名称的 user 历史记录.

    Args:
        session_id: 会话 ID.

    Returns:
        list[dict[str, Any]]: 有效历史记录.
    """
    recent_list: list[dict[str, Any]] = history_repository.list_recent(
        session_id=session_id,
        limit=20,
    )
    valid_list: list[dict[str, Any]] = [
        message
        for message in recent_list
        if message.get("item_names") and message.get("role") == "user"
    ]
    logger.info(
        f"[提示] session_id={session_id} | 历史记录过滤完成 "
        f"| total={len(recent_list)} | valid={len(valid_list)}"
    )
    return valid_list


def recognize_item_names(history_list: list[dict[str, Any]], original_query: str) -> dict[str, Any]:
    """
    调模型识别商品名称并改写问题.

    Args:
        history_list: 有效历史记录.
        original_query: 原始问题.

    Returns:
        dict[str, Any]: 包含 item_names 与 rewritten_query 的字典.

    Raises:
        RuntimeError: 模型调用失败.
    """
    llm_client = llm_provider.chat(json_mode=True)
    history_lines: list[str] = [
        f"{index}, 原始问题: {message.get('text')}, "
        f"重写后的问题: {message.get('rewritten_query')}, "
        f"关联的 item_name: {message.get('item_names')}"
        for index, message in enumerate(history_list, start=1)
    ]
    history_text: str = "\n".join(history_lines) or "没有有效聊天记录!!"
    prompt_text: str = load_prompt(
        PROMPT_REWRITTEN_QUERY_AND_ITEM_NAMES,
        history_text=history_text,
        query=original_query,
    )
    chains = llm_client | JsonOutputParser()
    try:
        result: dict[str, Any] = chains.invoke([HumanMessage(content=prompt_text)])
    except Exception as exc:
        raise business_error(RuntimeError, "", "商品名称识别失败", error=exc) from exc

    if not isinstance(result, dict):
        raise business_error(RuntimeError, "", "商品名称识别返回格式非法")
    result.setdefault("rewritten_query", original_query)
    result.setdefault("item_names", [])
    logger.info(f"[提示] 商品名称识别完成 | item_names={result.get('item_names')}")
    return result


def normalize_item_names(raw_item_names: Any) -> list[str]:
    """把模型返回的 item_names 统一成字符串列表."""
    if not isinstance(raw_item_names, list):
        raw_item_names = [raw_item_names]
    return [str(item_name).strip() for item_name in raw_item_names if str(item_name).strip()]


def search_item_names(model_item_names: list[str]) -> dict[str, list[dict[str, Any]]]:
    """
    用模型识别的 item_name 检索数据库中关联的商品名.

    Args:
        model_item_names: 模型识别的商品名称列表.

    Returns:
        dict[str, list[dict[str, Any]]]: 模型商品名到候选商品名列表.
    """
    search_result: dict[str, list[dict[str, Any]]] = {}
    for model_item_name in model_item_names:
        try:
            embed_result = llm_provider.embed_texts([model_item_name])
            dense_vector = embed_result["dense"][0]
            sparse_vector = embed_result["sparse"][0]
        except Exception as exc:
            raise business_error(
                RuntimeError, "", "商品名称向量生成失败", item_name=model_item_name, error=exc
            ) from exc

        reqs = milvus_gateway.create_requests(
            dense_vector=dense_vector,
            sparse_vector=sparse_vector,
            limit=_CANDIDATE_LIMIT,
        )
        resp = milvus_gateway.hybrid_search(
            collection_name=milvus_gateway.chunks_collection,
            reqs=reqs,
            ranker_weights=(0.5, 0.5),
            norm_score=True,
            limit=_RESULT_LIMIT,
        )
        if not resp or not resp[0]:
            logger.warning(f"[警告] item_name={model_item_name} | 未检索到关联商品")
            continue

        candidate_list: list[dict[str, Any]] = [
            {
                "item_name": item.get("entity", {}).get("item_name"),
                "score": item.get("distance", 0.0),
            }
            for item in resp[0]
        ]
        search_result[model_item_name] = candidate_list
        logger.debug(
            f"[调试] item_name={model_item_name} | 候选数={len(candidate_list)}"
        )
    return search_result


def select_item_names(milvus_result: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    """
    按分数阈值选出确认列表和可选列表.

    Args:
        milvus_result: 模型商品名到候选商品名列表.

    Returns:
        dict[str, list[str]]: confirmed_item_name_list 与 optional_item_name_list.
    """
    confirmed_list: list[str] = []
    optional_list: list[str] = []

    for candidate_item_list in milvus_result.values():
        confirmed_candidates: list[dict[str, Any]] = [
            item
            for item in candidate_item_list
            if item.get("score", 0.0) > ITEM_NAME_CONFIRM_THRESHOLD
        ]
        if confirmed_candidates:
            confirmed_list.append(confirmed_candidates[0].get("item_name"))
            continue

        optional_candidates: list[dict[str, Any]] = [
            item
            for item in candidate_item_list
            if ITEM_NAME_CANDIDATE_THRESHOLD < item.get("score", 0.0) < ITEM_NAME_CONFIRM_THRESHOLD
        ]
        if optional_candidates:
            optional_list.extend(
                item.get("item_name")
                for item in optional_candidates[:ITEM_NAME_OPTIONS_TOPK]
            )

    return {
        "confirmed_item_name_list": [name for name in confirmed_list if name],
        "optional_item_name_list": [name for name in optional_list if name],
    }


def apply_item_name_result(
    state: QueryGraphState,
    selected_item_names: dict[str, list[str]],
    rewritten_query: str,
) -> None:
    """
    把确认结果写入 state.

    Args:
        state: 查询流程状态.
        selected_item_names: 确认列表与可选列表.
        rewritten_query: 改写后的问题.
    """
    confirmed_list: list[str] = selected_item_names.get("confirmed_item_name_list", [])
    optional_list: list[str] = selected_item_names.get("optional_item_name_list", [])

    if confirmed_list:
        state["item_names"] = confirmed_list
        state["rewritten_query"] = rewritten_query
        return

    if optional_list:
        state["answer"] = (
            f"没有明确的主体名,但是有相似的:{','.join(optional_list)},"
            "请您确定后,再次提问题!"
        )
        return

    state["answer"] = "没有任何可匹配的主体名,请确认后,再次提问!"


def save_user_message(
    session_id: str,
    original_query: str,
    rewritten_query: str,
    item_names: list[str],
) -> None:
    """保存本次 user 聊天记录."""
    history_repository.save_message(
        session_id=session_id,
        role="user",
        text=original_query,
        rewritten_query=rewritten_query,
        item_names=item_names,
        image_urls=[],
    )
    logger.info(
        f"[提示] session_id={session_id} | user 聊天记录已保存 "
        f"| valid={bool(item_names)}"
    )
