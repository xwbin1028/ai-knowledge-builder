"""
答案生成服务.

职责: 根据问题 历史与检索文档生成最终答案.
边界: 不负责检索与重排, 不写向量库.
"""
from app.shared.runtime.logger import function_log, logger
from app.process.query.agent.state import QueryGraphState
from app.shared.utils.task_utils import add_done_task,add_running_task,push_to_session
from app.shared.utils.sse_utils import SSEEvent
import time
import sys


@function_log(func_name="生成最终答案", return_names=["state"])
def generate_answer(state: QueryGraphState) -> QueryGraphState:
    """
    生成最终答案.

    待实现:
        1. 检查前置答案, 如追问或拒绝回答则直接输出
        2. 组装 Prompt, 包含问题 历史与 TopK 文档
        3. 调 LLM 生成答案, 支持流式推送
        4. 从引用文档中提取图片 URL
        5. 写历史记录并回写 answer 与 image_urls

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 原样返回, 当前未实现.
    """
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))

    session_id = state["session_id"]
    is_stream = state.get("is_stream", True)
    base_answer = state.get(
        "answer") or f"这是关于「{state.get('original_query', '当前问题')}」的测试回答，正在演示打字机流式输出效果。"
    final_text = ""

    if is_stream:
        for ch in base_answer:
            final_text += ch
            push_to_session(session_id, SSEEvent.DELTA, {"delta": ch})
            time.sleep(0.03)

        image_urls = ["https://example.com/demo-1.png", "https://example.com/demo-2.png"]
        push_to_session(
            session_id,
            SSEEvent.FINAL,
            {
                "answer": final_text,
                "status": "completed",
                "image_urls": image_urls
            }
        )
        logger.info(f"流式输出完成，总长度: {len(final_text)}")
    else:
        final_text = base_answer

    add_done_task(state['session_id'], sys._getframe().f_code.co_name, state.get("is_stream"))
    # 关键点：return 必须保留 session_id！
    return {
        "session_id": session_id,  # 必须带回去
        "answer": "你的回答内容",
        "is_stream": state.get("is_stream")
    }
