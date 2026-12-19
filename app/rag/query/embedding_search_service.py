"""
向量混合检索服务.

职责: 用改写后的问题在 Milvus 中做稠密加稀疏混合检索, 并归一化切片.
边界: 不负责 HyDE 与最终重排.
"""
from typing import Any

from pymilvus import AnnSearchRequest

from app.infra.llm.providers import llm_provider
from app.infra.vectorstore.milvus_gateway import milvus_gateway
from app.process.query.agent.state import QueryGraphState
from app.shared.config.common import env_int
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.logger import function_log, logger
from app.shared.runtime.observability import observe, update_current_span

# 混合检索参数 (批次三调优甜蜜点: 18 / 9, 兼顾多主题召回与本地 CPU 重排延迟)
_RANKER_WEIGHTS: tuple[float, float] = (0.5, 0.5)
_CANDIDATE_LIMIT: int = env_int("SEARCH_CANDIDATE_LIMIT", 18)
_RESULT_LIMIT: int = env_int("SEARCH_RESULT_LIMIT", 9)
_OUTPUT_FIELDS: list[str] = [
    "chunk_id",
    "title",
    "parent_title",
    "part",
    "file_title",
    "item_name",
    "content",
]


def search_by_embedding(state: QueryGraphState) -> QueryGraphState:
    """
    向量混合检索.

    业务逻辑:
        1. 获取并校验 rewritten_query 与 item_names
        2. 生成查询的稠密与稀疏向量
        3. 在 Milvus 中做混合检索
        4. 归一化检索结果并回写 embedding_chunks
        5. 返回 state

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入 embedding_chunks 的状态.

    Raises:
        ValueError: 检索输入为空.
        RuntimeError: 向量生成或 Milvus 检索失败.
    """
    # 1. 获取并校验 rewritten_query 与 item_names
    rewritten_query, item_names = get_query_input(state)

    # 2. 生成查询的稠密与稀疏向量
    dense_vector, sparse_vector = embed_query(rewritten_query, item_names)

    # 3. 在 Milvus 中做混合检索
    milvus_result = hybrid_search_chunks(item_names, dense_vector, sparse_vector)
    if not milvus_result:
        logger.warning(
            f"[警告] session_id={state.get('session_id', '')} | 向量检索无结果 "
            f"| item_names={item_names}"
        )
        return state

    # 4. 归一化检索结果并回写 embedding_chunks
    state["embedding_chunks"] = normalize_chunks(milvus_result)

    # 5. 返回 state
    return state


def get_query_input(state: QueryGraphState) -> tuple[str, list[str]]:
    """
    获取并校验检索输入.

    Args:
        state: 查询流程状态.

    Returns:
        tuple[str, list[str]]: 改写后的问题与商品名称列表.

    Raises:
        ValueError: rewritten_query 或 item_names 为空.
    """
    session_id: str = str(state.get("session_id", ""))
    rewritten_query: str = str(state.get("rewritten_query") or "").strip()
    item_names: list[str] = state.get("item_names") or []

    if not rewritten_query:
        raise business_error(ValueError, session_id, "rewritten_query 为空")
    if not item_names:
        raise business_error(ValueError, session_id, "item_names 为空")
    return rewritten_query, item_names


def embed_query(
    rewritten_query: str,
    item_names: list[str],
) -> tuple[list[float], dict[int, float]]:
    """
    生成查询的稠密与稀疏向量.

    Args:
        rewritten_query: 改写后的问题.
        item_names: 商品名称列表, 只用于异常上下文.

    Returns:
        tuple[list[float], dict[int, float]]: 稠密向量与稀疏向量.

    Raises:
        RuntimeError: 模型返回的向量数量或维度不匹配.
    """
    try:
        result = llm_provider.embed_texts([rewritten_query])
    except Exception as exc:
        raise business_error(
            RuntimeError, "", "查询向量生成失败", item_names=item_names, error=exc
        ) from exc

    dense_list: list[Any] = result.get("dense") or []
    sparse_list: list[Any] = result.get("sparse") or []
    if not dense_list or not sparse_list:
        raise business_error(RuntimeError, "", "查询向量生成失败", item_names=item_names)
    return dense_list[0], sparse_list[0]


@observe(
    name="milvus-hybrid-search",
    as_type="retriever",
    capture_input=False,
    capture_output=False,
)
def hybrid_search_chunks(
    item_names: list[str],
    dense_vector: list[float],
    sparse_vector: dict[int, float],
) -> list[dict[str, Any]]:
    """
    执行 Milvus 稠密加稀疏混合检索.

    Args:
        item_names: 商品名称列表, 作为过滤条件.
        dense_vector: 稠密查询向量.
        sparse_vector: 稀疏查询向量.

    Returns:
        list[dict[str, Any]]: 检索命中的切片, 无结果时为空列表.
    """
    expr: str = f"item_name in {item_names}"
    update_current_span(
        input={
            "collection": milvus_gateway.chunks_collection,
            "expr": expr,
            "item_names": item_names,
            "candidate_limit": _CANDIDATE_LIMIT,
            "result_limit": _RESULT_LIMIT,
        }
    )
    reqs: list[AnnSearchRequest] = milvus_gateway.create_requests(
        dense_vector=dense_vector,
        sparse_vector=sparse_vector,
        expr=expr,
        limit=_CANDIDATE_LIMIT,
    )
    resp = milvus_gateway.hybrid_search(
        collection_name=milvus_gateway.chunks_collection,
        reqs=reqs,
        ranker_weights=_RANKER_WEIGHTS,
        norm_score=True,
        limit=_RESULT_LIMIT,
        output_fields=_OUTPUT_FIELDS,
    )
    if not resp or not resp[0]:
        update_current_span(output={"hit_count": 0, "hits": []})
        return []
    hits: list[dict[str, Any]] = resp[0]
    update_current_span(
        output={
            "hit_count": len(hits),
            "hits": [
                {
                    "chunk_id": (item.get("entity") or {}).get("chunk_id"),
                    "title": (item.get("entity") or {}).get("title"),
                    "score": round(float(item.get("distance") or 0.0), 4),
                }
                for item in hits
            ],
        }
    )
    logger.info(f"[提示] 向量检索完成 | count={len(hits)}")
    return hits


def normalize_chunks(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    把 Milvus 返回结构归一化为切片字典.

    Args:
        chunks: Milvus 检索结果.

    Returns:
        list[dict[str, Any]]: 统一字段的切片列表.
    """
    normalized_list: list[dict[str, Any]] = []
    for chunk in chunks:
        entity: dict[str, Any] = chunk.get("entity", {}) or {}
        normalized_list.append(
            {
                "chunk_id": entity.get("chunk_id"),
                "score": chunk.get("distance", 0.0),
                "title": entity.get("title"),
                "parent_title": entity.get("parent_title"),
                "part": entity.get("part"),
                "file_title": entity.get("file_title"),
                "item_name": entity.get("item_name"),
                "content": entity.get("content"),
                "type": "milvus",
            }
        )
    logger.info(f"[提示] 检索结果归一化完成 | count={len(normalized_list)}")
    return normalized_list
