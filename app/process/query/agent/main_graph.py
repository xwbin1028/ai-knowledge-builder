"""
查询流程的 LangGraph 编排.

职责: 注册查询节点 条件路由与静态边, 输出可执行对象 query_graph_app.
边界: 不实现节点内部业务.
"""
from langgraph.graph import END, START, StateGraph

from app.constants.node_constants import (
    NODE_ANSWER_OUTPUT,
    NODE_ITEM_NAME_CONFIRM,
    NODE_RERANK,
    NODE_RRF,
    NODE_SEARCH_EMBEDDING,
    NODE_SEARCH_EMBEDDING_HYDE,
    NODE_WEB_SEARCH_MCP,
)
from app.process.query.agent.nodes.node_answer_output import node_answer_output
from app.process.query.agent.nodes.node_item_name_confirm import node_item_name_confirm
from app.process.query.agent.nodes.node_rerank import node_rerank
from app.process.query.agent.nodes.node_rrf import node_rrf
from app.process.query.agent.nodes.node_search_embedding import node_search_embedding
from app.process.query.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from app.process.query.agent.nodes.node_web_search_mcp import node_web_search_mcp
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import logger

# ---------------------------------------------------------------------------
# 建图与注册
# ---------------------------------------------------------------------------
# 1. 建图, 绑定全局状态
_query_builder = StateGraph(state_schema=QueryGraphState)

# 2. 注册节点
_query_builder.add_node(NODE_ITEM_NAME_CONFIRM, node_item_name_confirm)
_query_builder.add_node(NODE_SEARCH_EMBEDDING, node_search_embedding)
_query_builder.add_node(NODE_SEARCH_EMBEDDING_HYDE, node_search_embedding_hyde)
_query_builder.add_node(NODE_WEB_SEARCH_MCP, node_web_search_mcp)
_query_builder.add_node(NODE_RRF, node_rrf)
_query_builder.add_node(NODE_RERANK, node_rerank)
_query_builder.add_node(NODE_ANSWER_OUTPUT, node_answer_output)

# 3. 入口边
_query_builder.add_edge(START, NODE_ITEM_NAME_CONFIRM)


# ---------------------------------------------------------------------------
# 条件路由
# ---------------------------------------------------------------------------
def after_item_name_confirm(state: QueryGraphState) -> str | tuple[str, ...]:
    """
    商品名称确认后的条件路由.

    没有商品名直接结束; 有则并行进入向量 HyDE 与网络三路检索.

    Args:
        state: 查询流程状态.

    Returns:
        str | tuple[str, ...]: END 或三个检索节点名.
    """
    session_id: str = str(state.get("session_id", ""))
    item_names: list[str] = state.get("item_names") or []

    if not item_names:
        logger.warning(f"[警告] session_id={session_id} | 未识别到商品名称, 结束查询")
        return NODE_ANSWER_OUTPUT

    logger.info(
        f"[提示] session_id={session_id} | 商品名称确认完成 | count={len(item_names)}"
    )
    return (NODE_SEARCH_EMBEDDING, NODE_SEARCH_EMBEDDING_HYDE, NODE_WEB_SEARCH_MCP)


# ---------------------------------------------------------------------------
# 边连接
# ---------------------------------------------------------------------------
_path_map: dict[str, str] = {
    NODE_ANSWER_OUTPUT: NODE_ANSWER_OUTPUT,
    NODE_SEARCH_EMBEDDING: NODE_SEARCH_EMBEDDING,
    NODE_SEARCH_EMBEDDING_HYDE: NODE_SEARCH_EMBEDDING_HYDE,
    NODE_WEB_SEARCH_MCP: NODE_WEB_SEARCH_MCP,
}

_query_builder.add_conditional_edges(
    NODE_ITEM_NAME_CONFIRM,
    after_item_name_confirm,
    _path_map,
)

# 三路检索汇合到 RRF
_query_builder.add_edge(NODE_SEARCH_EMBEDDING, NODE_RRF)
_query_builder.add_edge(NODE_SEARCH_EMBEDDING_HYDE, NODE_RRF)
_query_builder.add_edge(NODE_WEB_SEARCH_MCP, NODE_RRF)

# 主流程: RRF -> 重排 -> 答案
_query_builder.add_edge(NODE_RRF, NODE_RERANK)
_query_builder.add_edge(NODE_RERANK, NODE_ANSWER_OUTPUT)
_query_builder.add_edge(NODE_ANSWER_OUTPUT, END)


# ---------------------------------------------------------------------------
# 编译导出
# ---------------------------------------------------------------------------
query_graph_app = _query_builder.compile()
