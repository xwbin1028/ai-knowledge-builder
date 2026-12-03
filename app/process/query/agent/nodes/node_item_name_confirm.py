"""
节点: 确认商品名称.

读取 state, 调用商品名称确认服务, 回写 item_names 与 rewritten_query.
"""
from app.constants.node_constants import NODE_ITEM_NAME_CONFIRM
from app.process.query.agent.state import QueryGraphState
from app.rag.query.item_name_confirm_service import confirm_item_name
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_ITEM_NAME_CONFIRM)
def node_item_name_confirm(state: QueryGraphState) -> QueryGraphState:
    """
    节点: 确认商品名称.

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入商品名称的状态.
    """
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", False))
    add_running_task(session_id, NODE_ITEM_NAME_CONFIRM, is_stream)
    state = confirm_item_name(state)
    add_done_task(session_id, NODE_ITEM_NAME_CONFIRM, is_stream)
    return state
