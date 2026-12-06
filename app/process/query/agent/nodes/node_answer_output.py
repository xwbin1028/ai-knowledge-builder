"""
节点: 生成最终答案.

读取 state, 调用答案生成服务, 回写 answer 与 image_urls.
"""
import sys
import time
from app.constants.node_constants import NODE_ANSWER_OUTPUT
from app.process.query.agent.state import QueryGraphState
from app.rag.query.answer_service import generate_answer
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_ANSWER_OUTPUT)
def node_answer_output(state: QueryGraphState):
    """
    节点: 生成最终答案.

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入答案的状态.
    """
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state["is_stream"])
    time.sleep(1)
    state = generate_answer(state)
    add_done_task(state['session_id'], sys._getframe().f_code.co_name, state["is_stream"])
    return state
