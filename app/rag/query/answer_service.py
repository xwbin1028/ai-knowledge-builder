"""
答案生成服务.

职责: 用问题 历史与重排文档生成答案, 流式推送并保存 assistant 历史记录.
边界: 不负责检索与重排.
"""
import re
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser

from app.constants.file_constants import SUPPORTED_IMAGE_SUFFIXES
from app.constants.prompt_constants import PROMPT_ANSWER_OUT
from app.infra.llm.providers import llm_provider
from app.infra.persistence.history_repository import history_repository
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.load_prompt import load_prompt
from app.shared.runtime.logger import function_log, logger
from app.shared.utils.sse_utils import SSEEvent, push_to_session

_IMAGE_URL_PATTERN = re.compile(r"!\[.*?\]\((.*?)\)")
_WEB_IMAGE_SUFFIXES: tuple[str, ...] = (*SUPPORTED_IMAGE_SUFFIXES, ".svg")


@function_log(func_name="生成最终答案", return_names=["state"])
def generate_answer(state: QueryGraphState) -> dict[str, Any]:
    """
    生成最终答案.

    业务逻辑:
        1. 判断是否已有前置答案
        2. 有主体时调模型生成答案
        3. 提取答案引用的图片地址
        4. 保存 assistant 历史记录
        5. 返回答案相关字段

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 只包含答案相关字段的局部状态.
    """
    # 1. 判断是否已有前置答案
    if state.get("item_names"):
        # 2. 有主体时调模型生成答案
        state["answer"] = generate_answer_text(state)
        # 3. 提取答案引用的图片地址
        state["image_urls"] = extract_image_urls(state.get("reranked_docs", []))
    elif not state.get("answer"):
        state["answer"] = "没有可用的商品信息, 请补充商品名称后重试."

    # 4. 保存 assistant 历史记录
    save_assistant_message(state)

    # 5. 返回答案相关字段
    return {
        "session_id": state.get("session_id"),
        "answer": state.get("answer", ""),
        "image_urls": state.get("image_urls", []),
        "is_stream": state.get("is_stream"),
    }


def generate_answer_text(state: QueryGraphState) -> str:
    """
    调模型生成答案, 流式时推送增量.

    Args:
        state: 查询流程状态.

    Returns:
        str: 完整答案.
    """
    session_id: str = str(state.get("session_id", ""))
    llm_client = llm_provider.chat()
    prompt_text: str = build_answer_prompt(state)
    messages = [HumanMessage(content=prompt_text)]
    chain = llm_client | StrOutputParser()

    answer: str = ""
    if state.get("is_stream"):
        for chunk in chain.stream(messages):
            push_to_session(session_id, SSEEvent.DELTA, {"delta": chunk})
            answer += chunk
    else:
        answer = chain.invoke(messages)
    logger.info(f"[提示] session_id={session_id} | 答案生成完成 | len={len(answer)}")
    return answer


def build_answer_prompt(state: QueryGraphState) -> str:
    """
    组装 answer_out 提示词.

    Args:
        state: 查询流程状态.

    Returns:
        str: 渲染后的提示词.
    """
    question: str = str(state.get("rewritten_query") or state.get("original_query") or "")
    item_names: list[str] = state.get("item_names", [])
    history_text: str = build_history_text(str(state.get("session_id", "")))
    context: str = build_context_text(state.get("reranked_docs", []))
    return load_prompt(
        PROMPT_ANSWER_OUT,
        context=context,
        history=history_text,
        item_names=item_names,
        question=question,
    )


def build_history_text(session_id: str) -> str:
    """
    格式化最近的历史对话, 跳过本次提问.

    Args:
        session_id: 会话 ID.

    Returns:
        str: 历史对话文本.
    """
    message_list = history_repository.list_recent(session_id=session_id, limit=20)
    if message_list and message_list[-1].get("role") == "user":
        message_list = message_list[:-1]
    if not message_list:
        return "当前会话没有有效的聊天记录!!"

    history_lines: list[str] = []
    round_index = 1
    for index in range(0, len(message_list) - 1, 2):
        user_message = message_list[index]
        assistant_message = message_list[index + 1]
        if user_message.get("role") != "user" or assistant_message.get("role") != "assistant":
            continue
        history_lines.append(
            f"第{round_index}轮对话:"
            f"[本轮提问] 原始提问: {user_message.get('text')} "
            f"重写后的问题: {user_message.get('rewritten_query')} "
            f"关联的主体: {user_message.get('item_names')}\n"
            f"[本轮回答] 回答内容: {assistant_message.get('text')} "
            f"关联的主体: {assistant_message.get('item_names')}\n"
        )
        round_index += 1
    return "\n".join(history_lines) or "当前会话没有有效的聊天记录!!"


def build_context_text(reranked_docs: list[dict]) -> str:
    """
    把重排文档拼成提示词参考内容.

    Args:
        reranked_docs: 重排后的文档.

    Returns:
        str: 参考内容文本.
    """
    context_lines: list[str] = []
    for chunk in reranked_docs:
        source: str = "联网检索" if chunk.get("type") == "web" else "本地向量库"
        context_lines.append(
            f"1.来源: {source} "
            f"2. 内容标题: {chunk.get('title')} "
            f"3. 内容置信度: {chunk.get('score')} "
            f"4. 内容: {chunk.get('content')}"
        )
    return "\n\n".join(context_lines)


def extract_image_urls(reranked_docs: list[dict]) -> list[str]:
    """
    从重排文档中提取图片地址.

    Args:
        reranked_docs: 重排后的文档.

    Returns:
        list[str]: 图片地址列表.
    """
    image_urls: list[str] = []
    for chunk in reranked_docs:
        if chunk.get("type") == "web":
            url: str = str(chunk.get("url") or "")
            if url.lower().endswith(_WEB_IMAGE_SUFFIXES):
                image_urls.append(url)
            continue

        content: str = str(chunk.get("content") or "")
        image_urls.extend(_IMAGE_URL_PATTERN.findall(content))
    return image_urls


def save_assistant_message(state: QueryGraphState) -> None:
    """保存 assistant 聊天记录."""
    task_id: str = str(state.get("session_id", ""))
    history_repository.save_message(
        session_id=task_id,
        role="assistant",
        text=str(state.get("answer", "")),
        rewritten_query=str(state.get("rewritten_query") or ""),
        item_names=state.get("item_names", []),
        image_urls=state.get("image_urls", []),
    )
    logger.info(f"[提示] session_id={task_id} | assistant 历史记录已保存")
