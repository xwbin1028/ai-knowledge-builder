"""
任务进度追踪.

职责: 单进程内存态记录每个任务的运行节点 完成节点 状态与结果.
边界: 不持久化, 多实例部署需要换成 Redis.
"""
from app.constants.node_constants import (
    NODE_ANSWER_OUTPUT,
    NODE_BGE_EMBEDDING,
    NODE_DOCUMENT_SPLIT,
    NODE_END,
    NODE_ENTRY,
    NODE_IMPORT_MILVUS,
    NODE_ITEM_NAME_CONFIRM,
    NODE_ITEM_NAME_RECOGNITION,
    NODE_JOIN,
    NODE_MD_IMG,
    NODE_MULTI_SEARCH,
    NODE_PDF_TO_MD,
    NODE_QUERY_KG,
    NODE_RERANK,
    NODE_RRF,
    NODE_SEARCH_EMBEDDING,
    NODE_SEARCH_EMBEDDING_HYDE,
    NODE_WEB_SEARCH_MCP,
)
from app.shared.utils.sse_utils import push_to_session

# key: task_id, value: 运行中的节点名
_tasks_running_list: dict[str, list[str]] = {}
# key: task_id, value: 已完成的节点名
_tasks_done_list: dict[str, list[str]] = {}
# key: task_id, value: 状态字符串
_tasks_status: dict[str, str] = {}
# key: task_id, value: 结果字段, 如 answer
_tasks_result: dict[str, dict[str, str]] = {}

TASK_STATUS_PENDING = "pending"
TASK_STATUS_PROCESSING = "processing"
TASK_STATUS_COMPLETED = "completed"
TASK_STATUS_FAILED = "failed"

# 节点名 -> 前端展示名
_NODE_NAME_TO_CN: dict[str, str] = {
    "upload_file": "开始上传文件",
    NODE_ENTRY: "检查文件",
    NODE_PDF_TO_MD: "PDF 转 Markdown",
    NODE_MD_IMG: "Markdown 图片处理",
    NODE_ITEM_NAME_RECOGNITION: "主体名称识别",
    NODE_DOCUMENT_SPLIT: "文档切分",
    NODE_BGE_EMBEDDING: "向量生成",
    NODE_IMPORT_MILVUS: "导入向量库",
    NODE_END: "处理完成",
    "END": "处理完成",
    NODE_ITEM_NAME_CONFIRM: "确认问题产品",
    NODE_ANSWER_OUTPUT: "生成答案",
    NODE_RERANK: "重排序",
    NODE_RRF: "倒排融合",
    NODE_WEB_SEARCH_MCP: "网络搜索",
    NODE_SEARCH_EMBEDDING: "切片搜索",
    NODE_SEARCH_EMBEDDING_HYDE: "切片搜索, 假设性文档",
    NODE_MULTI_SEARCH: "多路搜索",
    NODE_QUERY_KG: "查询知识图谱",
    NODE_JOIN: "多路搜索合并",
}


def _ensure_task(task_id: str) -> None:
    """确保 task_id 的数据结构存在."""
    _tasks_running_list.setdefault(task_id, [])
    _tasks_done_list.setdefault(task_id, [])
    _tasks_result.setdefault(task_id, {})


def _to_cn(node_name: str) -> str:
    """节点名转前端展示名, 无映射时返回原名."""
    return _NODE_NAME_TO_CN.get(node_name, node_name)


def add_running_task(task_id: str, node_name: str, is_stream: bool = False) -> None:
    """上报运行中的节点."""
    _ensure_task(task_id)
    running_list = _tasks_running_list[task_id]
    if node_name not in running_list:
        running_list.append(node_name)
    if is_stream:
        push_task_progress(task_id)


def add_done_task(task_id: str, node_name: str, is_stream: bool = False) -> None:
    """上报已完成的节点, 并从运行中移除同名节点."""
    _ensure_task(task_id)
    _tasks_running_list[task_id] = [
        name for name in _tasks_running_list[task_id] if name != node_name
    ]
    done_list = _tasks_done_list[task_id]
    if node_name not in done_list:
        done_list.append(node_name)
    if is_stream:
        push_task_progress(task_id)


def set_task_result(task_id: str, key: str, value: str) -> None:
    """写入任务结果字段."""
    _ensure_task(task_id)
    _tasks_result[task_id][key] = value


def get_task_result(task_id: str, key: str, default: str = "") -> str:
    """读取任务结果字段."""
    _ensure_task(task_id)
    return _tasks_result.get(task_id, {}).get(key, default)


def get_task_status(task_id: str) -> str:
    """读取任务状态, 未设置时返回空字符串."""
    return _tasks_status.get(task_id, "")


def get_done_task_list(task_id: str) -> list[str]:
    """读取已完成节点, 返回中文展示名."""
    _ensure_task(task_id)
    return [_to_cn(name) for name in _tasks_done_list.get(task_id, [])]


def get_running_task_list(task_id: str) -> list[str]:
    """读取运行中节点, 返回中文展示名."""
    _ensure_task(task_id)
    return [_to_cn(name) for name in _tasks_running_list.get(task_id, [])]


def update_task_status(task_id: str, status_name: str, push_queue: bool = False) -> None:
    """更新任务状态."""
    _tasks_status[task_id] = status_name
    if push_queue:
        push_task_progress(task_id)


def push_task_progress(task_id: str) -> None:
    """推送一次任务进度."""
    push_to_session(
        task_id,
        "progress",
        {
            "status": get_task_status(task_id),
            "done_list": get_done_task_list(task_id),
            "running_list": get_running_task_list(task_id),
        },
    )


def clear_task(task_id: str) -> None:
    """清理任务的全部内存数据."""
    _tasks_running_list.pop(task_id, None)
    _tasks_done_list.pop(task_id, None)
    _tasks_status.pop(task_id, None)
    _tasks_result.pop(task_id, None)
