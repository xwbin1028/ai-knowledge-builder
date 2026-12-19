"""
Langfuse 可观测统一封装模块.

职责:
    集中隔离 Langfuse SDK v5 (Observations-first / OTel) 接入细节, 避免业务代码直接依赖 SDK.
    当未配置密钥或 LANGFUSE_ENABLED=False 时自动静默降级, 不影响任何业务接口执行.

对外暴露接口:
    - is_langfuse_enabled()
    - get_langfuse_client()
    - check_langfuse_auth()
    - build_langchain_callbacks()
    - langfuse_trace_context(...)
    - observe(...)
    - update_current_span(...)
    - flush_langfuse()
    - shutdown_langfuse()
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
from contextlib import AbstractContextManager, nullcontext
from functools import wraps
from typing import Any, Callable, Iterable, TypeVar

from app.infra.config.providers import infra_config
from app.shared.runtime.logger import logger

try:
    from langfuse import get_client as _lf_get_client
    from langfuse import observe as _lf_observe
    from langfuse import propagate_attributes as _lf_propagate_attributes
    from langfuse.langchain import CallbackHandler as _LangfuseCallbackHandler

    _LANGFUSE_AVAILABLE = True
except ImportError:  # pragma: no cover - SDK 缺失时自动降级
    _lf_get_client = None  # type: ignore[assignment]
    _lf_observe = None  # type: ignore[assignment]
    _lf_propagate_attributes = None  # type: ignore[assignment]
    _LangfuseCallbackHandler = None  # type: ignore[assignment]
    _LANGFUSE_AVAILABLE = False

F = TypeVar("F", bound=Callable[..., Any])

_VALID_ENV_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_MAX_PROPAGATED_ATTR_LEN = 200
_client_initialized = False


def is_langfuse_enabled() -> bool:
    """
    判断 Langfuse 观测是否处于启用状态.

    仅要求 enabled=True 且 public_key / secret_key / base_url 均非空,
    不对 public_key 做前缀限制 (兼容自托管 CUID / pk-lf-* 两种形态).
    """
    cfg = infra_config.langfuse
    return bool(
        _LANGFUSE_AVAILABLE
        and cfg.enabled
        and cfg.public_key
        and cfg.secret_key
        and cfg.base_url
    )


def _sync_langfuse_env() -> None:
    """将应用层 langfuse_config 同步至 Langfuse SDK 读取的环境变量."""
    cfg = infra_config.langfuse
    if not is_langfuse_enabled():
        # 显式关闭 SDK 底层 OTel 追踪, 防止即使 .env 含密钥时仍意外初始化上报
        os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
        return

    os.environ["LANGFUSE_TRACING_ENABLED"] = "true"
    os.environ.setdefault("LANGFUSE_PUBLIC_KEY", cfg.public_key)
    os.environ.setdefault("LANGFUSE_SECRET_KEY", cfg.secret_key)
    os.environ.setdefault("LANGFUSE_BASE_URL", cfg.base_url)
    if cfg.release:
        os.environ.setdefault("LANGFUSE_RELEASE", cfg.release)

    app_env = (infra_config.app.app_env or "").strip().lower()
    if (
        app_env
        and not app_env.startswith("langfuse")
        and _VALID_ENV_PATTERN.match(app_env)
    ):
        os.environ.setdefault("LANGFUSE_TRACING_ENVIRONMENT", app_env)


# 模块导入即完成一次环境同步, 保证禁用态下 SDK 不会意外激活
_sync_langfuse_env()


def get_langfuse_client() -> Any | None:
    """获取 Langfuse 单例客户端; 未启用或初始化异常时返回 None."""
    global _client_initialized
    if not is_langfuse_enabled() or _lf_get_client is None:
        return None
    _sync_langfuse_env()
    try:
        client = _lf_get_client()
        _client_initialized = True
        return client
    except Exception as exc:
        logger.warning(f"[警告] Langfuse 客户端初始化失败, 已降级 | error={exc}")
        return None


def check_langfuse_auth() -> bool:
    """
    启动期或健康检查自检 Langfuse 鉴权连通性.

    捕获所有异常并记录 warning, 绝不阻断业务应用启动.
    """
    cfg = infra_config.langfuse
    if not is_langfuse_enabled():
        logger.info(
            f"[提示] Langfuse 未启用或配置不完整, 已静默降级 "
            f"| enabled={cfg.enabled} | has_base_url={bool(cfg.base_url)} "
            f"| has_keys={bool(cfg.public_key and cfg.secret_key)}"
        )
        return False

    client = get_langfuse_client()
    if client is None:
        return False

    try:
        authenticated = bool(client.auth_check())
        if authenticated:
            logger.info(
                f"[提示] Langfuse 鉴权通过 | base_url={cfg.base_url} "
                f"| release={cfg.release} | env={infra_config.app.app_env}"
            )
        else:
            logger.warning(
                f"[警告] Langfuse 鉴权未通过 | base_url={cfg.base_url}"
            )
        return authenticated
    except Exception as exc:
        logger.warning(
            f"[警告] Langfuse 鉴权自检异常, 应用继续运行 "
            f"| base_url={cfg.base_url} | error={type(exc).__name__}: {exc}"
        )
        return False


def build_langchain_callbacks() -> list[Any]:
    """构建 LangChain / LangGraph 回调列表; 未启用时返回空列表."""
    if not is_langfuse_enabled() or _LangfuseCallbackHandler is None:
        return []
    if get_langfuse_client() is None:
        return []
    try:
        return [_LangfuseCallbackHandler()]
    except Exception as exc:
        logger.warning(f"[警告] 构建 Langfuse CallbackHandler 失败, 已降级 | error={exc}")
        return []


def _sanitize_ascii_attr(value: str | None) -> str | None:
    """确保传给 propagate_attributes 的字段满足 US-ASCII 且 <= 200 字符约束."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    # 非 ASCII 字符降级为转义表示, 避免 SDK 丢弃整个属性
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        text = text.encode("ascii", errors="backslashreplace").decode("ascii")
    if len(text) > _MAX_PROPAGATED_ATTR_LEN:
        text = text[:_MAX_PROPAGATED_ATTR_LEN]
    return text


