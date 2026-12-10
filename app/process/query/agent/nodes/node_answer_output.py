"""
节点: 生成最终答案.

读取 state, 调用答案生成服务, 回写 answer 与 image_urls.
"""
from typing import Any

from app.constants.node_constants import NODE_ANSWER_OUTPUT
from app.process.query.agent.state import QueryGraphState
from app.rag.query.answer_service import generate_answer
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_ANSWER_OUTPUT)
def node_answer_output(state: QueryGraphState) -> dict[str, Any]:
    """
    节点: 生成最终答案.

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 答案服务返回的局部状态.
    """
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", False))
    add_running_task(session_id, NODE_ANSWER_OUTPUT, is_stream)
    result_state = generate_answer(state)
    add_done_task(session_id, NODE_ANSWER_OUTPUT, is_stream)
    return result_state
