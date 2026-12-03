"""
重排序服务.

职责: 用 BGE Reranker 对融合后的文档做相关性重排.
边界: 不负责多路召回与 RRF 融合.
"""
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger


@function_log(func_name="重排检索文档", return_names=["state"])
def rerank_documents(state: QueryGraphState) -> QueryGraphState:
    """
    重排检索文档.

    待实现:
        1. 合并 RRF 与网络搜索的文档
        2. 用 BGE Reranker 计算相关性得分
        3. 按得分截取 Top-K
        4. 回写 reranked_docs

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 原样返回, 当前未实现.
    """
    session_id: str = str(state.get("session_id", ""))
    logger.warning(f"[警告] session_id={session_id} | 文档重排未实现, 跳过")
    return state
