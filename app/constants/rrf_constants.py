"""
RRF 融合常量.

职责: 定义 RRF 融合权重 平滑参数与截取数量.
"""
from typing import Final

# 两路检索的融合权重
NODE_RRF_WEIGHT_EMBEDDING: Final[float] = 0.6
NODE_RRF_WEIGHT_HYDE: Final[float] = 0.4

# RRF 平滑参数
NODE_RRF_K: Final[int] = 60

# 融合后截取数量
NODE_RRF_TOP_K: Final[int] = 5
