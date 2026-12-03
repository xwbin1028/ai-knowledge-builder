"""
节点: HyDE 检索.

读取 state, 调用 HyDE 检索服务, 并行分支只回写 hyde_embedding_chunks.
"""
from typing import Any

from app.constants.node_constants import NODE_SEARCH_EMBEDDING_HYDE
from app.process.query.agent.state import QueryGraphState
from app.rag.query.hyde_search_service import search_by_hyde
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_SEARCH_EMBEDDING_HYDE)
def node_search_embedding_hyde(state: QueryGraphState) -> dict[str, Any]:
    """
    节点: HyDE 检索.

    并行分支只能返回本节点负责的字段, 避免多个分支同时写同一个 key.

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 只包含 hyde_embedding_chunks 的局部更新.
    """
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", False))
    add_running_task(session_id, NODE_SEARCH_EMBEDDING_HYDE, is_stream)
    state = search_by_hyde(state)
    add_done_task(session_id, NODE_SEARCH_EMBEDDING_HYDE, is_stream)
    return {"hyde_embedding_chunks": state.get("hyde_embedding_chunks", [])}
