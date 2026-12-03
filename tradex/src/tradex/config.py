"""
统一配置管理 — 支持环境变量覆盖，零配置可运行。

设计原则：
  1. 零配置可运行：所有配置有默认值，不配置 .env 也能启动
  2. 环境变量覆盖：通过 .env 文件或环境变量覆盖默认值
  3. 集中管理：所有配置项集中在此文件，便于维护和查找

网络铁律（项目级，勿违反）：
  - 数据源流量（AKShare/eltdx/腾讯/东财等 A 股数据接口）**永远直连**，import 时已清代理环境变量。
  - 代理（本机 127.0.0.1 上的 Clash）只允许用于 GitHub push/clone 等操作。
  - 本网关/服务的监听绑定与代理无关：MCP_HOST 默认 0.0.0.0（云/容器形态），
    Host 校验白名单用 MCP_ALLOWED_HOSTS 控制，禁止把代理地址当作服务网关地址。

Usage:
    from .config import config

    timeout = config.AKSHARE_TIMEOUT
    port = config.MCP_PORT
"""

from __future__ import annotations

import os
from typing import Any

try:
    from dotenv import load_dotenv
    # 顺序查找 .env：CWD → 项目根（tradex-hub/） → tradex/ 子目录
    # 兼容多种启动方式：从根启动 / cd tradex 启动 / uvicorn 直接拉起
    from pathlib import Path
    _here = Path(__file__).resolve().parent            # tradex/src/tradex/
    _candidates = [
        Path.cwd() / ".env",                            # 当前工作目录
        _here.parents[3] / ".env",                      # tradex-hub/.env
        _here.parents[2] / ".env",                      # tradex-hub/tradex/.env
    ]
    for _p in _candidates:
        if _p.is_file():
            load_dotenv(_p, override=True)
            break
    else:
        load_dotenv()  # 兜底：让 dotenv 用默认查找逻辑
except ImportError:
    # python-dotenv 未安装时忽略，直接读取环境变量
    pass


def _get_env(key: str, default: Any, cast: type = str) -> Any:
    """从环境变量读取配置值，支持类型转换。

    Args:
        key: 环境变量名
        default: 默认值
        cast: 目标类型（str/int/float/bool）

    Returns:
        转换后的配置值
    """
    value = os.getenv(key)
    if value is None:
        return default

    if cast is bool:
        return value.lower() in ("1", "true", "yes", "on")
    if cast is int:
        try:
            return int(value)
        except ValueError:
            return default
    if cast is float:
        try:
            return float(value)
        except ValueError:
            return default
    return value


