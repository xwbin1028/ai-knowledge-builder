"""
节点: 重排检索文档.

读取 state, 调用重排服务, 回写 reranked_docs.
"""
import sys
import time
from app.constants.node_constants import NODE_RERANK
from app.process.query.agent.state import QueryGraphState
from app.rag.query.rerank_service import rerank_documents
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_RERANK)
def node_rerank(state: QueryGraphState):
    """
    节点: 重排检索文档.

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入重排结果的状态.
    """
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))
    time.sleep(1)
    state = rerank_documents(state)
    add_done_task(state['session_id'], sys._getframe().f_code.co_name, state.get("is_stream"))
    return state
