"""
Milvus 客户端工具.

职责: 懒加载客户端, 组装混合检索请求并执行检索.
边界: 不建集合, 不负责业务字段归一化.
"""
from typing import Any

from pymilvus import AnnSearchRequest, MilvusClient, WeightedRanker

from app.shared.config.milvus_config import milvus_config
from app.shared.runtime.error_utils import business_error
from app.shared.runtime.logger import logger

# 全局客户端, 首次调用时创建
_milvus_client: MilvusClient | None = None


def get_milvus_client() -> MilvusClient:
    """
    获取全局 Milvus 客户端.

    业务逻辑:
        1. 已初始化则直接返回
        2. 校验 MILVUS_URL
        3. 创建客户端并缓存

    Returns:
        MilvusClient: 全局复用客户端.

    Raises:
        ValueError: 缺少 MILVUS_URL.
        RuntimeError: 客户端初始化失败.
    """
    global _milvus_client

    # 1. 已初始化则直接返回
    if _milvus_client is not None:
        return _milvus_client

    # 2. 校验 MILVUS_URL
    if not milvus_config.milvus_url:
        raise business_error(ValueError, "", "Milvus 配置缺失", field="MILVUS_URL")

    # 3. 创建客户端并缓存
    try:
        _milvus_client = MilvusClient(uri=milvus_config.milvus_url)
    except Exception as exc:
        raise business_error(RuntimeError, "", "Milvus 客户端初始化失败", error=exc) from exc

    logger.info(f"[提示] Milvus 客户端就绪 | uri={milvus_config.milvus_url}")
    return _milvus_client


def create_hybrid_search_requests(
    dense_vector: list[float],
    sparse_vector: dict[int, float],
    *,
    dense_params: dict[str, Any] | None = None,
    sparse_params: dict[str, Any] | None = None,
    expr: str | None = None,
    limit: int = 5,
) -> list[AnnSearchRequest]:
    """
    组装稠密与稀疏两路检索请求.

    Args:
        dense_vector: 稠密查询向量.
        sparse_vector: 稀疏查询向量.
        dense_params: 稠密检索参数, 默认 COSINE.
        sparse_params: 稀疏检索参数, 默认 IP.
        expr: 过滤表达式.
        limit: 单路召回条数.

    Returns:
        list[AnnSearchRequest]: 稠密请求与稀疏请求.
    """
    if dense_params is None:
        dense_params = {"metric_type": "COSINE"}
    if sparse_params is None:
        sparse_params = {"metric_type": "IP"}

    dense_request = AnnSearchRequest(
        data=[dense_vector],
        anns_field="dense_vector",
        param=dense_params,
        expr=expr,
        limit=limit,
    )
    sparse_request = AnnSearchRequest(
        data=[sparse_vector],
        anns_field="sparse_vector",
        param=sparse_params,
        expr=expr,
        limit=limit,
    )
    return [dense_request, sparse_request]


def hybrid_search(
    client: MilvusClient,
    collection_name: str,
    reqs: list[AnnSearchRequest],
    *,
    ranker_weights: tuple[float, float] = (0.5, 0.5),
    norm_score: bool = False,
    limit: int = 5,
    output_fields: list[str] | None = None,
    search_params: dict[str, Any] | None = None,
) -> list[list[dict[str, Any]]]:
    """
    执行稠密加稀疏混合检索.

    Args:
        client: Milvus 客户端.
        collection_name: 集合名.
        reqs: 稠密与稀疏检索请求.
        ranker_weights: 两路结果的融合权重.
        norm_score: 是否先归一化分数.
        limit: 最终返回条数.
        output_fields: 返回字段.
        search_params: 检索参数.

    Returns:
        list[list[dict[str, Any]]]: Milvus 原始检索结果.

    Raises:
        RuntimeError: Milvus 混合检索失败.
    """
    if output_fields is None:
        output_fields = ["item_name"]

    ranker = WeightedRanker(
        ranker_weights[0],
        ranker_weights[1],
        norm_score=norm_score,
    )
    try:
        result = client.hybrid_search(
            collection_name=collection_name,
            reqs=reqs,
            ranker=ranker,
            limit=limit,
            output_fields=output_fields,
            search_params=search_params,
        )
    except Exception as exc:
        raise business_error(
            RuntimeError, "", "Milvus 混合检索失败", collection=collection_name, error=exc
        ) from exc

    result_count = len(result[0]) if result and result[0] else 0
    logger.info(
        f"[提示] Milvus 混合检索完成 | collection={collection_name} | count={result_count}"
    )
    return result
