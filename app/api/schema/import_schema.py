"""
导入接口的响应模型.

职责: 定义上传接口与任务状态接口的返回结构.
"""
from pydantic import BaseModel


class UploadResponse(BaseModel):
    """上传接口响应."""

    code: int
    message: str
    task_ids: list[str]


class StatusResponse(BaseModel):
    """任务状态接口响应."""

    code: int
    task_id: str
    status: str
    done_list: list[str]
    running_list: list[str]
