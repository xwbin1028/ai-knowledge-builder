"""
导入模块 HTTP 接口.

职责: 提供导入页面 文件上传与任务状态查询.
边界: 只做参数校验与任务调度, 业务逻辑在图节点中.
"""
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from mimetypes import guess_type
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.api.schema.import_schema import StatusResponse, UploadResponse
from app.constants.http_constants import (
    HTTP_STATUS_BAD_REQUEST,
    HTTP_STATUS_NOT_FOUND,
    HTTP_STATUS_OK,
)
from app.process.import_.agent.main_graph import import_graph_app
from app.process.import_.agent.state import ImportGraphState, create_default_state
from app.shared.runtime.logger import PROJECT_ROOT, logger
from app.shared.runtime.observability import (
    build_langchain_callbacks,
    check_langfuse_auth,
    langfuse_trace_context,
    observe,
    shutdown_langfuse,
    update_current_span,
)
from app.shared.utils.task_utils import (
    TASK_STATUS_COMPLETED,
    TASK_STATUS_FAILED,
    TASK_STATUS_PENDING,
    TASK_STATUS_PROCESSING,
    get_done_task_list,
    get_running_task_list,
    get_task_status,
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
    title="导入模块接口",
    description="文档导入与任务状态查询",
    lifespan=lifespan,
)


@app.get("/html")
def return_import_html() -> FileResponse:
    """
    返回导入页面.

    Returns:
        FileResponse: 导入页面 HTML.

    Raises:
        HTTPException: 页面文件不存在.
    """
    html_file_po: Path = PROJECT_ROOT / "app" / "resources" / "html" / "import.html"
    if not html_file_po.is_file():
        raise HTTPException(status_code=HTTP_STATUS_NOT_FOUND, detail="导入页面不存在")
    return FileResponse(
        path=str(html_file_po),
        media_type=guess_type(str(html_file_po))[0] or "text/html",
    )


@observe(name="rag-import", capture_input=False, capture_output=False)
def _execute_import_graph(state: ImportGraphState) -> ImportGraphState:
    """在顶层 rag-import Span 内执行导入图并挂载 LangChain CallbackHandler."""
    local_file_path = str(state.get("local_file_path") or "")
    update_current_span(
        input={
            "task_id": state.get("task_id", ""),
            "file_name": Path(local_file_path).name if local_file_path else "",
        }
    )
    callbacks = build_langchain_callbacks()
    if callbacks:
        result_state: ImportGraphState = import_graph_app.invoke(
            state,
            config={"callbacks": callbacks},
        )
    else:
        result_state = import_graph_app.invoke(state)
    update_current_span(
        output={
            "md_path": result_state.get("md_path"),
            "item_name": result_state.get("item_name"),
            "chunk_count": len(result_state.get("chunks") or []),
        }
    )
    return result_state


def invoke_import_graph(task_id: str, local_file_path: str, local_file_dir: str) -> None:
    """
    后台执行导入图.

    业务逻辑:
        1. 创建初始 state
        2. 标记任务为处理中
        3. 执行导入图
        4. 成功或失败后更新任务状态

    Args:
        task_id: 任务 ID.
        local_file_path: 输入文件路径.
        local_file_dir: 输出目录.
    """
    state: ImportGraphState = create_default_state(
        task_id=task_id,
        local_file_path=local_file_path,
        local_file_dir=local_file_dir,
    )
    logger.info(
        f"[提示] task_id={task_id} | 开始导入 "
        f"| file={local_file_path} | dir={local_file_dir}"
    )

    try:
        update_task_status(task_id, TASK_STATUS_PROCESSING)
        with langfuse_trace_context(
            session_id=task_id,
            user_id="import-worker",
            tags=["import"],
            metadata={
                "file_name": Path(local_file_path).name,
                "entry": "import_server",
            },
            trace_name="rag-import",
        ):
            result_state: ImportGraphState = _execute_import_graph(state)
        update_task_status(task_id, TASK_STATUS_COMPLETED)
        logger.info(
            f"[提示] task_id={task_id} | 导入完成 "
            f"| md_path={result_state.get('md_path')}"
        )
    except Exception:
        logger.exception(f"[异常] task_id={task_id} | 导入流程异常")
        update_task_status(task_id, TASK_STATUS_FAILED)


@app.post("/upload")
def upload_file(tasks: BackgroundTasks,files: list[UploadFile] = File(...)) -> UploadResponse:
    """
    上传文件并启动后台导入.

    Args:
        tasks: FastAPI 后台任务.
        files: 上传文件列表, 当前只取第一个.

    Returns:
        UploadResponse: 任务 ID 列表.

    Raises:
        HTTPException: 没有文件或文件名为空.
    """
    if not files:
        raise HTTPException(status_code=HTTP_STATUS_BAD_REQUEST, detail="请上传文件")

    current_file: UploadFile = files[0]
    file_name = current_file.filename

    task_id: str = str(uuid.uuid4())
    local_dir_po: Path = (
        PROJECT_ROOT / "output" / datetime.now().strftime("%Y%m%d") / task_id
    )
    local_dir_po.mkdir(parents=True, exist_ok=True)
    local_file_po: Path = local_dir_po / file_name

    with local_file_po.open("wb") as output_file:
        shutil.copyfileobj(current_file.file, output_file)

    tasks.add_task(
        invoke_import_graph,
        task_id=task_id,
        local_file_path=str(local_file_po),
        local_file_dir=str(local_dir_po),
    )
    logger.info(f"[提示] task_id={task_id} | 文件已上传 | file={file_name}")

    return UploadResponse(
        code=HTTP_STATUS_OK,
        message=f"{file_name} 已上传, 正在解析",
        task_ids=[task_id],
    )


@app.get("/status/{task_id}", response_model=StatusResponse)
def get_import_status(task_id: str) -> StatusResponse:
    """
    查询导入任务状态.

    Args:
        task_id: 任务 ID.

    Returns:
        StatusResponse: 任务状态与节点进度.
    """
    status: str = get_task_status(task_id) or TASK_STATUS_PENDING
    return StatusResponse(
        code=HTTP_STATUS_OK,
        task_id=task_id,
        status=status,
        done_list=get_done_task_list(task_id),
        running_list=get_running_task_list(task_id),
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app=app, host="0.0.0.0", port=8000)