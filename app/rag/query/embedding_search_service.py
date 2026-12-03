"""
向量检索服务.

职责: 用问题与商品范围在 Milvus 中做稠密加稀疏的混合检索.
边界: 不负责改写问题与重排, 不生成答案.
"""
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger


@function_log(func_name="向量检索切片", return_names=["state"])
def search_by_embedding(state: QueryGraphState) -> QueryGraphState:
    """
    向量检索切片.

    待实现:
        1. 取改写后的问题与限定的商品范围
        2. 用 BGE-M3 生成稠密与稀疏查询向量
        3. 在 Milvus 中召回 Top-K 切片
        4. 回写 embedding_chunks

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 原样返回, 当前未实现.
    """
    session_id: str = str(state.get("session_id", ""))
    logger.warning(f"[警告] session_id={session_id} | 向量检索未实现, 跳过")
    return state
