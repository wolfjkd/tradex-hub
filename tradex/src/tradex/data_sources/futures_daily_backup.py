"""股指期货主连日 K HTTP 备用源（SPREAD-01 循迹弹，2026-12-01）。

主源（TdxQuant 7727 扩展协议，`cffex_fetchers`）覆盖结论（2026-12-01 实测）：
  四品种主连 IFL0/IHL0/ICL0/IML0 日 K（含 OHLC）**全部可得**——此前担心的
  「IC0/IM0 是否被 TQ 通道覆盖」实测为已覆盖，主源不缺品种。本模块的价值是
  **通道故障降级**：7727 连接判死 / 通达信客户端未运行 / 上游坏数据时，
  价差链路自动落新浪（主备）→ 东财（备备），不因主源单点故障断档。

降级与重试口径**承自便携版** `F:\\IC-IM价差监控-便携版\\update.py`（逐行核实）：
  - UA + Referer 头；2 次重试、指数退避（2s / 4s）
  - 新浪 JSONP 兼容 dict 与 list 两种返回行
  - 东财 fut 行序 = 日期,开,收,高,低,量,额（收在高前，勿按指数行序解）

铁律对齐（AGENTS.md）：
  - 国内接口直连：urllib + 空代理 opener，不读 HTTP(S)_PROXY 环境变量。
  - 失败必须**抛出**（`RuntimeError`）——吞成空表 = 降级链失效（硬约定 5 同型；
    本模块与 `cffex_fetchers` 一样**不注册进 SmartRouter**，由
    `service/futures_spread_service` 显式编排降级链）。
  - service 层不直接碰网络：HTTP 细节止于本模块。

输出口径（与主源 `cffex_fetchers.fetch_futures_daily_bars` 同形，双源可互换）：
  `[{"date": YYYYMMDD int, "open", "high", "low", "close", "volume"}, ...]`
  升序；新浪/东财入参均收品种代码（`"IC"` / `"IC0"` 皆可）。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request

logger = logging.getLogger("tradex.futures_daily_backup")

# 请求头口径（便携版 update.py 原样）：UA 伪装浏览器，Referer 为上游站内页
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

_SINA_FUT_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_=/"
    "InnerFuturesNewService.getDailyKLine?symbol={sym}"
)
_SINA_REFERER = "https://finance.sina.com.cn/"

_EM_KLINE_URL = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    "?fields1=f1,f2,f3,f4,f5"
    "&fields2=f51,f52,f53,f54,f55,f56,f57"
    "&klt=101&fqt=0&beg=0&end=20500101&lmt=1000000&secid={secid}"
)
_EM_REFERER = "https://quote.eastmoney.com/"
# 中金所在东财 push2his 的市场号（便携版实测：220.ICM0 / 220.IMM0）
_EM_CFFEX_MARKET = "220"

_HTTP_TIMEOUT_SEC = 20.0
_HTTP_RETRIES = 2


def _http_text(url: str, referer: str, timeout: float = _HTTP_TIMEOUT_SEC,
               retries: int = _HTTP_RETRIES) -> str:
    """GET 文本（便携版同款：UA+Referer、重试退避、直连不读代理环境变量）。"""
    last: Exception | None = None
    headers = {**_HEADERS, "Referer": referer}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "ignore")
        except OSError as e:
            last = e
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"HTTP 取数失败（重试 {retries} 次）: {url}") from last


def _parse_jsonp(text: str) -> list:
    """从 `var _=([{...}]);` 类 JSONP 包裹中取 JSON 数组（便携版同款）。"""
    a, b = text.find("(["), text.rfind("])")
    if a >= 0 and b > a:
        return json.loads(text[a + 1:b + 1])
    a, b = text.find("("), text.rfind(")")
    if a >= 0 and b > a:
        return json.loads(text[a + 1:b])
    raise RuntimeError("JSONP 返回格式异常")


def _norm_product(symbol: str) -> str:
    """品种代码归一化：`ic` / `IC0` / `ICM0` → `IC`（仅 IF/IH/IC/IM 四品种）。"""
    raw = str(symbol or "").strip().upper()
    product = raw[:2] if raw[:2] in ("IF", "IH", "IC", "IM") else ""
    if not product:
        raise RuntimeError(f"不支持的股指期货品种: {symbol!r}（仅 IF/IH/IC/IM）")
    return product


def _date_key(day: str) -> int:
    """`2026-11-30` / `20261130` → `20261130` int（坏值 → 0，由调用方剔除）。"""
    digits = "".join(ch for ch in str(day) if ch.isdigit())[:8]
    return int(digits) if len(digits) == 8 else 0


def _bar(date_key: int, o: float, h: float, l: float, c: float, v: float) -> dict:
    return {"date": date_key, "open": o, "high": h, "low": l, "close": c, "volume": v}


def _valid(bar: dict) -> bool:
    """OHLC 任一 ≤0 或日期键坏 → 整条剔除（与主源同口径：价差合成不允许缺腿）。"""
    return bar["date"] > 0 and all(bar[f] > 0 for f in ("open", "high", "low", "close"))


def fetch_sina_futures_daily(symbol: str, **kwargs) -> list[dict]:
    """新浪财经期货日 K（主备源）：`InnerFuturesNewService.getDailyKLine`。

    返回行实测兼容两种形态（2026-12-01）：
      - dict：`{"d","o","h","l","c","v",...}`（当前主形态）
      - list：`[日期,开,高,低,收,量,持,结算]`（旧形态，按位置解）
    两种形态统一折成 `_bar` 同形输出；空数据 / 请求失败抛 `RuntimeError`
    （抛出语义，降级链据此切东财）。
    """
    product = _norm_product(symbol)
    text = _http_text(_SINA_FUT_URL.format(sym=f"{product}0"), _SINA_REFERER)
    rows = _parse_jsonp(text)
    out: list[dict] = []
    for r in rows:
        if isinstance(r, dict):
            if not all(k in r for k in ("d", "o", "h", "l", "c")):
                continue
            try:
                bar = _bar(
                    _date_key(r["d"]),
                    float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]),
                    float(r.get("v") or 0),
                )
            except (TypeError, ValueError):
                continue
        elif isinstance(r, (list, tuple)) and len(r) >= 5:
            try:
                bar = _bar(
                    _date_key(r[0]),
                    float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                    float(r[5]) if len(r) > 5 else 0.0,
                )
            except (TypeError, ValueError):
                continue
        else:
            continue
        if _valid(bar):
            out.append(bar)
    if not out:
        raise RuntimeError(f"新浪期货日 K 返回空数据: {product}0")
    out.sort(key=lambda b: b["date"])
    return out


def fetch_em_futures_daily(symbol: str, **kwargs) -> list[dict]:
    """东方财富 kline 日 K（备备源）：`push2his`，secid = `220.<品种>M0`。

    **fut 行序**（便携版逐行核实，勿按指数行序解）：`日期,开,收,高,低,量,额`
    —— 收盘在第 3 位、最高第 4 位、最低第 5 位。空数据 / 请求失败抛
    `RuntimeError`（全链失败语义由 service 层折叠为错误对象）。
    """
    product = _norm_product(symbol)
    secid = f"{_EM_CFFEX_MARKET}.{product}M0"
    text = _http_text(_EM_KLINE_URL.format(secid=secid), _EM_REFERER)
    obj = json.loads(text)
    klines = (obj.get("data") or {}).get("klines")
    if not klines:
        raise RuntimeError(f"东财 kline 返回空数据: {secid}")
    out: list[dict] = []
    for line in klines:
        p = line.split(",")  # 日期,开,收,高,低,量,额
        if len(p) < 6:
            continue
        try:
            bar = _bar(
                _date_key(p[0]),
                float(p[1]), float(p[3]), float(p[4]), float(p[2]),
                float(p[5] or 0),
            )
        except (TypeError, ValueError):
            continue
        if _valid(bar):
            out.append(bar)
    if not out:
        raise RuntimeError(f"东财 kline 解析后无有效行: {secid}")
    out.sort(key=lambda b: b["date"])
    return out
