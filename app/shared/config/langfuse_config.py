"""
Langfuse 可观测平台配置.

从 .env 读取开关 鉴权密钥 服务地址与发版版本号, 装配为全局单例 langfuse_config.
"""
from dataclasses import dataclass

from app.shared.config.common import env_bool, env_str


@dataclass
class LangfuseConfig:
    """Langfuse 可观测配置项."""

    enabled: bool      # 总开关 (需同时满足密钥与地址非空才实际生效)
    public_key: str    # Project Public Key (仅判非空, 不限制前缀格式)
    secret_key: str    # Project Secret Key
    base_url: str      # Langfuse 服务地址 (如 http://192.168.10.150:3000)
    release: str       # 当前应用发版版本号 (用于 Trace 版本对比)


langfuse_config = LangfuseConfig(
    enabled=env_bool("LANGFUSE_ENABLED", default=True),
    public_key=env_str("LANGFUSE_PUBLIC_KEY").strip(),
    secret_key=env_str("LANGFUSE_SECRET_KEY").strip(),
    base_url=(env_str("LANGFUSE_BASE_URL") or env_str("LANGFUSE_HOST")).strip().rstrip("/"),
    release=env_str("LANGFUSE_RELEASE", "v0.1.0").strip(),
)
