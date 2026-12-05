"""
HyDE 检索服务.

职责: 先用 LLM 生成假设性答案, 再用答案向量检索真实切片.
边界: 不负责问题改写与最终重排.
"""
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger


@function_log(func_name="HyDE 假设性检索", return_names=["state"])
def search_by_hyde(state: QueryGraphState) -> QueryGraphState:
    """
    HyDE 假设性检索.

    待实现:
        1. 让 LLM 基于问题生成假设性答案
        2. 对假设性答案生成查询向量
        3. 在 Milvus 中检索真实切片
        4. 回写 hyde_embedding_chunks

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 原样返回, 当前未实现.
    """
    return state
