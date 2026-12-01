"""中金所股指期货扩展行情取数（7727 协议，FUTBASIS 下沉，2026-11-30）。

与 7709 标准协议客户端（`eltdx_fetchers` 的 TdxClient 单例）**完全独立**：
独立模块、独立模块级单例、独立互斥锁。两套协议帧格式不同，扩展行情为单连接
共享且**协议帧不允许交错**，因此所有调用一律串行互斥（`call`）。

四条超时约束原样承自看板 `tradex_app/modules/futures_basis.py`（2026-11-27
超时修复，下沉前唯一实现）：

- **外层选主机**：探活挑一台真正应答扩展协议的主机并缓存 5 分钟，
  `auto_failover=False` 关闭内层 16 台串行故障转移（否则一次坏连接就能
  把请求拖过 30 秒前端上限）
- **单命令硬超时**：`timeout=3s`，两次尝试最坏 6s
- **判死窗口 10s**：连续两次失败后窗口内直接快速失败，不再等上游超时
- **失败即重建**：关闭旧连接再探活，坏连接状态不被下次复用

本模块**不注册进 SmartRouter**：扩展行情是独立通道，SmartRouter 无对应
数据源类型（注册门槛见 AGENTS.md 硬约定 11）。断源语义与硬约定 5 书面豁免
（未注册进 SmartRouter 的直连 fetcher、断源返回诚实空态而非抛出）同型：
`fetch_futures_quote` 取数失败返回 `None`，由上层按「缺品种」渲染（前端显示 --），
不整单失败。此处不新增 `docs/EXEMPTIONS.md` 行——与既有豁免同一类情形，
是否单独立行待老板裁决（FUTB-01 施工收尾已上报）。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger("tradex.cffex")

# 中金所扩展市场号：看板自定常量（ExTdxClient 无 CFFEX_MARKET 属性），
# 唯一真源在此，service 层按引用取用，禁止第二处硬编码
CFFEX_MARKET = 47

# 扩展行情调用硬上限：单主机 + 关闭多主机故障转移
EX_TIMEOUT_SEC = 3.0
EX_PROBE_TIMEOUT_SEC = 1.0
EX_HOST_TTL_SEC = 300.0
EX_DEAD_SEC = 10.0
EX_MAX_ATTEMPTS = 2

# 日 K 周期码（协议值，看板原样：4 = 日线）
BAR_PERIOD_DAY = 4


class CffexUnavailable(RuntimeError):
    """扩展行情不可用（探活无主机 / 建连失败）。"""


_host = ""  # 探活选中的单台主机（主机选择备忘，非数据缓存）
_host_until = 0.0
_client: Any | None = None
_dead_until = 0.0  # 连接判死窗口（monotonic）；熔断状态，非数据缓存
# 可重入：call 持锁调用期间 _get_client / _pick_host 会再次抢锁
_lock = threading.RLock()


def _pick_host() -> str:
    """并发探活选一台真正应答扩展协议的主机（约 1 秒），结果缓存 5 分钟。"""
    global _host, _host_until
    now = time.monotonic()
    with _lock:
        if _host and now < _host_until:
            return _host
    host = ""
    try:
        from eltdx.ex import ExTdxClient

        ranked = ExTdxClient.ping_all(timeout=EX_PROBE_TIMEOUT_SEC)
        if ranked:
            host = str(ranked[0][0])
    except Exception as e:  # noqa: BLE001 - 探活失败退化为静态主机表
        logger.warning("扩展行情主机探活失败: %s", e)
    if not host:
        try:
            from eltdx.ex.hosts import load_ex_hosts

            hosts = load_ex_hosts()
            host = hosts[0] if hosts else ""
        except Exception:  # noqa: BLE001
            host = ""
    with _lock:
        _host, _host_until = host, now + EX_HOST_TTL_SEC
    return host


def _build_client() -> Any:
    """探活 + 建连（单主机、3s 硬超时、关闭内层故障转移）。测试替换点。"""
    from eltdx.ex import ExTdxClient

    host = _pick_host()
    if not host:
        raise CffexUnavailable("无可用扩展行情主机")
    client = ExTdxClient(
        host=host,
        hosts=[host],
        timeout=EX_TIMEOUT_SEC,
        auto_failover=False,
        probe_on_connect=False,
    )
    client.__enter__()
    return client


def _get_client() -> Any:
    """模块级单例（7727 连接有建立成本，与 7709 客户端互不复用）。"""
    global _client
    with _lock:
        if _client is None:
            _client = _build_client()
        return _client


def reset_client() -> None:
    """丢弃旧连接并关闭（防 socket 泄漏与坏连接复用），下次重新探活。"""
    global _client, _host, _host_until
    with _lock:
        old = _client
        _client = None
        _host, _host_until = "", 0.0
    if old is not None:
        try:
            old.close()
        except Exception as e:  # noqa: BLE001 - 关闭失败不影响重建
            logger.debug("关闭扩展行情旧连接失败: %s", e)


def call(fn: Any) -> Any | None:
    """串行互斥调用扩展行情；重试 2 次，耗尽后判死 10s 并返回 None。

    Args:
        fn: `fn(client)` 形式的调用回调

    Returns:
        上游返回值；两次尝试均失败或处于判死窗口 → `None`（缺数语义）
    """
    global _dead_until
    if time.monotonic() < _dead_until:
        logger.warning("扩展行情连接判死窗口内，快速失败")
        return None
    last_err: Exception | None = None
    for attempt in range(1, EX_MAX_ATTEMPTS + 1):
        try:
            with _lock:
                return fn(_get_client())
        except Exception as e:  # noqa: BLE001 - 单条命令失败按重试语义处理
            last_err = e
            logger.warning("扩展行情调用失败（第 %d 次）: %s", attempt, e)
            reset_client()
    _dead_until = time.monotonic() + EX_DEAD_SEC
    logger.warning("扩展行情调用重试耗尽，判死 %ss: %s", EX_DEAD_SEC, last_err)
    return None


def fetch_futures_quote(code: str, market: int = CFFEX_MARKET) -> dict[str, float] | None:
    """单合约实时报价。

    Args:
        code: 合约代码，如 `IFL0`（主力连续）/ `IF2612`（具体月份）
        market: 扩展市场号，默认 `CFFEX_MARKET`（中金所）

    Returns:
        `{"price", "prev_close", "oi"}`；无报价或取数失败 → `None`
    """
    quote = call(lambda c: c.get_instrument_quote(market, code))
    price = getattr(quote, "price", None) if quote is not None else None
    if not price:
        return None
    return {
        "price": float(price),
        "prev_close": float(getattr(quote, "pre_close", 0) or 0.0),
        "oi": float(getattr(quote, "kaicang", 0) or 0),
    }


def _as_list(result: Any) -> list:
    """扩展行情返回统一解包：部分接口回裸 list，部分回 `.data` 容器。

    看板实测（2026-11-26）：分钟线与日 K 均回裸 list；容器形态保留兼容，
    形态不合（None / 非 list 的 data）一律折叠为空列表——缺数语义。
    """
    if result is None:
        return []
    if isinstance(result, list):
        return result
    data = getattr(result, "data", None)
    return data if isinstance(data, list) else []


def fetch_futures_daily_points(code: str, count: int, market: int = CFFEX_MARKET) -> list[tuple[int, float]]:
    """单合约最近 `count` 根日 K，输出 `[(YYYYMMDD int, 收盘价)]`。

    `ExInstrumentBar` 是**平铺字段**（`year/month/day/close`，无 datetime 对象，
    实测 2026-11-26）——不得按 datetime 解码。key 缺失或收盘 ≤0 的坏 bar 剔除。

    Args:
        code: 合约代码（主力连续或具体月份）
        count: 请求根数（上游按时间序返回，升序）
        market: 扩展市场号

    Returns:
        点位列表；取数失败 → `[]`（缺数语义，不抛、不整单失败）
    """
    bars = _fetch_daily_bars_raw(code, count, market)
    points: list[tuple[int, float]] = []
    for bar in bars:
        key = _bar_date_key(bar)
        close = float(getattr(bar, "close", 0) or 0)
        if key and close > 0:
            points.append((key, close))
    return points


def _bar_date_key(bar: Any) -> int:
    """`ExInstrumentBar` 平铺日期字段 → `YYYYMMDD` int（坏值 → 0）。"""
    return (
        int(getattr(bar, "year", 0) or 0) * 10000
        + int(getattr(bar, "month", 0) or 0) * 100
        + int(getattr(bar, "day", 0) or 0)
    )


def _fetch_daily_bars_raw(code: str, count: int, market: int) -> list:
    """日 K 原始 bar 列表（7727 单次上游调用，`_as_list` 统一解包缺数语义）。"""
    return _as_list(call(lambda c: c.get_instrument_bars(BAR_PERIOD_DAY, market, code, count=count)))


def fetch_futures_daily_bars(code: str, count: int, market: int = CFFEX_MARKET) -> list[dict[str, float | int]]:
    """单合约最近 `count` 根日 K 完整 OHLC（SPREAD-01 循迹弹，2026-12-01）。

    `ExInstrumentBar` 平铺字段含 `open/high/low/close`（实测 2026-12-01，
    四品种主连 IFL0/IHL0/ICL0/IML0 逐一验证非空），成交量取 `trade`（手）。
    **注意**：`amount` 字段实测返回反规格化坏浮点（~1e-40 量级），不可用，
    本函数不出该字段。

    日期键与 `fetch_futures_daily_points` 同口径（`YYYYMMDD` int，升序）。
    OHLC 任一价 ≤0 或日期键缺失的坏 bar 整条剔除（价差合成不允许缺腿）。

    Args:
        code: 合约代码（主力连续或具体月份）
        count: 请求根数（上游按时间序返回，升序）
        market: 扩展市场号

    Returns:
        `[{"date", "open", "high", "low", "close", "volume"}, ...]`；
        取数失败 → `[]`（缺数语义，不抛、不整单失败）
    """
    bars = _fetch_daily_bars_raw(code, count, market)
    out: list[dict[str, float | int]] = []
    for bar in bars:
        key = _bar_date_key(bar)
        prices = {f: float(getattr(bar, f, 0) or 0) for f in ("open", "high", "low", "close")}
        if not key or any(v <= 0 for v in prices.values()):
            continue
        out.append({
            "date": key,
            **prices,
            "volume": float(getattr(bar, "trade", 0) or 0),
        })
    return out


def fetch_futures_minute_points(
    code: str, day: str | int, market: int = CFFEX_MARKET
) -> list[tuple[int, float]]:
    """单合约某交易日的分钟点，输出 `[(HHMM int, 价格)]`。

    协议日键为 `YYYYMMDD` int，字符串入参在此转换（调用方传 `YYYYMMDD` 字符串
    或 int 均可）。无价（0 / 缺失）的分钟剔除。

    Args:
        code: 合约代码
        day: 交易日 `YYYYMMDD`（str 或 int）
        market: 扩展市场号

    Returns:
        点位列表；取数失败 → `[]`（缺数语义）
    """
    bars = _as_list(call(lambda c: c.get_history_minute_time_data(market, code, int(day))))
    points: list[tuple[int, float]] = []
    for bar in bars:
        price = getattr(bar, "price", None)
        if not price:
            continue
        points.append((int(getattr(bar, "hour", 0) or 0) * 100 + int(getattr(bar, "minute", 0) or 0), float(price)))
    return points
