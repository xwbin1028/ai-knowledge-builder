"""
节点: Markdown 图片增强.

读取 state 的 md_path, 为图片生成说明并替换地址, 回写 md_content 与 md_path.
"""
from app.constants.node_constants import NODE_MD_IMG
from app.process.import_.agent.state import ImportGraphState
from app.rag.import_.enrich_markdown_images import enrich_markdown_images
from app.shared.runtime.logger import node_log
from app.shared.utils.task_utils import add_done_task, add_running_task


@node_log(NODE_MD_IMG)
def node_md_img(state: ImportGraphState) -> ImportGraphState:
    """
    节点: Markdown 图片增强.

    Args:
        state: 图全局状态.

    Returns:
        ImportGraphState: 图片地址已替换的状态.
    """
    add_running_task(state["task_id"], NODE_MD_IMG)
    state = enrich_markdown_images(state)
    add_done_task(state["task_id"], NODE_MD_IMG)
    return state
