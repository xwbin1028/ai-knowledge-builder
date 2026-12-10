"""
答案生成服务.

职责: 生成最终答案, 流式推送增量并保存 assistant 历史记录.
边界: 不负责检索与重排; 当前使用模拟答案演示流式链路.
"""
import time
from typing import Any

from app.infra.persistence.history_repository import history_repository
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger
from app.shared.utils.sse_utils import SSEEvent, push_to_session


@function_log(func_name="生成最终答案", return_names=["state"])
def generate_answer(state: QueryGraphState) -> dict[str, Any]:
    """
    生成最终答案.

    业务逻辑:
        1. 取 session_id 与 is_stream
        2. 生成答案文本
        3. 流式推送增量或直接返回
        4. 保存 assistant 历史记录
        5. 返回 answer 与 image_urls

    Args:
        state: 查询流程状态.

    Returns:
        dict[str, Any]: 只包含答案相关字段的局部状态.
    """
    # 1. 取 session_id 与 is_stream
    session_id: str = str(state.get("session_id", ""))
    is_stream: bool = bool(state.get("is_stream", True))

    # 2. 生成答案文本, 当前为模拟答案
    base_answer: str = state.get("answer") or (
        f"这是关于「{state.get('original_query', '当前问题')}」的测试回答, "
        "正在演示打字机流式输出效果。"
    )
    final_text: str = ""

    # 3. 流式推送增量或直接返回
    if is_stream:
        for char in base_answer:
            final_text += char
            push_to_session(session_id, SSEEvent.DELTA, {"delta": char})
            time.sleep(0.1)
        logger.info(f"[提示] session_id={session_id} | 流式输出完成 | len={len(final_text)}")
    else:
        final_text = base_answer

    # 4. 保存 assistant 历史记录
    image_urls: list[str] = [
        "http://www.baidu.com/img/bd_logo.png",
        "https://i-blog.csdnimg.cn/direct/6b95a7e7dd604331b02d07d335730d37.png",
    ]
    history_repository.save_message(
        session_id=session_id,
        role="assistant",
        text=final_text,
        rewritten_query=str(state.get("rewritten_query") or ""),
        item_names=state.get("item_names", []),
        image_urls=image_urls,
    )

    # 5. 返回 answer 与 image_urls
    return {
        "session_id": session_id,
        "answer": final_text,
        "image_urls": image_urls,
        "is_stream": state.get("is_stream"),
    }
