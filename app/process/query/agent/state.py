"""
查询流程状态.

QueryGraphState 定义查询链路流转的字段, 默认模板与工厂方法保证会话间隔离.
"""
import copy
from typing import Any, TypedDict


class QueryGraphState(TypedDict):
    """查询流程状态, 字段只增不改名."""

    session_id: str                      # 会话唯一标识
    original_query: str                  # 用户原始问题

    # 检索过程中的中间数据
    embedding_chunks: list[dict[str, Any]]       # 普通向量检索切片
    hyde_embedding_chunks: list[dict[str, Any]]  # HyDE 检索切片
    web_search_docs: list[dict[str, Any]]        # 网络搜索文档

    # 排序过程中的数据
    rrf_chunks: list[dict[str, Any]]     # RRF 融合后的切片
    reranked_docs: list[dict[str, Any]]  # 重排后的最终文档

    # 生成过程中的数据
    prompt: str                          # 组装好的 Prompt
    answer: str                          # 最终答案

    # 辅助信息
    item_names: list[str]                # 提取出的商品名称
    rewritten_query: str                 # 改写后的问题
    history: list[dict[str, Any]]        # 历史对话记录
    is_stream: bool                      # 是否流式输出
    image_urls: list[str]                # 答案引用的图片链接


QUERY_GRAPH_DEFAULT_STATE: QueryGraphState = {
    "session_id": "",
    "original_query": "",
    "embedding_chunks": [],
    "hyde_embedding_chunks": [],
    "web_search_docs": [],
    "rrf_chunks": [],
    "reranked_docs": [],
    "prompt": "",
    "answer": "",
    "item_names": [],
    "rewritten_query": "",
    "history": [],
    "is_stream": False,
    "image_urls": [],
}


def create_query_default_state(**overrides: Any) -> QueryGraphState:
    """
    创建带初始值的查询状态.

    深拷贝默认模板, 避免会话间共享可变对象.

    Args:
        **overrides: 需要覆盖的字段.

    Returns:
        QueryGraphState: 新状态.
    """
    new_state: QueryGraphState = copy.deepcopy(QUERY_GRAPH_DEFAULT_STATE)
    new_state.update(overrides)
    return new_state


def get_query_default_state() -> QueryGraphState:
    """
    创建完全默认的查询状态.

    Returns:
        QueryGraphState: 新状态.
    """
    return create_query_default_state()


def copy_query_state(state: QueryGraphState, **overrides: Any) -> QueryGraphState:
    """
    复制现有查询状态并覆盖字段.

    Args:
        state: 原状态.
        **overrides: 需要覆盖的字段.

    Returns:
        QueryGraphState: 新状态, 不污染原数据.
    """
    new_state: QueryGraphState = copy.deepcopy(state)
    new_state.update(overrides)
    return new_state