class Config:
    """全局配置。

    所有配置项有默认值，可通过环境变量或 .env 文件覆盖。
    """

    # ── 数据源 ──────────────────────────────────────────────
    AKSHARE_TIMEOUT: int = _get_env("AKSHARE_TIMEOUT", 30, int)
    """AKShare 请求超时时间（秒）"""

    TENCENT_TIMEOUT: int = _get_env("TENCENT_TIMEOUT", 10, int)
    """腾讯行情接口超时时间（秒）"""

    ELTDX_SERVER: str = _get_env("ELTDX_SERVER", "auto")
    """通达信服务器地址，auto 表示自动选择最优"""

    KPL_TOKEN: str = _get_env("KPL_TOKEN", "")
    """开盘啦（KPL）竞价接口鉴权 Token。

    ⚠️ 竞价榜（MorningBiddingList）与情绪/涨停榜不同，**强制校验 Token+UserID**：
    缺失时上游仍回 errcode=0，但 info 恒为空（2026-12-03 实测）—— 静默无数据，
    极易被误判为"竞价期间没数据"。留空即视为未配置，fetch 层抛 KplBusinessError。
    取自 KPL App 登录态，会过期；过期后同样静默空，需换新值。"""

    KPL_USER_ID: str = _get_env("KPL_USER_ID", "")
    """开盘啦（KPL）账号 UserID，与 KPL_TOKEN 配对使用（竞价接口必需）"""

    KPL_PHONE: str = _get_env("KPL_PHONE", "")
    """开盘啦账号手机号（自有账号）。与 KPL_PASSWORD 同时配置时，可用
    ``scripts/kpl_login.py`` 登录换取 Token，实现凭据自动续期，不必手工抓包。"""

    KPL_PASSWORD: str = _get_env("KPL_PASSWORD", "")
    """开盘啦账号密码（明文，仅存本机 .env，已 gitignore）。登录时由 kpl_auth 做
    RSA 加密后上送，不落日志、不进仓库。"""

    KPL_BIDDING_TOKEN: str = _get_env("KPL_BIDDING_TOKEN", "")
    """竞价榜专用 Token（可选覆盖，仅作用于 kpl_bidding）。

    由来：2026-12-03 实测，自有账号在 App 内可见竞价榜，但同一接口经 HTTP
    对自有账号恒返回空（三种域名 / 五种客户端版本 / 三页分页 / 换设备全部排除，
    而社区账号恒返回全部 156 行）。在定位到真实客户端差异前，先用该项把竞价榜
    单独指向一对可用凭据，其余 KPL 接口走主账号（KPL_USER_ID/KPL_TOKEN）。"""

    KPL_BIDDING_USER_ID: str = _get_env("KPL_BIDDING_USER_ID", "")
    """竞价榜专用 UserID，与 KPL_BIDDING_TOKEN 配对；留空则不覆盖，用主账号。"""

    # ── 智能路由 ────────────────────────────────────────────
    ROUTER_HEALTH_CHECK_INTERVAL: int = _get_env("ROUTER_HEALTH_CHECK_INTERVAL", 60, int)
    """健康检查间隔（秒）"""

    ROUTER_MIN_SCORE: float = _get_env("ROUTER_MIN_SCORE", 20.0, float)
    """数据源最低健康评分，低于此值不再选中"""

    ROUTER_RECOVERY_AMOUNT: float = _get_env("ROUTER_RECOVERY_AMOUNT", 10.0, float)
    """定时恢复评分的增量"""

    # ── MCP 服务 ────────────────────────────────────────────
    MCP_TRANSPORT: str = _get_env("MCP_TRANSPORT", "stdio")
    """MCP 传输模式：stdio（本地管道）| sse（HTTP/SSE：GET /sse + POST /messages/）| http（Streamable HTTP：/mcp）。可被 CLI --http/--sse/--transport 覆盖"""

    MCP_HOST: str = _get_env("MCP_HOST", "0.0.0.0")
    """MCP HTTP 网关监听地址。默认 0.0.0.0（云/容器/远程网关形态，监听全部网卡，与代理无关）；
    仅本机调试可设 MCP_HOST=localhost。配合 MCP_ALLOWED_HOSTS 白名单使用，勿裸奔公网"""

    MCP_PORT: int = _get_env("MCP_PORT", 8000, int)
    """MCP HTTP/SSE 模式监听端口"""

    MCP_ALLOWED_HOSTS: str = _get_env("MCP_ALLOWED_HOSTS", "")
    """HTTP Host 校验白名单（逗号分隔）。默认空=仅允许本机回环访问（SDK DNS rebinding 防护开启）。
    绑 0.0.0.0 对外/跨机部署需显式设置，如 MCP_ALLOWED_HOSTS=47.102.212.49,example.com；
    * 表示关闭 DNS rebinding 防护、允许任意 Host（仅限可信内网）。可被 CLI --allowed-hosts 覆盖"""

    # ── WebSocket 推送服务 ──────────────────────────────────
    WS_SERVER_ENABLED: bool = _get_env("WS_SERVER_ENABLED", False, bool)
    """是否启用 WebSocket 实时推送服务（默认关闭）"""

    WS_PORT: int = _get_env("WS_PORT", 8765, int)
    """WebSocket 服务监听端口"""

    WS_TOKEN: str = _get_env("WS_TOKEN", "")
    """WebSocket 客户端认证 token（空字符串表示不要求认证）"""

    # ── 缓存 ────────────────────────────────────────────────
    CACHE_MAX_SIZE: int = _get_env("CACHE_MAX_SIZE", 5000, int)
    """内存缓存最大条目数，0 表示无限"""

    CACHE_FILE_DIR: str = _get_env("CACHE_FILE_DIR", ".cache")
    """文件缓存目录路径"""

    CACHE_FILE_ENABLED: bool = _get_env("CACHE_FILE_ENABLED", True, bool)
    """是否启用文件缓存（长 TTL 数据持久化）"""

    # ── 技术分析 ────────────────────────────────────────────
    INDICATOR_LOOKBACK_DAYS: int = _get_env("INDICATOR_LOOKBACK_DAYS", 400, int)
    """技术指标计算回溯天数"""

    CHIP_DISTRIBUTION_BINS: int = _get_env("CHIP_DISTRIBUTION_BINS", 50, int)
    """筹码分布直方图分箱数"""

    # ── 日志 ────────────────────────────────────────────────
    LOG_LEVEL: str = _get_env("LOG_LEVEL", "INFO")
    """日志级别：DEBUG | INFO | WARNING | ERROR"""

    LOG_DIR: str = _get_env("LOG_DIR", "logs")
    """日志文件目录"""


# 全局配置单例
config = Config()
