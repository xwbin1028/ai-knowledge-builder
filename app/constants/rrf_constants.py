"""
RRF 融合常量.

职责: 定义 RRF 融合权重 平滑参数与截取数量.
支持通过环境变量覆盖 (NODE_RRF_WEIGHT_EMBEDDING / NODE_RRF_WEIGHT_HYDE / NODE_RRF_K / NODE_RRF_TOP_K).
"""
from typing import Final

from app.shared.config.common import env_float, env_int

# 两路检索的融合权重
NODE_RRF_WEIGHT_EMBEDDING: Final[float] = env_float("NODE_RRF_WEIGHT_EMBEDDING", 0.6)
NODE_RRF_WEIGHT_HYDE: Final[float] = env_float("NODE_RRF_WEIGHT_HYDE", 0.4)

# RRF 平滑参数
NODE_RRF_K: Final[int] = env_int("NODE_RRF_K", 60)

# 融合后截取数量 (批次三调优甜蜜点: 12, 兼顾高召回与 CPU Rerank 低延迟)
NODE_RRF_TOP_K: Final[int] = env_int("NODE_RRF_TOP_K", 12)
