"""
查询接口的请求与响应模型.

职责: 定义查询 流式查询 历史记录接口的数据结构.
"""
from pydantic import BaseModel


class QueryRequest(BaseModel):
    """查询请求."""

    query: str
    session_id: str
    is_stream: bool
    tags: list[str] | None = None
    user_id: str | None = None


class QueryAsyncResponse(BaseModel):
    """异步查询响应."""

    message: str
    session_id: str


class QueryResponse(BaseModel):
    """同步查询响应."""

    message: str
    session_id: str
    answer: str
    done_list: list[str]
    image_urls: list[str]


class HistoryDeleteResponse(BaseModel):
    """删除历史记录响应."""

    message: str
    deleted_count: int


class HistoryItemResponse(BaseModel):
    """单条历史记录."""

    id: str
    session_id: str
    role: str
    text: str
    rewritten_query: str
    item_names: list[str]
    image_urls: list[str]
    ts: float


class HistoryResponse(BaseModel):
    """历史记录列表响应."""

    session_id: str
    items: list[HistoryItemResponse]
