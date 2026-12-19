"""
.env 读取工具.

统一 load_dotenv 与类型转换, 业务侧不要直接 os.getenv.

环境变量加载优先级 (默认 DOTENV_OVERRIDE=False):
    进程显式环境变量 (命令行临时覆盖 / Docker env_file) > 项目根目录 .env > 代码默认值
若本机存在残留的系统/用户级环境变量意外覆盖了 .env, 可:
    1. 删除本机残留的同名系统/用户环境变量 (推荐); 或
    2. 临时设置 DOTENV_OVERRIDE=True 强制以 .env 为准.
"""
import os
import sys
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
_TRUE_VALUES: set[str] = {"1", "true", "yes", "on"}
_FALSE_VALUES: set[str] = {"0", "false", "no", "off"}

# 显式定位项目根目录 .env, 避免在子目录 (如 test/、eval/) 启动时找不到 .env
PROJECT_ROOT: Path = Path(__file__).resolve().parents[3]
DOTENV_PATH: Path = PROJECT_ROOT / ".env"


def _parse_bool_flag(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    return default


def _detect_overridden_keys(dotenv_path: Path) -> tuple[str, ...]:
    """检测哪些 .env 配置项当前被进程/系统环境变量覆盖且值不同."""
    if not dotenv_path.is_file():
        return ()
    file_values = dotenv_values(dotenv_path)
    overridden: list[str] = []
    for key, file_val in file_values.items():
        if not key or key == "DOTENV_OVERRIDE":
            continue
        os_val = os.getenv(key)
        if os_val is not None and os_val != (file_val or ""):
            overridden.append(key)
    return tuple(overridden)


def _detect_windows_persistent_shadowed_keys(keys: tuple[str, ...]) -> tuple[str, ...]:
    """在 Windows 上识别来自持久化用户/系统注册表环境变量的覆盖项."""
    if sys.platform != "win32" or not keys:
        return ()
    try:
        import winreg
    except ImportError:
        return ()

    registry_locations = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    )
    persisted: set[str] = set()
    for root, subkey in registry_locations:
        try:
            with winreg.OpenKey(root, subkey) as reg_key:
                for key in keys:
                    try:
                        val, _ = winreg.QueryValueEx(reg_key, key)
                    except OSError:
                        continue
                    if str(val) == os.getenv(key):
                        persisted.add(key)
        except OSError:
            continue
    return tuple(k for k in keys if k in persisted)


# 允许显式通过 DOTENV_OVERRIDE=True 让 .env 覆盖本机系统环境变量; 默认 False
_DOTENV_OVERRIDE: bool = _parse_bool_flag(os.getenv("DOTENV_OVERRIDE"), default=False)
_OVERRIDDEN_ENV_KEYS: tuple[str, ...] = (
    () if _DOTENV_OVERRIDE else _detect_overridden_keys(DOTENV_PATH)
)
_WINDOWS_PERSISTENT_SHADOWED_KEYS: tuple[str, ...] = (
    ()
    if _DOTENV_OVERRIDE
    else _detect_windows_persistent_shadowed_keys(_OVERRIDDEN_ENV_KEYS)
)

# 显式加载项目根目录 .env (默认 override=False: 进程环境变量 > .env > 代码默认值)
load_dotenv(dotenv_path=DOTENV_PATH, override=_DOTENV_OVERRIDE)

if _WINDOWS_PERSISTENT_SHADOWED_KEYS:
    print(
        "[警告] 检测到 Windows 系统/用户环境变量覆盖了项目 .env 中的配置项: "
        f"{list(_WINDOWS_PERSISTENT_SHADOWED_KEYS)}。"
        "若并非有意覆盖, 请清理本机系统环境变量或在启动前设置 DOTENV_OVERRIDE=True。",
        file=sys.stderr,
    )


def get_overridden_env_keys() -> tuple[str, ...]:
    """返回加载 .env 时被进程/系统环境变量覆盖的配置键名列表."""
    return _OVERRIDDEN_ENV_KEYS


def get_windows_persistent_shadowed_keys() -> tuple[str, ...]:
    """返回被 Windows 持久化系统/用户环境变量覆盖的配置键名列表."""
    return _WINDOWS_PERSISTENT_SHADOWED_KEYS


# ---------------------------------------------------------------------------
# 读取方法
# ---------------------------------------------------------------------------
def env_str(name: str, default: str = "") -> str:
    """
    读取字符串配置.

    Args:
        name: 环境变量名.
        default: 变量缺失时的默认值.

    Returns:
        str: 配置值.
    """
    value = os.getenv(name)
    return value if value is not None else default


def env_bool(name: str, default: bool = False) -> bool:
    """
    读取布尔配置, 兼容常见真假写法.

    变量缺失 为空 或不在白名单内时返回默认值.

    Args:
        name: 环境变量名.
        default: 无法识别时的默认值.

    Returns:
        bool: 转换后的布尔值.
    """
    value = os.getenv(name)
    if value is None or value == "":
        return default

    normalized = value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    return default


def env_float(name: str, default: float = 0.0) -> float:
    """
    读取浮点配置.

    变量缺失 为空或格式非法时返回默认值, 避免启动崩溃.

    Args:
        name: 环境变量名.
        default: 兜底值.

    Returns:
        float: 转换后的浮点值.
    """
    value = os.getenv(name)
    if value is None or value == "":
        return default

    try:
        return float(value)
    except ValueError:
        return default


def env_int(name: str, default: int = 0) -> int:
    """
    读取整数配置.

    变量缺失 为空或格式非法时返回默认值.

    Args:
        name: 环境变量名.
        default: 兜底值.

    Returns:
        int: 转换后的整数值.
    """
    value = os.getenv(name)
    if value is None or value == "":
        return default

    try:
        return int(value)
    except ValueError:
        return default
