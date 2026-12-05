"""
网络搜索服务.

职责: 通过 MCP 协议调用外部联网搜索, 补充实时信息.
边界: 不负责本地向量检索与答案生成.
"""
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import function_log, logger


@function_log(func_name="网络搜索补充信息", return_names=["state"])
def search_by_web(state: QueryGraphState) -> QueryGraphState:
    """
    网络搜索补充信息.

    待实现:
        1. 通过 MCP 调用百炼联网搜索
        2. 把查询转成实时网络搜索结果
        3. 整理标题 链接与摘要
        4. 回写 web_search_docs

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 原样返回, 当前未实现.
    """
    return state
