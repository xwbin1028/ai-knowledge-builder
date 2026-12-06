"""
节点: 网络搜索.

读取 state, 调用网络搜索服务, 并行分支只回写 web_search_docs.
"""
import sys
import time
from app.constants.node_constants import NODE_WEB_SEARCH_MCP
from app.process.query.agent.state import QueryGraphState
from app.rag.query.web_search_service import search_by_web
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_WEB_SEARCH_MCP)
def node_web_search_mcp(state: QueryGraphState):
    """
    节点: 网络搜索.

    并行分支只能返回本节点负责的字段, 避免多个分支同时写同一个 key.

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 只包含 web_search_docs 的局部更新.
    """
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state["is_stream"])
    time.sleep(1)
    state = search_by_web(state)
    add_done_task(state["session_id"], sys._getframe().f_code.co_name, state["is_stream"])
    return {
        "web_search_docs": []
    }
