"""
节点: 网络搜索.

读取 state, 调用网络搜索服务, 并行分支只回写 web_search_docs.
"""
from typing import Any

from app.constants.node_constants import NODE_WEB_SEARCH_MCP
from app.process.query.agent.state import QueryGraphState
from app.rag.query.web_search_service import search_by_web
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_WEB_SEARCH_MCP)
def node_web_search_mcp(state: QueryGraphState) -> dict[str, Any]:
    """
    节点: 网络搜索.

    并行分支只能返回本节点负责的字段, 避免多个分支同时写同一个 key.

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 只包含 web_search_docs 的局部更新.
    """
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", False))
    add_running_task(session_id, NODE_WEB_SEARCH_MCP, is_stream)
    state = search_by_web(state)
    add_done_task(session_id, NODE_WEB_SEARCH_MCP, is_stream)
    return {"web_search_docs": state.get("web_search_docs", [])}
