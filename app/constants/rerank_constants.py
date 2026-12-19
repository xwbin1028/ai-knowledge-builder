"""
重排常量.

职责: 定义重排模型的上下文限制 压缩比例 与动态截取阈值.
支持通过环境变量覆盖 (RERANK_MAX_TOP_K / RERANK_MIN_TOP_K / RERANK_GAP_RATIO / RERANK_GAP_ABS).
"""
from typing import Final

from app.shared.config.common import env_float, env_int

# 动态截取的最大数量 (批次三调优锁定: 9)
RERANK_MAX_TOP_K: Final[int] = env_int("RERANK_MAX_TOP_K", 9)

# 动态截取的最小数量 (批次三调优锁定: 5, 保证多主题问答如 Q02/Q21 不丢关键片段)
RERANK_MIN_TOP_K: Final[int] = env_int("RERANK_MIN_TOP_K", 5)

# 分数断崖比例 (前 - 后) / 前 (批次三 3-C2 调优锁定: 0.25)
RERANK_GAP_RATIO: Final[float] = env_float("RERANK_GAP_RATIO", 0.25)

# 分数断崖绝对值 (前 - 后) (批次三 3-C2 调优锁定: 0.3)
RERANK_GAP_ABS: Final[float] = env_float("RERANK_GAP_ABS", 0.3)

# 重排模型上下文长度
RERANK_MAX_INPUT_TOKENS: Final[int] = 512

# token 与字符的经验比例 120 token 约等于 100 字符
RERANK_SUMMARY_CHAR_RATIO: Final[float] = 1.2

# 压缩后的最小字符数
RERANK_MIN_SUMMARY_CHARS: Final[int] = 50
