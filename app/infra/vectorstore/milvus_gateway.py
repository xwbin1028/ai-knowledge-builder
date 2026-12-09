"""
Milvus 网关.

职责: 统一提供集合名与客户端, 业务侧不直接读配置.
边界: 不负责建集合与读写数据.
"""
from typing import Any
from pymilvus import MilvusClient
from app.shared.clients.milvus_utils import create_hybrid_search_requests, hybrid_search
from app.infra.config.providers import infra_config
from app.shared.clients.milvus_utils import get_milvus_client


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
            expr: str = None,
            limit: int = 5,
    ):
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
            reqs: list[Any],
            ranker_weights: tuple[float, float] = (0.5, 0.5),
            norm_score: bool = False,
            limit: int = 5,
            output_fields: list[str] | None = None,
            search_params: dict | None = None,
    ):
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
