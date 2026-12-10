"""
MongoDB 历史对话工具.

职责: 连接 MongoDB, 保存与查询 chat_message 集合.
边界: 不处理业务规则, 不做消息格式转换.
"""
from datetime import datetime
from typing import Any

from bson import ObjectId
from pymongo import MongoClient

from app.shared.config.common import env_str
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.logger import logger


class HistoryMongoTool:
    """MongoDB 历史对话读写工具."""

    def __init__(self) -> None:
        mongo_url: str = env_str("MONGO_URL")
        db_name: str = env_str("MONGO_DB_NAME")
        if not mongo_url:
            raise business_error(ValueError, "", "MongoDB 配置缺失", field="MONGO_URL")
        if not db_name:
            raise business_error(ValueError, "", "MongoDB 配置缺失", field="MONGO_DB_NAME")

        try:
            self.client = MongoClient(mongo_url)
            self.db = self.client[db_name]
            self.chat_message = self.db["chat_message"]
            self.chat_message.create_index([("session_id", 1), ("ts", -1)])
        except Exception as exc:
            raise business_error(RuntimeError, "", "MongoDB 初始化失败", error=exc) from exc

        logger.info(f"[提示] MongoDB 连接成功 | db={db_name}")


# 全局单例, 首次调用时创建
_history_mongo_tool: HistoryMongoTool | None = None


def get_history_mongo_tool() -> HistoryMongoTool:
    """
    获取历史记录工具单例.

    Returns:
        HistoryMongoTool: 全局复用工具.
    """
    global _history_mongo_tool
    if _history_mongo_tool is None:
        _history_mongo_tool = HistoryMongoTool()
    return _history_mongo_tool


def clear_history(session_id: str) -> int:
    """
    清空指定会话的历史记录.

    Args:
        session_id: 会话 ID.

    Returns:
        int: 删除条数.

    Raises:
        RuntimeError: 删除失败.
    """
    mongo_tool = get_history_mongo_tool()
    try:
        result = mongo_tool.chat_message.delete_many({"session_id": session_id})
    except Exception as exc:
        raise business_error(
            RuntimeError, session_id, "历史记录删除失败", error=exc
        ) from exc

    logger.info(
        f"[提示] session_id={session_id} | 历史记录已删除 | count={result.deleted_count}"
    )
    return result.deleted_count


def save_chat_message(
    session_id: str,
    role: str,
    text: str,
    rewritten_query: str = "",
    item_names: list[str] | None = None,
    image_urls: list[str] | None = None,
    message_id: str | None = None,
) -> str:
    """
    新增或更新一条历史记录.

    Args:
        session_id: 会话 ID.
        role: 消息角色 user 或 assistant.
        text: 消息内容.
        rewritten_query: 改写后的问题.
        item_names: 关联商品名称.
        image_urls: 关联图片地址.
        message_id: 传入时更新指定记录, 否则新增.

    Returns:
        str: 记录 ID.

    Raises:
        RuntimeError: 写入或更新失败.
    """
    document: dict[str, Any] = {
        "session_id": session_id,
        "role": role,
        "text": text,
        "rewritten_query": rewritten_query or "",
        "item_names": item_names or [],
        "image_urls": image_urls or [],
        "ts": datetime.now().timestamp(),
    }

    mongo_tool = get_history_mongo_tool()
    try:
        if message_id:
            mongo_tool.chat_message.update_one(
                {"_id": ObjectId(message_id)},
                {"$set": document},
            )
            return message_id

        result = mongo_tool.chat_message.insert_one(document)
        return str(result.inserted_id)
    except Exception as exc:
        raise business_error(
            RuntimeError, session_id, "历史记录写入失败", error=exc
        ) from exc


def update_message_item_names(ids: list[str], item_names: list[str]) -> int:
    """
    批量更新历史记录的商品名称.

    Args:
        ids: 记录 ID 列表.
        item_names: 新商品名称列表.

    Returns:
        int: 实际更新条数.

    Raises:
        RuntimeError: 更新失败.
    """
    mongo_tool = get_history_mongo_tool()
    try:
        object_ids = [ObjectId(item_id) for item_id in ids]
        result = mongo_tool.chat_message.update_many(
            {"_id": {"$in": object_ids}},
            {"$set": {"item_names": item_names}},
        )
    except Exception as exc:
        raise business_error(RuntimeError, "", "历史记录更新失败", error=exc) from exc

    logger.info(f"[提示] 历史记录商品名称已更新 | count={result.modified_count}")
    return result.modified_count


def get_recent_messages(session_id: str, limit: int = 10) -> list[dict[str, Any]]:
    """
    查询会话最近的历史记录, 按时间正序返回.

    Args:
        session_id: 会话 ID.
        limit: 最多返回条数.

    Returns:
        list[dict[str, Any]]: 历史记录列表, 按时间正序.

    Raises:
        RuntimeError: 查询失败.
    """
    mongo_tool = get_history_mongo_tool()
    try:
        cursor = (
            mongo_tool.chat_message.find({"session_id": session_id})
            .sort("ts", -1)
            .limit(limit)
        )
        message_list = list(cursor)
    except Exception as exc:
        raise business_error(
            RuntimeError, session_id, "历史记录查询失败", error=exc
        ) from exc

    message_list.reverse()
    return message_list
