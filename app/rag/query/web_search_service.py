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
from app.infra.config.providers import infra_config
import json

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
    # 1. 获取数据并校验
    rewritten_query: str = validate_and_get_data(state)
    # 2. 调用联网搜索工具
    # 执行异步方法 async  event_loop  第一次: result = asyncio.run(异步方法(xx)) [启动event_loop / 协程添加到]
    #                               后续:   await 函数()  | asyncio.create_task(函数)
    bailian_result = asyncio.run(call_bailian_mcp_server(rewritten_query))
    # 3. 进行结果的解析格式化
    web_search_docs: list[dict] = normalize_web_search_result(bailian_result)
    # 4. 更新state
    state['web_search_docs'] = web_search_docs
    # 5. 返回结果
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
                "url": infra_config.mcp_config.mcp_base_url,
                "headers": {"Authorization": f"Bearer {infra_config.mcp_config.api_key}"},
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
