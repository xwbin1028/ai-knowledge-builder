"""
RRF 融合服务.

职责: 合并多路检索结果, 用 RRF 消除不同来源的分数差异.
边界: 不负责单路检索与最终重排.
"""
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger


@function_log(func_name="RRF 融合检索结果", return_names=["state"])
def fuse_by_rrf(state: QueryGraphState) -> QueryGraphState:
    """
    RRF 融合检索结果.

    待实现:
        1. 合并向量 HyDE 与网络搜索的文档
        2. 按名次计算 RRF 分数
        3. 取综合排名最高的 Top 10
        4. 回写 rrf_chunks

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 原样返回, 当前未实现.
    """
    session_id: str = str(state.get("session_id", ""))
    logger.warning(f"[警告] session_id={session_id} | RRF 融合未实现, 跳过")
    return state
