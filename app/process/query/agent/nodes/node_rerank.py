"""
节点: 重排检索文档.

读取 state, 调用重排服务, 回写 reranked_docs.
"""
from app.constants.node_constants import NODE_RERANK
from app.process.query.agent.state import QueryGraphState
from app.rag.query.rerank_service import rerank_documents
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_RERANK)
def node_rerank(state: QueryGraphState) -> QueryGraphState:
    """
    节点: 重排检索文档.

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入重排结果的状态.
    """
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", False))
    add_running_task(session_id, NODE_RERANK, is_stream)
    state = rerank_documents(state)
    add_done_task(session_id, NODE_RERANK, is_stream)
    return state
