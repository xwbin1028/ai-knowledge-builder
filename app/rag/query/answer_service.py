"""
答案生成服务.

职责: 根据问题 历史与检索文档生成最终答案.
边界: 不负责检索与重排, 不写向量库.
"""
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger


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
    session_id: str = str(state.get("session_id", ""))
    logger.warning(f"[警告] session_id={session_id} | 答案生成未实现, 跳过")
    return state
