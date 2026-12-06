"""
节点: HyDE 检索.

读取 state, 调用 HyDE 检索服务, 并行分支只回写 hyde_embedding_chunks.
"""
import sys
import time
from app.constants.node_constants import NODE_SEARCH_EMBEDDING_HYDE
from app.process.query.agent.state import QueryGraphState
from app.rag.query.hyde_search_service import search_by_hyde
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_SEARCH_EMBEDDING_HYDE)
def node_search_embedding_hyde(state: QueryGraphState):
    """
    节点: HyDE 检索.

    并行分支只能返回本节点负责的字段, 避免多个分支同时写同一个 key.

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 只包含 hyde_embedding_chunks 的局部更新.
    """
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))
    time.sleep(1)
    state = search_by_hyde(state)
    add_done_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))
    return {
        "hyde_embedding_chunks": []
    }
