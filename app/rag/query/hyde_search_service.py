"""
HyDE 检索服务.

职责: 先用 LLM 生成假设性答案, 再用假设性答案做向量混合检索.
边界: 不负责问题改写与最终重排.
"""
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser

from app.constants.prompt_constants import PROMPT_HYDE
from app.infra.llm.providers import llm_provider
from app.process.query.agent.state import QueryGraphState
from app.rag.query.embedding_search_service import (
    get_query_input,
    hybrid_search_chunks,
    normalize_chunks,
)
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.load_prompt import load_prompt
from app.shared.runtime.logger import function_log, logger


@function_log(func_name="HyDE 混合检索", return_names=["state"])
def search_by_hyde(state: QueryGraphState) -> QueryGraphState:
    """
    HyDE 混合检索.

    业务逻辑:
        1. 获取并校验 rewritten_query 与 item_names
        2. 调 LLM 生成假设性答案
        3. 用假设性答案生成查询向量
        4. 在 Milvus 中做混合检索
        5. 归一化结果并回写 hyde_embedding_chunks

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入 hyde_embedding_chunks 的状态.

    Raises:
        ValueError: 检索输入为空.
        RuntimeError: 模型调用或 Milvus 检索失败.
    """
    # 1. 获取并校验 rewritten_query 与 item_names
    rewritten_query, item_names = get_query_input(state)

    # 2. 调 LLM 生成假设性答案
    hyde_answer: str = generate_hyde_answer(rewritten_query)

    # 3. 用假设性答案生成查询向量
    dense_vector, sparse_vector = embed_hyde_query(rewritten_query, hyde_answer)

    # 4. 在 Milvus 中做混合检索
    milvus_result = hybrid_search_chunks(item_names, dense_vector, sparse_vector)
    if not milvus_result:
        logger.warning(
            f"[警告] session_id={state.get('session_id', '')} | HyDE 检索无结果 "
            f"| item_names={item_names}"
        )
        return state

    # 5. 归一化结果并回写 hyde_embedding_chunks
    state["hyde_embedding_chunks"] = normalize_chunks(milvus_result)
    return state


def generate_hyde_answer(rewritten_query: str) -> str:
    """
    调 LLM 生成假设性答案.

    Args:
        rewritten_query: 改写后的问题.

    Returns:
        str: 假设性答案.

    Raises:
        RuntimeError: 模型调用失败.
    """
    llm_client = llm_provider.chat()
    hyde_prompt: str = load_prompt(PROMPT_HYDE, rewritten_query=rewritten_query)
    chain = llm_client | StrOutputParser()
    try:
        hyde_answer: str = chain.invoke([HumanMessage(content=hyde_prompt)])
    except Exception as exc:
        raise business_error(RuntimeError, "", "HyDE 答案生成失败", error=exc) from exc

    hyde_answer = hyde_answer.strip()
    if not hyde_answer:
        logger.warning("[警告] HyDE 答案为空, 用原问题兜底")
        return rewritten_query
    return hyde_answer


def embed_hyde_query(
    rewritten_query: str,
    hyde_answer: str,
) -> tuple[list[float], dict[int, float]]:
    """
    用原问题加假设性答案生成查询向量.

    Args:
        rewritten_query: 改写后的问题.
        hyde_answer: 假设性答案.

    Returns:
        tuple[list[float], dict[int, float]]: 稠密向量与稀疏向量.

    Raises:
        RuntimeError: 模型返回的向量数量不足.
    """
    try:
        result = llm_provider.embed_texts([f"{rewritten_query}:{hyde_answer}"])
    except Exception as exc:
        raise business_error(RuntimeError, "", "HyDE 查询向量生成失败", error=exc) from exc

    dense_list: list[Any] = result.get("dense") or []
    sparse_list: list[Any] = result.get("sparse") or []
    if not dense_list or not sparse_list:
        raise business_error(RuntimeError, "", "HyDE 查询向量生成失败")
    return dense_list[0], sparse_list[0]
