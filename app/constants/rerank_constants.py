"""
重排常量.

职责: 定义重排模型的上下文限制 压缩比例 与动态截取阈值.
"""
from typing import Final

# 动态截取的最大数量
RERANK_MAX_TOP_K: Final[int] = 10

# 动态截取的最小数量
RERANK_MIN_TOP_K: Final[int] = 2

# 分数断崖比例 (前 - 后) / 前
RERANK_GAP_RATIO: Final[float] = 0.2

# 分数断崖绝对值 (前 - 后)
RERANK_GAP_ABS: Final[float] = 0.2

# 重排模型上下文长度
RERANK_MAX_INPUT_TOKENS: Final[int] = 512

# token 与字符的经验比例 120 token 约等于 100 字符
RERANK_SUMMARY_CHAR_RATIO: Final[float] = 1.2

# 压缩后的最小字符数
RERANK_MIN_SUMMARY_CHARS: Final[int] = 50
