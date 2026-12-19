"""
查询模块 HTTP 接口.

职责: 提供查询页面 流式事件 同步查询与历史记录接口.
边界: 只做参数校验与图调用, 业务逻辑在查询节点中.
"""
from contextlib import asynccontextmanager
from mimetypes import guess_type
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import EventSourceResponse, FileResponse

from app.api.schema.query_schema import (
    HistoryDeleteResponse,
    HistoryItemResponse,
    HistoryResponse,
    QueryAsyncResponse,
    QueryRequest,
    QueryResponse,
)
from app.constants.http_constants import HTTP_STATUS_SERVER_ERROR_START
from app.infra.persistence.history_repository import history_repository
from app.process.query.agent.main_graph import query_graph_app
from app.process.query.agent.state import QueryGraphState, create_query_default_state
from app.shared.runtime.logger import PROJECT_ROOT, logger
from app.shared.runtime.observability import (
    build_langchain_callbacks,
    check_langfuse_auth,
    langfuse_trace_context,
    observe,
    shutdown_langfuse,
    update_current_span,
)
from app.shared.utils.sse_utils import (
    SSEEvent,
    create_sse_queue,
    get_sse_queue,
    push_to_session,
    sse_generator,
)
from app.shared.utils.task_utils import (
    TASK_STATUS_COMPLETED,
    TASK_STATUS_FAILED,
    TASK_STATUS_PROCESSING,
    clear_task,
    get_done_task_list,
    update_task_status,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """FastAPI 生命周期: 启动时自检 Langfuse 鉴权, 停机时优雅刷盘关闭."""
    check_langfuse_auth()
    try:
        yield
    finally:
        shutdown_langfuse()


app = FastAPI(
    title="查询模块接口",
    description="文档查询 流式输出与历史记录",
    lifespan=lifespan,
)





@app.get("/health")
def health() -> dict[str, int]:
    """健康检查."""
    return {"code": 0}


@app.get("/html")
def return_chat_html() -> FileResponse:
    """
    返回查询页面.

    Raises:
        HTTPException: 页面文件不存在.
    """
    html_path_po: Path = PROJECT_ROOT / "app" / "resources" / "html" / "chat.html"
    if not html_path_po.is_file():
        raise HTTPException(status_code=404, detail="查询页面不存在")
    return FileResponse(
        path=str(html_path_po),
        media_type=guess_type(str(html_path_po))[0] or "text/html",
    )


@app.get("/stream/{session_id}")
def stream(session_id: str, request: Request) -> EventSourceResponse:
    """建立 SSE 流式连接."""
    return EventSourceResponse(sse_generator(session_id, request, on_close=clear_task))


@observe(name="rag-query", capture_input=False, capture_output=False)
def _execute_query_graph(state: QueryGraphState) -> QueryGraphState:
    """在顶层 rag-query Span 内执行查询图并挂载 LangChain CallbackHandler."""
    update_current_span(
        input={
            "query": state.get("original_query", ""),
            "is_stream": bool(state.get("is_stream", False)),
        }
    )
    callbacks = build_langchain_callbacks()
    if callbacks:
        result_state: QueryGraphState = query_graph_app.invoke(
            state,
            config={"callbacks": callbacks},
        )
    else:
        result_state = query_graph_app.invoke(state)
    update_current_span(
        output={
            "answer": result_state.get("answer", ""),
            "item_names": result_state.get("item_names", []),
            "image_urls": result_state.get("image_urls", []),
        }
    )
    return result_state


def invoke_query_graph(
    session_id: str,
    original_query: str,
    is_stream: bool,
    tags: list[str] | None = None,
    user_id: str = "anonymous",
):
    """
    执行查询图.

    Args:
        session_id: 会话 ID.
        original_query: 用户原始问题.
        is_stream: 是否流式输出.
        tags: Langfuse Trace 标签 (如 ["eval"] / ["loadtest"], 默认 ["online", "stream"|"sync"]).
        user_id: Langfuse 用户标识, 默认 "anonymous".

    Returns:
        QueryGraphState | None: 查询成功返回最终状态, 失败返回 None.
    """
    state: QueryGraphState = create_query_default_state(
        session_id=session_id,
        original_query=original_query,
        is_stream=is_stream,
    )
    mode_tag = "stream" if is_stream else "sync"
    effective_tags = [*tags, mode_tag] if tags else ["online", mode_tag]

    try:
        update_task_status(session_id, TASK_STATUS_PROCESSING, is_stream)
        with langfuse_trace_context(
            session_id=session_id,
            user_id=user_id,
            tags=effective_tags,
            metadata={"is_stream": is_stream, "entry": "query_server"},
            trace_name="rag-query",
        ):
            result_state: QueryGraphState = _execute_query_graph(state)
        update_task_status(session_id, TASK_STATUS_COMPLETED, is_stream)

        if is_stream:
            push_to_session(
                session_id,
                SSEEvent.FINAL,
                {
                    "answer": result_state.get("answer"),
                    "status": "completed",
                    "image_urls": result_state.get("image_urls", []),
                },
            )
        return result_state
    except Exception as exc:
        update_task_status(session_id, TASK_STATUS_FAILED, is_stream)
        logger.exception(f"[异常] session_id={session_id} | 查询任务失败")
        if is_stream:
            push_to_session(session_id, SSEEvent.ERROR, {"error": str(exc)})
        return None
    finally:
        if is_stream and get_sse_queue(session_id) is None:
            clear_task(session_id)


@app.post("/query")
def query(tasks: BackgroundTasks, params: QueryRequest):
    """
    触发查询.

    Args:
        tasks: FastAPI 后台任务.
        params: 查询参数.

    Returns:
        QueryAsyncResponse | QueryResponse: 流式任务返回任务信息, 同步查询返回答案.

    Raises:
        HTTPException: 同步查询失败.
    """
    session_id: str = params.session_id
    original_query: str = params.query
    is_stream: bool = params.is_stream
    tags: list[str] | None = params.tags
    user_id: str = (params.user_id or "anonymous").strip() or "anonymous"

    clear_task(session_id)

    logger.info("开始建立SSE session_id {}", session_id)

    if is_stream:
        create_sse_queue(session_id)
        tasks.add_task(
            invoke_query_graph,
            session_id=session_id,
            original_query=original_query,
            is_stream=is_stream,
            tags=tags,
            user_id=user_id,
        )
        return QueryAsyncResponse(
            message=f"{session_id}任务开始查询中...",
            session_id=session_id,
        )

    try:
        result_state = invoke_query_graph(
            session_id=session_id,
            original_query=original_query,
            is_stream=is_stream,
            tags=tags,
            user_id=user_id,
        )
        if result_state is None:
            raise HTTPException(
                status_code=HTTP_STATUS_SERVER_ERROR_START,
                detail="查询失败, 请查看服务日志",
            )

        done_list = get_done_task_list(session_id)
        return QueryResponse(
            message=f"{session_id}已经处理完毕了!",
            session_id=session_id,
            answer=str(result_state.get("answer") or ""),
            done_list=done_list,
            image_urls=result_state.get("image_urls", []),
        )
    finally:
        clear_task(session_id)


@app.delete("/history/{session_id}", response_model=HistoryDeleteResponse)
def clear_history(session_id: str) -> HistoryDeleteResponse:
    """清空指定会话的历史记录."""
    deleted_count: int = history_repository.clear_session(session_id=session_id)
    logger.info(
        f"[提示] session_id={session_id} | 历史记录已清空 | count={deleted_count}"
    )
    return HistoryDeleteResponse(
        message=f"完成{session_id}的历史记录清空,共计删除:{deleted_count}条!",
        deleted_count=deleted_count,
    )


@app.get("/history/{session_id}", response_model=HistoryResponse)
def list_history(session_id: str) -> HistoryResponse:
    """查询指定会话的最近历史记录."""
    message_list: list[dict] = history_repository.list_recent(
        session_id=session_id,
        limit=20,
    )
    item_list: list[HistoryItemResponse] = [
        HistoryItemResponse(
            id=str(message.get("_id")),
            session_id=session_id,
            role=str(message.get("role") or ""),
            text=str(message.get("text") or ""),
            rewritten_query=str(message.get("rewritten_query") or ""),
            item_names=message.get("item_names") or [],
            image_urls=message.get("image_urls") or [],
            ts=float(message.get("ts") or 0.0),
        )
        for message in message_list
    ]
    item_list.sort(key=lambda item: item.ts, reverse=True)
    logger.info(
        f"[提示] session_id={session_id} | 历史记录查询完成 | count={len(item_list)}"
    )
    return HistoryResponse(session_id=session_id, items=item_list)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8001)
