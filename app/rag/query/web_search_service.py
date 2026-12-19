"""
网络搜索服务.

职责: 通过 MCP 协议调用外部联网搜索, 补充实时信息.
边界: 不负责本地向量检索与答案生成.
"""
import asyncio
from app.shared.runtime.logger import function_log
from typing import Any
from agents.mcp import MCPServerStreamableHttp
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.logger import logger
from app.shared.runtime.observability import observe, update_current_span
from app.infra.config.providers import infra_config
import json


@observe(
    name="mcp-web-search",
    as_type="tool",
    capture_input=False,
    capture_output=False,
)
def search_by_web(state: QueryGraphState) -> QueryGraphState:
    """
    网络搜索补充信息.

    业务逻辑:
        1. 检查 MCP 开关与服务地址, 未启用或未配置则直接跳过
        2. 校验 rewritten_query
        3. 通过 MCP 调用百炼联网搜索并解析结果, 异常时降级为空列表
        4. 回写 web_search_docs

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入 web_search_docs 的状态.
    """
    query_preview = str(state.get("rewritten_query") or state.get("original_query") or "")
    update_current_span(
        input={
            "enabled": infra_config.mcp.enable,
            "has_url": bool(infra_config.mcp.mcp_base_url),
            "query": query_preview,
        }
    )

    # 0. 检查开关与配置
    if not infra_config.mcp.enable or not infra_config.mcp.mcp_base_url:
        logger.info(
            f"[提示] 跳过 MCP 联网搜索 | enable={infra_config.mcp.enable} "
            f"| has_url={bool(infra_config.mcp.mcp_base_url)}"
        )
        state["web_search_docs"] = []
        update_current_span(output={"skipped": True, "hit_count": 0, "titles": []})
        return state

    # 1. 获取数据并校验
    rewritten_query: str = validate_and_get_data(state)
    # 2. 调用联网搜索工具并解析格式化, 异常降级不拖垮主检索链路
    degraded = False
    error_message: str | None = None
    try:
        bailian_result = asyncio.run(call_bailian_mcp_server(rewritten_query))
        web_search_docs: list[dict] = normalize_web_search_result(bailian_result)
    except Exception as exc:
        logger.warning(
            f"[警告] MCP 联网搜索失败, 已降级为空结果 | query={rewritten_query} | error={exc}"
        )
        web_search_docs = []
        degraded = True
        error_message = f"{type(exc).__name__}: {exc}"
    # 3. 更新state
    state["web_search_docs"] = web_search_docs
    update_current_span(
        output={
            "skipped": False,
            "degraded": degraded,
            "hit_count": len(web_search_docs),
            "titles": [doc.get("title") for doc in web_search_docs[:10]],
        },
        level="WARNING" if degraded else None,
        status_message=error_message,
    )
    # 4. 返回结果
    return state


#  1. 校验和获取参数 rewritten_query
def validate_and_get_data(state: QueryGraphState) -> str:
    # 1.1 获取数据
    rewritten_query: str = state.get("rewritten_query")
    # 1.2 非空判断
    if not rewritten_query:
        logger.error(f"rewritten_query为空,业务无法继续,提前终止!!")
        raise ValueError(f"rewritten_query为空,业务无法继续,提前终止!!")
    # 1.3 返回结果
    return rewritten_query


#   2. 进行mcp的远程调用 Server as server  await server.connect()  server.call_tool(tool_name,arguments) 返回结果
async def call_bailian_mcp_server(rewritten_query: str) -> Any:
    # OPENAI的方式调用
    # 1. 链接mcpserver服务端
    async with MCPServerStreamableHttp(
            name="bailian web search",
            params={
                "url": infra_config.mcp.mcp_base_url,
                "headers": {"Authorization": f"Bearer {infra_config.mcp.api_key}"},
                "timeout": 100,
            },
            cache_tools_list=True,
            max_retry_attempts=3,
    ) as server:
        # 2. 触发链接connect()
        await server.connect()
        # 3. 调用工具并返回结果
        result = await server.call_tool(
            tool_name="bailian_web_search",
            arguments={
                "query": rewritten_query,
                "count": 10
            }
        )
        logger.info(f"完成{rewritten_query}的联网数据搜索!")
        return result


# 3.mcp返回结果解析处理
def normalize_web_search_result(bailian_result: Any) -> list[dict]:
    # 1. 获取到目标数据 "text": -> 下的字符串
    result_str: str = bailian_result.content[0].text
    # 2. 将字符串转成python的数据 json -> python dict
    # json.dumps -> python -> json字  / json.loads  json字 -> python
    result_dict: dict = json.loads(result_str)
    # 3. 洋葱原则,继续深入扒他
    result_list: list[dict] = result_dict.get("pages", [])
    # 4. 列表推导式
    web_search_docs: list[dict] = [
        {
            "content": item.get("snippet"),
            "title": item.get("title"),
            "url": item.get("url"),
            "type": "web"
        }
        for item in result_list
    ]

    logger.info(f"一种搜索到:{len(web_search_docs)}条数据!")
    return web_search_docs
