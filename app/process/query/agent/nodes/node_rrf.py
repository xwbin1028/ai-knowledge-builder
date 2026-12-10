"""
节点: RRF 融合.

读取 state, 调用 RRF 服务, 回写 rrf_chunks.
"""
from app.constants.node_constants import NODE_RRF
from app.process.query.agent.state import QueryGraphState
from app.rag.query.rrf_service import fuse_by_rrf
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_RRF)
def node_rrf(state: QueryGraphState) -> QueryGraphState:
    """
    节点: RRF 融合.

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入融合结果的状态.
    """
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", False))
    add_running_task(session_id, NODE_RRF, is_stream)
    state = fuse_by_rrf(state)
    add_done_task(session_id, NODE_RRF, is_stream)
    return state
