"""
Milvus 网关.

职责: 统一提供集合名 客户端与混合检索入口.
边界: 不建集合, 不负责业务字段归一化.
"""
from typing import Any

from pymilvus import AnnSearchRequest, MilvusClient

from app.infra.config.providers import infra_config
from app.shared.clients.milvus_utils import (
    create_hybrid_search_requests,
    get_milvus_client,
    hybrid_search,
)


class MilvusGateway:
    """Milvus 配置与访问入口, 全局单例 milvus_gateway."""

    @property
    def chunks_collection(self) -> str:
        """文档切片集合名."""
        return infra_config.milvus.chunks_collection

    @property
    def item_name_collection(self) -> str:
        """主体名称集合名."""
        return infra_config.milvus.item_name_collection

    @property
    def client(self) -> MilvusClient:
        """全局 Milvus 客户端."""
        return get_milvus_client()

    def create_requests(
        self,
        dense_vector: list[float],
        sparse_vector: dict[int, float],
        *,
        expr: str | None = None,
        limit: int = 5,
    ) -> list[AnnSearchRequest]:
        """
        组装稠密与稀疏检索请求.

        Args:
            dense_vector: 稠密查询向量.
            sparse_vector: 稀疏查询向量.
            expr: 过滤表达式.
            limit: 单路召回条数.

        Returns:
            list[AnnSearchRequest]: 两路检索请求.
        """
        return create_hybrid_search_requests(
            dense_vector=dense_vector,
            sparse_vector=sparse_vector,
            expr=expr,
            limit=limit,
        )

    def hybrid_search(
        self,
        *,
        collection_name: str,
        reqs: list[AnnSearchRequest],
        ranker_weights: tuple[float, float] = (0.5, 0.5),
        norm_score: bool = False,
        limit: int = 5,
        output_fields: list[str] | None = None,
        search_params: dict[str, Any] | None = None,
    ) -> list[list[dict[str, Any]]]:
        """
        执行稠密加稀疏混合检索.

        Args:
            collection_name: 集合名.
            reqs: 检索请求.
            ranker_weights: 融合权重.
            norm_score: 是否先归一化分数.
            limit: 返回条数.
            output_fields: 返回字段.
            search_params: 检索参数.

        Returns:
            list[list[dict[str, Any]]]: Milvus 原始检索结果.
        """
        return hybrid_search(
            client=self.client,
            collection_name=collection_name,
            reqs=reqs,
            ranker_weights=ranker_weights,
            norm_score=norm_score,
            limit=limit,
            output_fields=output_fields,
            search_params=search_params,
        )


# 全局唯一网关, 全项目复用
milvus_gateway = MilvusGateway()
