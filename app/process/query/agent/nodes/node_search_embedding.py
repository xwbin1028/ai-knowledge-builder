"""
节点: 向量检索.

读取 state, 调用向量检索服务, 并行分支只回写 embedding_chunks.
"""
from typing import Any

from app.constants.node_constants import NODE_SEARCH_EMBEDDING
from app.process.query.agent.state import QueryGraphState
from app.rag.query.embedding_search_service import search_by_embedding
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_SEARCH_EMBEDDING)
def node_search_embedding(state: QueryGraphState) -> dict[str, Any]:
    """
    节点: 向量检索.

    并行分支只能返回本节点负责的字段, 避免多个分支同时写同一个 key.

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 只包含 embedding_chunks 的局部更新.
    """
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", False))
    add_running_task(session_id, NODE_SEARCH_EMBEDDING, is_stream)
    state = search_by_embedding(state)
    add_done_task(session_id, NODE_SEARCH_EMBEDDING, is_stream)
    return {"embedding_chunks": state.get("embedding_chunks", [])}
