"""
历史记录仓储.

职责: 给查询层提供历史对话的读 写 删入口, 底层使用 MongoDB.
边界: 不处理业务规则与消息格式转换.
"""
from app.shared.clients.mongo_history_utils import (
    clear_history,
    get_recent_messages,
    save_chat_message,
    update_message_item_names,
)


class HistoryRepository:
    """历史记录仓储, 全局单例 history_repository."""

    def list_recent(self, session_id: str, limit: int = 10) -> list[dict]:
        """
        查询会话最近的历史记录.

        Args:
            session_id: 会话 ID.
            limit: 最多返回条数.

        Returns:
            list[dict]: 历史记录列表.
        """
        return get_recent_messages(session_id, limit=limit)

    def save_message(
        self,
        *,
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
            message_id: 传入时更新指定记录.

        Returns:
            str: 记录 ID.
        """
        return save_chat_message(
            session_id=session_id,
            role=role,
            text=text,
            rewritten_query=rewritten_query,
            item_names=item_names,
            image_urls=image_urls,
            message_id=message_id,
        )

    def clear_session(self, session_id: str) -> int:
        """
        清空会话历史.

        Args:
            session_id: 会话 ID.

        Returns:
            int: 删除条数.
        """
        return clear_history(session_id)

    def update_item_names(self, ids: list[str], item_names: list[str]) -> int:
        """
        批量更新历史记录的商品名称.

        Args:
            ids: 记录 ID 列表.
            item_names: 新商品名称列表.

        Returns:
            int: 更新条数.
        """
        return update_message_item_names(ids, item_names)


history_repository = HistoryRepository()
