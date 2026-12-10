"""
BGE-M3 向量工具.

职责: 懒加载 BGE-M3, 为文本列表生成稠密与稀疏向量.
边界: 不负责向量入库与检索.
"""
from typing import Any

from pymilvus.model.hybrid import BGEM3EmbeddingFunction

from app.shared.config.embedding_config import embedding_config
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.logger import logger

_DEFAULT_EMBEDDING_MODEL = "BAAI/bge-m3"
_DEFAULT_EMBEDDING_DEVICE = "cpu"
_bge_m3_ef: BGEM3EmbeddingFunction | None = None


def get_bge_m3_ef() -> BGEM3EmbeddingFunction:
    """
    获取 BGE-M3 模型单例.

    Returns:
        BGEM3EmbeddingFunction: 全局复用模型.

    Raises:
        RuntimeError: 模型加载失败.
    """
    global _bge_m3_ef
    if _bge_m3_ef is not None:
        return _bge_m3_ef

    model_name: str = (
        embedding_config.bge_m3_path
        or embedding_config.bge_m3
        or _DEFAULT_EMBEDDING_MODEL
    )
    device: str = embedding_config.bge_device or _DEFAULT_EMBEDDING_DEVICE

    logger.info(
        f"[提示] 开始加载 BGE-M3 模型 | model={model_name} "
        f"| device={device} | fp16={embedding_config.bge_fp16}"
    )
    try:
        _bge_m3_ef = BGEM3EmbeddingFunction(
            model_name=model_name,
            device=device,
            use_fp16=embedding_config.bge_fp16,
            normalize_embeddings=True,
        )
    except Exception as exc:
        raise business_error(
            RuntimeError, "", "BGE-M3 模型加载失败", model=model_name, error=exc
        ) from exc

    logger.info(f"[提示] BGE-M3 模型就绪 | model={model_name}")
    return _bge_m3_ef


def generate_embeddings(texts: list[str]) -> dict[str, list[Any]]:
    """
    为文本列表生成稠密与稀疏向量.

    Args:
        texts: 待向量化文本列表.

    Returns:
        dict[str, list[Any]]: dense 为向量列表, sparse 为 token id 到权重的字典列表.

    Raises:
        ValueError: texts 不是非空字符串列表.
        RuntimeError: 向量生成失败.
    """
    if not isinstance(texts, list) or not texts:
        raise business_error(ValueError, "", "texts 必须是非空列表")
    if any(not isinstance(text, str) for text in texts):
        raise business_error(ValueError, "", "texts 必须全部是字符串")

    model = get_bge_m3_ef()
    try:
        embeddings = model.encode_documents(texts)
    except Exception as exc:
        raise business_error(
            RuntimeError, "", "BGE-M3 向量生成失败", count=len(texts), error=exc
        ) from exc

    sparse_matrix = embeddings["sparse"]
    sparse_list: list[dict[int, float]] = []
    for index in range(len(texts)):
        start = sparse_matrix.indptr[index]
        end = sparse_matrix.indptr[index + 1]
        sparse_list.append(
            {
                int(token): float(weight)
                for token, weight in zip(
                    sparse_matrix.indices[start:end].tolist(),
                    sparse_matrix.data[start:end].tolist(),
                )
            }
        )

    logger.info(f"[提示] BGE-M3 向量生成完成 | count={len(texts)}")
    return {
        "dense": [vector.tolist() for vector in embeddings["dense"]],
        "sparse": sparse_list,
    }
