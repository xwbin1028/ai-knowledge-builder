"""
SSE 流式通信.

职责: 按 session_id 维护内存队列, 为 FastAPI 提供事件流.
边界: 只负责事件排队与推送, 不处理业务数据.
"""
import asyncio
import json
import queue
from collections.abc import AsyncGenerator, Callable
from typing import Any

from fastapi import Request

from app.shared.runtime.logger import logger


class SSEEvent:
    """SSE 事件名, 与前端约定一致."""

    READY = "ready"
    PROGRESS = "progress"
    DELTA = "delta"
    FINAL = "final"
    ERROR = "error"
    CLOSE = "__close__"


# key: session_id, value: 线程安全队列
_session_stream: dict[str, queue.Queue] = {}


def get_sse_queue(session_id: str) -> queue.Queue | None:
    """获取会话队列, 不存在时返回 None."""
    return _session_stream.get(session_id)


def create_sse_queue(session_id: str) -> queue.Queue:
    """创建并注册会话队列."""
    session_queue: queue.Queue = queue.Queue()
    _session_stream[session_id] = session_queue
    logger.debug(f"[调试] session_id={session_id} | 创建 SSE 队列")
    return session_queue


def remove_sse_queue(session_id: str) -> None:
    """移除会话队列并释放内存."""
    _session_stream.pop(session_id, None)
    logger.debug(f"[调试] session_id={session_id} | 移除 SSE 队列")


def _sse_pack(event: str, data: dict[str, Any]) -> str:
    """把事件与数据打包成 SSE 报文."""
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def push_to_session(session_id: str, event: str, data: dict[str, Any]) -> None:
    """向会话队列推送一个事件."""
    session_queue = get_sse_queue(session_id)
    if session_queue is None:
        logger.warning(
            f"[警告] session_id={session_id} | 队列不存在, 丢弃事件 | event={event}"
        )
        return
    session_queue.put({"event": event, "data": data})


async def sse_generator(
    session_id: str,
    request: Request,
    on_close: Callable[[str], None] | None = None,
) -> AsyncGenerator[str, None]:
    """
    持续读取会话队列并产出 SSE 报文.

    Args:
        session_id: 会话 ID.
        request: FastAPI 请求对象, 用于检测断开.
        on_close: 生成器结束时的清理回调 (如释放内存任务态).

    Yields:
        str: SSE 报文.
    """
    session_queue = get_sse_queue(session_id)
    if session_queue is None:
        logger.warning(f"[警告] session_id={session_id} | 队列不存在, 无法推送")
        if on_close is not None:
            on_close(session_id)
        return

    loop = asyncio.get_running_loop()
    try:
        yield _sse_pack(SSEEvent.READY, {})

        while True:
            if await request.is_disconnected():
                logger.info(f"[提示] session_id={session_id} | 客户端断开")
                break

            try:
                message = await loop.run_in_executor(None, session_queue.get, True, 1.0)
            except queue.Empty:
                continue

            event: str = str(message.get("event") or "")
            data: dict[str, Any] = message.get("data") or {}
            if event == SSEEvent.CLOSE:
                logger.info(f"[提示] session_id={session_id} | 收到关闭信号")
                break
            yield _sse_pack(event, data)
            if event in (SSEEvent.FINAL, SSEEvent.ERROR):
                logger.debug(
                    f"[调试] session_id={session_id} | 终态事件已推送, 结束 SSE 流 | event={event}"
                )
                break
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        logger.info(f"[提示] session_id={session_id} | 连接取消或对端断开")
    except Exception:
        logger.exception(f"[异常] session_id={session_id} | SSE 推送异常")
    finally:
        logger.debug(f"[调试] session_id={session_id} | SSE 生成器结束")
        remove_sse_queue(session_id)
        if on_close is not None:
            on_close(session_id)
