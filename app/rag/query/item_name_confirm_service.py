"""
商品名称确认服务.

职责: 从问题与历史中确认标准商品名, 必要时生成反问.
边界: 不负责向量检索与答案生成.
"""
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger


@function_log(func_name="确认商品名称", return_names=["state"])
def confirm_item_name(state: QueryGraphState) -> QueryGraphState:
    """
    确认商品名称.

    待实现:
        1. 结合历史对话提取商品名
        2. 把模糊问题改写为完整独立的问题
        3. 在 Milvus 中检索候选商品名
        4. 按评分自动对齐标准型号, 或生成反问
        5. 同步历史并回写 item_names 与 rewritten_query

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 原样返回, 当前未实现.
    """
    session_id: str = str(state.get("session_id", ""))
    logger.warning(f"[警告] session_id={session_id} | 商品名称确认未实现, 跳过")
    return state
