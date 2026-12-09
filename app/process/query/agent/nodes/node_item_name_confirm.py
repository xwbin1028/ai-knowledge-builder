"""
节点: 确认商品名称.

读取 state, 调用商品名称确认服务, 回写 item_names 与 rewritten_query.
"""
import sys
import time
from app.constants.node_constants import NODE_ITEM_NAME_CONFIRM
from app.process.query.agent.state import QueryGraphState
from app.rag.query.item_name_confirm_service import confirm_item_name
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_ITEM_NAME_CONFIRM)
def node_item_name_confirm(state: QueryGraphState):
    """
    节点: 确认商品名称.

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入商品名称的状态.
    """
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state["is_stream"])
    time.sleep(1)
    state = confirm_item_name(state)
    add_done_task(state["session_id"], sys._getframe().f_code.co_name, state["is_stream"])
    return state

if __name__ == "__main__":
    mock_state = {
        "session_id": "test_session_001",
        "original_query": "HAK 180 烫金机怎么用？",
        "is_stream": False,
    }
    result_state = node_item_name_confirm(mock_state)
    print(result_state)