def _sanitize_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """过滤 None 值并控制元数据键值符合 Langfuse propagate_attributes 约束."""
    if not metadata:
        return None
    cleaned: dict[str, Any] = {}
    for raw_key, raw_val in metadata.items():
        if raw_val is None:
            continue
        key = _sanitize_ascii_attr(str(raw_key))
        if not key:
            continue
        try:
            encoded = json.dumps(raw_val, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raw_val = str(raw_val)
            encoded = json.dumps(raw_val, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > _MAX_PROPAGATED_ATTR_LEN:
            raw_val = str(raw_val)[: _MAX_PROPAGATED_ATTR_LEN - 10]
        cleaned[key] = raw_val
    return cleaned or None


def langfuse_trace_context(
    session_id: str,
    user_id: str = "anonymous",
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    trace_name: str | None = None,
) -> AbstractContextManager[Any]:
    """
    创建 Trace 级属性传播上下文.

    启用时返回 Langfuse propagate_attributes 上下文管理器,
    将 session_id / user_id / tags / metadata / trace_name 透传至所有子 Span 与并行节点;
    未启用时返回 contextlib.nullcontext().
    """
    if not is_langfuse_enabled() or _lf_propagate_attributes is None:
        return nullcontext()
    if get_langfuse_client() is None:
        return nullcontext()

    clean_tags: list[str] | None = None
    if tags:
        deduped: list[str] = []
        seen: set[str] = set()
        for raw_tag in tags:
            tag = _sanitize_ascii_attr(raw_tag)
            if tag and tag not in seen:
                seen.add(tag)
                deduped.append(tag)
        if deduped:
            clean_tags = deduped

    kwargs: dict[str, Any] = {
        "session_id": _sanitize_ascii_attr(session_id),
        "user_id": _sanitize_ascii_attr(user_id or "anonymous"),
        "tags": clean_tags,
        "metadata": _sanitize_metadata(metadata),
        "trace_name": _sanitize_ascii_attr(trace_name),
    }
    return _lf_propagate_attributes(**kwargs)


def observe(
    func: F | None = None,
    *,
    name: str | None = None,
    as_type: str | None = None,
    capture_input: bool | None = None,
    capture_output: bool | None = None,
    transform_to_string: Callable[[Iterable[Any]], str] | None = None,
) -> Any:
    """
    安全封装的 @observe 装饰器.

    - Langfuse 启用时: 委托给 langfuse.observe 创建对应 Span / Retriever / Tool 观测节点.
    - Langfuse 关闭或未配置密钥时: 零开销直接执行原函数, 不触发任何 SDK 初始化或网络请求.
    """

    def decorator(target: F) -> F:
        if _lf_observe is None:
            return target

        decorated_target = _lf_observe(
            name=name,
            as_type=as_type,  # type: ignore[arg-type]
            capture_input=capture_input,
            capture_output=capture_output,
            transform_to_string=transform_to_string,
        )(target)

        if inspect.iscoroutinefunction(target) or (
            getattr(asyncio.coroutines, "_is_coroutine", None) is not None
            and getattr(target, "_is_coroutine", None)
            is getattr(asyncio.coroutines, "_is_coroutine", None)
        ):

            @wraps(target)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                if not is_langfuse_enabled():
                    return await target(*args, **kwargs)
                return await decorated_target(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @wraps(target)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            if not is_langfuse_enabled():
                return target(*args, **kwargs)
            return decorated_target(*args, **kwargs)

        return sync_wrapper  # type: ignore[return-value]

    if func is not None:
        return decorator(func)
    return decorator


def update_current_span(
    *,
    input: Any | None = None,
    output: Any | None = None,
    metadata: dict[str, Any] | None = None,
    level: str | None = None,
    status_message: str | None = None,
) -> None:
    """安全更新当前激活 Span 的输入输出与元数据; 未启用或不在 Span 内时静默忽略."""
    if not is_langfuse_enabled():
        return
    client = get_langfuse_client()
    if client is None:
        return
    try:
        kwargs: dict[str, Any] = {}
        if input is not None:
            kwargs["input"] = input
        if output is not None:
            kwargs["output"] = output
        if metadata is not None:
            kwargs["metadata"] = metadata
        if level is not None:
            kwargs["level"] = level
        if status_message is not None:
            kwargs["status_message"] = status_message
        if kwargs:
            client.update_current_span(**kwargs)
    except Exception as exc:
        logger.debug(f"[调试] 更新当前 Langfuse Span 失败, 已忽略 | error={exc}")


def flush_langfuse() -> None:
    """手动刷新后台待发送 Span 队列 (供短生命周期评测/脚本结尾调用)."""
    if not is_langfuse_enabled() or not _client_initialized or _lf_get_client is None:
        return
    try:
        _lf_get_client().flush()
        logger.debug("[调试] Langfuse 缓冲区已刷新")
    except Exception as exc:
        logger.warning(f"[警告] Langfuse flush 失败 | error={exc}")


def shutdown_langfuse() -> None:
    """优雅关闭 Langfuse 客户端并刷盘残余 Span (供 FastAPI lifespan 退出阶段调用)."""
    global _client_initialized
    if not is_langfuse_enabled() or not _client_initialized or _lf_get_client is None:
        return
    try:
        _lf_get_client().shutdown()
        _client_initialized = False
        logger.info("[提示] Langfuse 客户端已优雅关闭并完成刷盘")
    except Exception as exc:
        logger.warning(f"[警告] Langfuse shutdown 失败 | error={exc}")
