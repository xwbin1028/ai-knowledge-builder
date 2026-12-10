"""
重排模型工具.

职责: 懒加载并复用 BGE Reranker 模型.
边界: 不负责检索与文档截断, 只提供模型实例.
"""
from FlagEmbedding import FlagReranker

from app.shared.config.reranker_config import reranker_config
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.logger import logger

_reranker_model: FlagReranker | None = None


def get_reranker_model() -> FlagReranker:
    """
    获取重排模型单例.

    Returns:
        FlagReranker: 全局复用模型.

    Raises:
        RuntimeError: 模型加载失败.
    """
    global _reranker_model

    if _reranker_model is not None:
        return _reranker_model

    try:
        _reranker_model = FlagReranker(
            model_name_or_path=reranker_config.bge_reranker_large,
            device=reranker_config.bge_reranker_device,
            use_fp16=reranker_config.bge_reranker_fp16,
        )
    except Exception as exc:
        raise business_error(RuntimeError, "", "重排模型加载失败", error=exc) from exc

    logger.info(
        f"[提示] 重排模型就绪 | model={reranker_config.bge_reranker_large} "
        f"| device={reranker_config.bge_reranker_device}"
    )
    return _reranker_model
