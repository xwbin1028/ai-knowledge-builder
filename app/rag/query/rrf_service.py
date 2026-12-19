"""
RRF 融合服务.

职责: 合并向量检索与 HyDE 检索结果, 用 RRF 消除不同来源的分数差异.
边界: 不负责单路检索与最终重排.
"""
from app.constants.rrf_constants import (
    NODE_RRF_K,
    NODE_RRF_TOP_K,
    NODE_RRF_WEIGHT_EMBEDDING,
    NODE_RRF_WEIGHT_HYDE,
)
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger
from app.shared.runtime.observability import observe, update_current_span


@observe(
    name="rrf-fusion",
    as_type="span",
    capture_input=False,
    capture_output=False,
)
def fuse_by_rrf(state: QueryGraphState) -> QueryGraphState:
    """
    RRF 融合检索结果.

    业务逻辑:
        1. 取两路检索结果
        2. 按权重和名次计算 RRF 分数
        3. 去重 排序并截取 Top-K
        4. 回写 rrf_chunks

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入 rrf_chunks 的状态.
    """
    # 1. 取两路检索结果
    session_id: str = str(state.get("session_id", ""))
    embedding_chunks: list[dict] = state.get("embedding_chunks", [])
    hyde_chunks: list[dict] = state.get("hyde_embedding_chunks", [])
    update_current_span(
        input={
            "embedding_count": len(embedding_chunks),
            "hyde_count": len(hyde_chunks),
            "top_k": NODE_RRF_TOP_K,
        }
    )
    if not embedding_chunks and not hyde_chunks:
        logger.warning(f"[警告] session_id={session_id} | 两路检索都为空, 跳过 RRF")
        state["rrf_chunks"] = []
        update_current_span(output={"rrf_count": 0, "rrf_chunks": []})
        return state

    # 2. 按权重和名次计算 RRF 分数
    result_groups: list[tuple[float, list[dict]]] = [
        (NODE_RRF_WEIGHT_EMBEDDING, embedding_chunks),
        (NODE_RRF_WEIGHT_HYDE, hyde_chunks),
    ]

    # 3. 去重 排序并截取 Top-K
    fused_chunks = reciprocal_rank_fusion(result_groups)
    state["rrf_chunks"] = fused_chunks
    update_current_span(
        output={
            "rrf_count": len(fused_chunks),
            "rrf_chunks": [
                {
                    "chunk_id": chunk.get("chunk_id"),
                    "title": chunk.get("title"),
                    "score": round(float(chunk.get("score") or 0.0), 6),
                }
                for chunk in fused_chunks
            ],
        }
    )
    logger.info(
        f"[提示] session_id={session_id} | RRF 融合完成 "
        f"| count={len(fused_chunks)}"
    )

    # 4. 返回 state
    return state


def reciprocal_rank_fusion(
    result_groups: list[tuple[float, list[dict]]],
) -> list[dict]:
    """
    执行加权 RRF 融合.

    Args:
        result_groups: 每项为 权重 与 该路文档列表.

    Returns:
        list[dict]: 融合后的文档列表.
    """
    score_map: dict[str, float] = {}
    chunk_map: dict[str, dict] = {}

    for weight, chunk_list in result_groups:
        for rank, chunk in enumerate(chunk_list, start=1):
            chunk_id: str = str(chunk.get("chunk_id"))
            chunk_map[chunk_id] = chunk
            score_map[chunk_id] = score_map.get(chunk_id, 0.0) + weight / (
                NODE_RRF_K + rank
            )

    fused_chunks: list[dict] = []
    for chunk_id, chunk in chunk_map.items():
        chunk["score"] = score_map.get(chunk_id, 0.0)
        fused_chunks.append(chunk)

    fused_chunks.sort(key=lambda item: item.get("score", 0.0), reverse=True)
    return fused_chunks[:NODE_RRF_TOP_K]
