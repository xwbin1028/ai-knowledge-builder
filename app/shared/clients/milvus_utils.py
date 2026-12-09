"""
Milvus 客户端工具.

职责: 懒加载并复用全局 MilvusClient.
边界: 不建集合, 不读写数据.
"""
from app.shared.runtime.error_utils import business_error
from pymilvus import MilvusClient, AnnSearchRequest, WeightedRanker
from app.shared.config.milvus_config import milvus_config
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


def create_hybrid_search_requests(dense_vector, sparse_vector, dense_params=None, sparse_params=None, expr=None,
                                  limit=5):
    """
    构建Milvus混合搜索请求对象
    分别创建稠密/稀疏向量的搜索请求，用于后续混合搜索融合
    :param dense_vector: 文本生成的稠密向量
    :param sparse_vector: 文本生成的稀疏向量
    :param dense_params: 稠密向量搜索参数，默认使用余弦相似度
    :param sparse_params: 稀疏向量搜索参数，默认使用内积相似度
    :param expr: 搜索过滤表达式，用于精准筛选数据
    :param limit: 单向量搜索返回结果数量，默认5
    :return: 搜索请求列表，包含[dense_req, sparse_req]
    """
    # 稠密向量默认搜索参数：余弦相似度（COSINE），适配BGE-M3稠密向量并与建库参数保持一致
    if dense_params is None:
        dense_params = {"metric_type": "COSINE"}  # 改成COSINE 创建表的时候COSINE
    # 稀疏向量默认搜索参数：内积（IP），适配BGE-M3稀疏向量
    if sparse_params is None:
        sparse_params = {"metric_type": "IP"}

    # 构建稠密向量搜索请求，关联Milvus的dense_vector字段 近似最近邻（ANN）检索请求的核心类
    dense_req = AnnSearchRequest(
        data=[dense_vector],
        anns_field="dense_vector",
        param=dense_params,
        expr=expr,
        # 单向量检索 search( filter = "条件" ) ||   expr="item_name in itemnames"   # 混合搜索的过滤条件   # 单列搜索 过滤条件 filter =
        limit=limit
    )

    # 构建稀疏向量搜索请求，关联Milvus的sparse_vector字段
    sparse_req = AnnSearchRequest(
        data=[sparse_vector],
        anns_field="sparse_vector",
        param=sparse_params,
        expr=expr,
        limit=limit
    )

    return [dense_req, sparse_req]


def hybrid_search(client, collection_name, reqs, ranker_weights=(0.5, 0.5), norm_score=False, limit=5,
                  output_fields=None, search_params=None):
    """
    执行Milvus稠密+稀疏向量混合搜索
    基于WeightedRanker实现双向量搜索结果加权融合，提升检索准确性
    :param client: MilvusClient实例
    :param collection_name: 集合名称
    :param reqs: 搜索请求列表，固定为[dense_req, sparse_req]
    :param ranker_weights: 加权融合权重，默认(0.5,0.5)，依次对应稠密/稀疏向量
    :param norm_score: 是否归一化评分后再融合，避免评分量级差异导致权重失效
    :param limit: 混合搜索最终返回结果数量，默认5
    :param output_fields: 需要返回的字段列表，默认返回item_name
    :param search_params: 搜索参数，如ef/topk等，默认None
    :return: 混合搜索结果列表，搜索失败返回None
    """
    try:
        # 初始化加权排名器：按权重融合稠密/稀疏向量的搜索结果
        # norm_score=True：先将两个向量评分归一化到0~1区间，再加权计算
        # 加权排名器  WeightedRanker(*nums 1 ,2, 3,4,5 ... ->  reqs=reqs 列表长度 )
        # -1 1 0 1 -> norm_score=norm_score -> 0 1
        rerank = WeightedRanker(ranker_weights[0], ranker_weights[1], norm_score=norm_score)
        # 融合互惠排名器
        # rrf_reranker = RRFRanker(k=60)  # k平滑参数 一般为60  调小 -> 加到排名影响 调大 -> 减少排名影响

        # 默认返回字段：文档标识字段
        if output_fields is None:
            output_fields = ["item_name"]

        # 执行混合搜索：融合稠密+稀疏向量结果，按权重重新排序
        res = client.hybrid_search(
            collection_name=collection_name,
            reqs=reqs,
            ranker=rerank,
            limit=limit,
            output_fields=output_fields,
            search_params=search_params
        )
        # res [[{id:111,distance:0.9,entity:{item_name:烫金机}},{},{},{},{}]]  || data = [1,2,3] => [[],[],[]]
        logger.info(f"Milvus混合搜索完成，集合[{collection_name}]共检索到{len(res[0])}条结果")
        return res
    except Exception as e:
        logger.error(f"Milvus混合搜索执行失败，集合[{collection_name}]：{str(e)}", exc_info=True)
        return None
