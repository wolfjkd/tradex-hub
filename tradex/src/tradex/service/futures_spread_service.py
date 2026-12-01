"""跨品种价差日 K 数据通道 + 口径纯函数（SPREAD-01/02，2026-12-01）。

SPREAD-01（数据通道层）：四品种（IF/IH/IC/IM）主连日 K 的「主源 + 双备用源」
降级取数，让后续工单能拿到可靠输入。

SPREAD-02（口径纯函数 + 落库编排）：**口径单一位置**（SPEC 硬约定——杜绝第二份
口径）：
  - `normalize_pair`：pair 按品种固定序（IF<IH<IC<IM，承 PRODUCTS 表序）归一化；
  - `synthesize_spread_bar` / `synthesize_spread_bars`：价差日 K 合成，防倒挂
    公式自便携版 `build_data.py` **逐字移植**：
      开 = A开−B开；收 = A收−B收；
      高 = max(A高−B高, 开, 收)；低 = min(A低−B低, 开, 收)；逐字段 round(…, 1)；
  - `compute_spread_stats`：统计口径（便携版同源，样本 stdev / round 1）：
      全历史 mean/std；±1σ 带；年化波动 = 价差日变动样本 stdev × √244；
      MA20/60/250 序列（窗口不足 → None 诚实缺省）；20/80 分位与当前分位；
      近 244 日滚动 mean/std 序列（SPEC 拍板①双轨之滚动轨）；
  - `sync_pair_daily`：两腿取数 → 合成 → `futures_spread_store` append-only 落库
    （键 pair+trade_date，追加前 .bak，重跑幂等）——首次建库一次性全史导入。

SPREAD-03（价差视图 + 缓存）：`spread(pair)` 读库组装 `{ok, pair, bars, stats,
markers, cached_at}` 信封，经 `utils/stale_cache` 三档 TTL 出入——**请求线程绝不
等上游**（有旧值先返旧值 + 后台单飞刷新；无旧值最多等 5s），三档 TTL（完整
60s / 残缺 15s / 空 5s）由 `ttl_policy` 表达。**新增视图同步四处**——`SUPPORTED_VIEWS`
元组、`build_view` 派发、`cache_key`、`ttl_policy`（FUTB-04 实证：漏改 ttl_policy
会落错 TTL 档）。首次请求库空时后台触发 `sync_pair_daily` 建库；已有数据则做
增量追赶（只追新交易日）。markers 已由 SPREAD-05 填充（见下节）。

SPREAD-05（统计层完整化）：统计口径长出直方图与标记——
  - `compute_histogram`：直方图动态分箱（拍板③）随 stats.hist 透出（口径
    真源单点，前端只消费不再实现第二份分箱）；
  - `detect_jump_markers`：换月跳空（拍板②，月份 3/6/9/12 且 |单日变动| ≥
    3×滚动 244 日 σ）；
  - `detect_limit_markers`：涨跌停封板（便携版逐字移植，任一腿封板 → 当日
    价差不可交易）——判定原料是**腿级 OHLC**（spread_daily 只有 a_close/
    b_close 无法回算「收盘=当日最高/最低」），故 store 新增 `spread_leg_daily`
    原料表：sync 时随价差一起落库；SPREAD-02 时代建库的库由 `build_spread`
    首次请求触发一次全史回填（进程内每组合至多一次）；
  - `build_markers`：REST markers 组装单点（跳空 + 封板，按日期升序）。

双源容灾口径（SPEC 拍板 14，降级与重试承自便携版 `update.py`）：
  主源 TdxQuant 7727（`cffex_fetchers.fetch_futures_daily_bars`）
    → 失败/空 降级新浪财经期货日 K（`futures_daily_backup.fetch_sina_futures_daily`）
    → 再失败 降级东方财富 kline（`fetch_em_futures_daily`）
    → 三源全失败 返回**明确错误对象** `{ok: False, reason}`——不抛裸异常、
      不 500（错误对象语义对齐 `chain_detail` 未知品种先例）。

分层硬约定：本模块不直接碰网络（HTTP 细节止于两个 fetcher 模块）；品种主连
代码复用 `index_futures_service.PRODUCTS` 单一真源（IFL0/IHL0/ICL0/IML0），
不另起第二份映射。依赖方向只能 `tradex → tradex-hub`，不 import `tradex_app`。
"""

from __future__ import annotations

import logging
import math
import statistics
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..data_sources import cffex_fetchers, futures_daily_backup
from ..utils import stale_cache
from . import futures_spread_store
from .index_futures_service import PRODUCTS

logger = logging.getLogger("tradex.futures_spread")

_CN_TZ = ZoneInfo("Asia/Shanghai")

# 品种单一真源沿用期指升贴水服务（id / name / 主连代码同表，不复制映射）

_DEFAULT_COUNT = 250

# 全史请求根数：7727 协议 count 走 uint16（实测 100000 报 'H' format 越界，
# 2026-12-01），取 65535 内安全值；日频股指期货全史（IF 2010 上市）约 4 千根，
# 65000 即全史语义上限。sync 的 count=0 在此译值后进取数链。
_FULL_COUNT = 65_000

_ROLLING_WINDOW = 244  # 滚动统计窗口（SPEC 拍板①：近 244 日滚动轨）

# ── SPREAD-05 阈值口径（SPEC 拍板②③，老板 2026-12-01 拍板）──────────────
_HIST_BINS = 20      # 直方图箱数：全历史 min~max 均匀 20 箱
_MIN_TICK = 0.2      # 股指期货最小变动单位（箱宽下限）
_JUMP_MONTHS = {3, 6, 9, 12}  # 换月季月份
_JUMP_K = 3.0        # 跳空阈值倍数：3 × 滚动窗口价差日变动 stdev
_JUMP_MIN_WINDOW = 30  # 滚动窗口最少样本数（不足 → 诚实不标，宁缺勿错）
_LIMIT_PCT = 0.09    # 封板涨跌幅阈值（收盘=当日最高/最低 且 ≥9% / ≤−9%）

# pair 固定序 = PRODUCTS 表序（IF<IH<IC<IM），品种单一真源的序即口径
_PAIR_ORDER = {p["id"]: i for i, p in enumerate(PRODUCTS)}


def _now() -> datetime:
    """当前中国市场时间（index_futures_service._now 同款；测试冻结在此）。"""
    return datetime.now(_CN_TZ)


def daily_bars(product_id: str, count: int = _DEFAULT_COUNT) -> dict[str, Any]:
    """单品种主连日 K（双源容灾入口）：`{ok, product, name, source, bars[]}`。

    bars 与三源同形：`[{"date": YYYYMMDD int, "open", "high", "low", "close",
    "volume"}, ...]`，升序，最多 `count` 根（备用源回全史，此处截尾）。
    未知品种是参数错误、直接返回 `{"ok": False, "reason"}`（对齐 `chain_detail`
    先例，不进任何缓存）。
    """
    prod = next((p for p in PRODUCTS if p["id"] == str(product_id).strip().upper()), None)
    if prod is None:
        return {"ok": False, "product": product_id,
                "reason": f"未知品种 {product_id}（仅 IF/IH/IC/IM）"}

    failures: list[str] = []

    try:
        bars = cffex_fetchers.fetch_futures_daily_bars(prod["fut"], count)
        if bars:
            return _ok(prod, "tq", bars)
        failures.append("tq(空)")
    except Exception as e:  # noqa: BLE001 - 主源失败属常态，降级链记因后继续
        failures.append(f"tq({e})")
        logger.warning("价差日K主源失败 %s: %s", prod["id"], e)

    for source, fetch in (
        ("sina", futures_daily_backup.fetch_sina_futures_daily),
        ("eastmoney", futures_daily_backup.fetch_em_futures_daily),
    ):
        try:
            bars = fetch(prod["id"])[-count:]
            if bars:
                return _ok(prod, source, bars)
            failures.append(f"{source}(空)")
        except Exception as e:  # noqa: BLE001 - 备用源失败记因后切下一源
            failures.append(f"{source}({e})")
            logger.warning("价差日K备用源失败 %s/%s: %s", prod["id"], source, e)

    reason = "三源均失败：" + "；".join(failures)
    logger.warning("价差日K全源失败 %s: %s", prod["id"], reason)
    return {"ok": False, "product": prod["id"], "name": prod["name"], "reason": reason}


def _ok(prod: dict[str, str], source: str, bars: list[dict]) -> dict[str, Any]:
    """成功信封（bars 升序由各 fetcher 保证；此处不做二次排序）。"""
    return {
        "ok": True,
        "product": prod["id"],
        "name": prod["name"],
        "source": source,
        "bars": bars,
    }


# ── SPREAD-02：口径纯函数（单一位置纪律，便携版逐字移植）──────────────


def normalize_pair(pair: str) -> str:
    """pair 归一化为固定序 ``<A>-<B>``（A、B ∈ IF/IH/IC/IM，A 序在前）。

    固定序承 `index_futures_service.PRODUCTS` 表序（IF<IH<IC<IM）——品种真源
    的序即 pair 的序，不另起第二份映射。非法输入（品种未知 / 格式不对 / 两腿
    相同）抛 ValueError，由调用方转错误对象（REST 层 400 先例）。
    """
    raw = str(pair).strip().upper().replace("_", "-")
    parts = [s.strip() for s in raw.split("-")]
    if len(parts) != 2 or any(p not in _PAIR_ORDER for p in parts):
        known = "<".join(_PAIR_ORDER)
        raise ValueError(f"未知组合 {pair}（格式 <A>-<B>，品种限 {known}）")
    a, b = parts
    if a == b:
        raise ValueError(f"组合两腿相同 {pair}（价差需两个不同品种）")
    if _PAIR_ORDER[a] > _PAIR_ORDER[b]:
        a, b = b, a
    return f"{a}-{b}"


def synthesize_spread_bar(a: dict, b: dict) -> dict[str, float | int]:
    """单日价差合成（防倒挂公式，便携版 ``build_data.py`` 逐字移植）。

    开 = A开−B开；收 = A收−B收；高 = max(A高−B高, 开, 收)；
    低 = min(A低−B低, 开, 收)；逐字段 round(…, 1)。附带两腿收盘
    （a_close/b_close，涨跌停封板标记的后续原料，口径同便携版 bars 尾列）。
    """
    o = round(float(a["open"]) - float(b["open"]), 1)
    c = round(float(a["close"]) - float(b["close"]), 1)
    h = max(round(float(a["high"]) - float(b["high"]), 1), o, c)
    l = min(round(float(a["low"]) - float(b["low"]), 1), o, c)
    return {
        "date": int(a["date"]),
        "open": o, "high": h, "low": l, "close": c,
        "a_close": round(float(a["close"]), 1),
        "b_close": round(float(b["close"]), 1),
    }


def synthesize_spread_bars(a_bars: list[dict], b_bars: list[dict]) -> list[dict]:
    """两腿日 K → 价差日 K 序列：只取共同交易日，输出按日期升序。

    任一腿缺某交易日即整日剔除（价差合成不允许缺腿），与便携版
    ``set(ic) & set(im)`` 口径一致。
    """
    by_date = {int(b["date"]): b for b in b_bars}
    out: list[dict] = []
    for a in sorted(a_bars, key=lambda x: int(x["date"])):
        b = by_date.get(int(a["date"]))
        if b is not None:
            out.append(synthesize_spread_bar(a, b))
    return out


def _ma_series(closes: list[float], window: int) -> list[float | None]:
    """MA 序列（与输入对齐；窗口不满 → None 诚实缺省，不伪造成 0）。"""
    out: list[float | None] = []
    for i in range(len(closes)):
        if i + 1 < window:
            out.append(None)
        else:
            out.append(round(sum(closes[i + 1 - window:i + 1]) / window, 1))
    return out


def _rolling_band_series(
    closes: list[float], window: int
) -> dict[str, list[float | None]]:
    """滚动 mean/std/±1σ 序列（首个满窗口起算，此前 None；样本 stdev）。"""
    n = len(closes)
    mean: list[float | None] = [None] * n
    std: list[float | None] = [None] * n
    upper: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    for i in range(window - 1, n):
        win = closes[i + 1 - window:i + 1]
        m = sum(win) / window
        s = statistics.stdev(win)
        mean[i] = round(m, 1)
        std[i] = round(s, 1)
        upper[i] = round(m + s, 1)
        lower[i] = round(m - s, 1)
    return {"window": int(window), "mean": mean, "std": std,
            "upper": upper, "lower": lower}


def compute_histogram(closes: list[float], bin_count: int = _HIST_BINS) -> dict[str, Any]:
    """直方图动态分箱（SPEC 拍板③）：全历史 min~max 均匀 20 箱。

    箱宽不低于品种最小变动单位（股指 0.2 点）；极差不足时按 0.2 兜底重新
    均分（箱数 = ceil(极差 / 0.2)）；水平价差（max == min）退化为单值箱。
    末箱右端闭合（max 归末箱）。样本 < 2 → 空 bins 的诚实空态。

    返回 ``{bins: [{x0, x1, count}], width, total, cur_index}``——cur_index
    为最新收盘所在箱（样本 < 2 → -1）。
    """
    n = len(closes)
    if n < 2:
        return {"bins": [], "width": 0.0, "total": n, "cur_index": -1}
    lo, hi = min(closes), max(closes)
    if hi <= lo:
        return {"bins": [{"x0": lo, "x1": lo + _MIN_TICK, "count": n}],
                "width": _MIN_TICK, "total": n, "cur_index": 0}
    width = max((hi - lo) / bin_count, _MIN_TICK)
    count = max(1, math.ceil(round((hi - lo) / width, 9)))
    bins = [{"x0": lo + i * width, "x1": lo + (i + 1) * width, "count": 0}
            for i in range(count)]
    for v in closes:
        k = min(int((v - lo) // width), count - 1)
        bins[k]["count"] += 1
    return {"bins": bins, "width": width, "total": n,
            "cur_index": min(int((closes[-1] - lo) // width), count - 1)}


def detect_jump_markers(
    bars: list[dict], rolling_window: int = _ROLLING_WINDOW
) -> list[dict[str, Any]]:
    """换月跳空标记（SPEC 拍板②）：月份 ∈ {3,6,9,12} 且 |单日价差变动| ≥ 3σ。

    σ = 该组合滚动 `rolling_window`（默认 244）日价差日变动的样本 stdev，
    窗口取**跳变日之前**的日变动（阈值事前可知，不含跳变日本身——跳变自身
    不抬高自己的门槛）。窗口样本 < `_JUMP_MIN_WINDOW`（30）或 σ = 0（无波动
    语境，0 阈值会让全员中招）→ 诚实不标。首日无前日变动，永不标。

    便携版 150 点固定阈值仅用于 IC-IM 对拍校准（拍板②后两者量级不同属预期）。
    返回 ``[{date, type: "jump", chg, threshold}, ...]``（按日期升序）。
    """
    closes = [float(b["close"]) for b in bars]
    n = len(closes)
    diffs = [round(closes[i] - closes[i - 1], 1) for i in range(1, n)]
    out: list[dict[str, Any]] = []
    window = int(rolling_window)
    for i in range(1, n):
        d = int(bars[i]["date"])
        if (d // 100) % 100 not in _JUMP_MONTHS:
            continue
        win = diffs[max(0, (i - 1) - window):i - 1]
        if len(win) < _JUMP_MIN_WINDOW:
            continue
        sd = statistics.stdev(win)
        if sd <= 0:
            continue
        chg = diffs[i - 1]
        if abs(chg) >= _JUMP_K * sd:
            out.append({"date": d, "type": "jump", "chg": chg,
                        "threshold": round(_JUMP_K * sd, 1)})
    return out


def detect_limit_markers(bars: list[dict], legs: dict[int, dict]) -> list[dict[str, Any]]:
    """涨跌停封板标记（直接移植便携版，四品种通用）。

    判定（逐腿）：收盘 = 当日最高 且 涨幅 ≥ 9% → 涨停；收盘 = 当日最低 且
    跌幅 ≤ −9% → 跌停。涨幅基线 = **前一个共同交易日**的腿收盘（便携版
    ``bars[i-1]`` 同款）。任一腿封板 → 当日价差标记「不可交易」（依据：股指
    期货涨跌停 = 昨结算 ±10%，封板价非出清价）。

    Args:
        bars: 价差日 K（只需 date/close）。
        legs: 腿级原料 ``{date: {a_high, a_low, a_close, b_high, b_low, b_close}}``。

    腿数据缺当日或缺前日 → 诚实跳过；A 涨停 + B 跌停同日的极端对撞承便携版
    up 优先。比较前逐值 round(…, 1)（与落库取整口径一致，防浮点噪声）。
    返回 ``[{date, type: "limit", side: "up"|"down", chg}, ...]``（升序）。
    """
    out: list[dict[str, Any]] = []
    for i in range(1, len(bars)):
        d, prev_d = int(bars[i]["date"]), int(bars[i - 1]["date"])
        cur, prev = legs.get(d), legs.get(prev_d)
        if not cur or not prev:
            continue
        try:
            ac = round(float(cur["a_close"]), 1)
            bc = round(float(cur["b_close"]), 1)
            pa = round(float(prev["a_close"]), 1)
            pb = round(float(prev["b_close"]), 1)
            ah = round(float(cur["a_high"]), 1)
            al = round(float(cur["a_low"]), 1)
            bh = round(float(cur["b_high"]), 1)
            bl = round(float(cur["b_low"]), 1)
        except (KeyError, TypeError, ValueError):
            continue
        if pa <= 0 or pb <= 0:
            continue
        ra, rb = ac / pa - 1, bc / pb - 1
        # ±1e-9 容差：封板价 = 昨结算 ±10% 整除场景下的浮点噪声防护
        up = ((ah == ac and ra >= _LIMIT_PCT - 1e-9)
              or (bh == bc and rb >= _LIMIT_PCT - 1e-9))
        dn = ((al == ac and ra <= -_LIMIT_PCT + 1e-9)
              or (bl == bc and rb <= -_LIMIT_PCT + 1e-9))
        if up or dn:
            chg = round(float(bars[i]["close"]) - float(bars[i - 1]["close"]), 1)
            out.append({"date": d, "type": "limit",
                        "side": "up" if up else "down", "chg": chg})
    return out


def build_markers(
    bars: list[dict], legs: dict[int, dict], rolling_window: int = _ROLLING_WINDOW
) -> list[dict[str, Any]]:
    """markers 组装单点：跳空 + 封板合并，按日期升序（REST 契约 markers 面）。"""
    return sorted(
        detect_jump_markers(bars, rolling_window) + detect_limit_markers(bars, legs),
        key=lambda m: m["date"],
    )


def compute_spread_stats(
    bars: list[dict], rolling_window: int = _ROLLING_WINDOW
) -> dict[str, Any]:
    """价差统计口径（便携版 ``build_data.py`` 统计段同源，样本 stdev / round 1）。

    - 全历史 mean / std；±1σ 带 ``band = {mean, upper, lower}``（全历史轨）；
    - 年化波动 ``vol`` = 价差日变动（round 1 后）样本 stdev × √244；
    - MA20/60/250：与 bars 对齐的**序列**（窗口不足 → None）；
    - 20/80 分位（便携版取法 ``sorted(close)[int(n×0.2)]``）与当前分位
      ``pct_now``（≤最新收盘的历史占比 %，分母含当日）；
    - ``rolling``：近 `rolling_window` 日滚动 mean/std/±1σ 序列
      （SPEC 拍板①双轨之滚动轨，便携版无此轨、无便携对照）。

    空输入 / 样本不足（std 需 ≥2、vol 需 ≥3）→ 对应值 None 的诚实空态。
    """
    closes = [float(b["close"]) for b in bars]
    n = len(closes)
    empty_rolling: dict[str, Any] = {
        "window": int(rolling_window), "mean": [], "std": [], "upper": [], "lower": [],
    }
    if n == 0:
        return {"n": 0, "start": None, "end": None, "last": None, "mean": None,
                "std": None, "band": None, "vol": None, "ma20": [], "ma60": [],
                "ma250": [], "p20": None, "p80": None, "pct_now": None,
                "hist": compute_histogram([]),
                "rolling": empty_rolling}

    diffs = [round(closes[i] - closes[i - 1], 1) for i in range(1, n)]
    mean_raw = sum(closes) / n
    std_raw = statistics.stdev(closes) if n >= 2 else None
    band = None
    if std_raw is not None:
        band = {"mean": round(mean_raw, 1), "upper": round(mean_raw + std_raw, 1),
                "lower": round(mean_raw - std_raw, 1)}
    vol = round(statistics.stdev(diffs) * math.sqrt(244), 1) if len(diffs) >= 2 else None

    return {
        "n": n,
        "start": int(bars[0]["date"]),
        "end": int(bars[-1]["date"]),
        "last": closes[-1],
        "mean": round(mean_raw, 1),
        "std": round(std_raw, 1) if std_raw is not None else None,
        "band": band,
        "vol": vol,
        "ma20": _ma_series(closes, 20),
        "ma60": _ma_series(closes, 60),
        "ma250": _ma_series(closes, 250),
        # 分位取法逐字移植便携版：sorted(close)[int(n×0.2)]
        "p20": round(sorted(closes)[int(n * 0.2)], 1),
        "p80": round(sorted(closes)[int(n * 0.8)], 1),
        "pct_now": round(
            sum(1 for x in closes if x <= closes[-1]) / n * 100, 1),
        "hist": compute_histogram(closes),
        "rolling": _rolling_band_series(closes, int(rolling_window)),
    }


# ── SPREAD-02：首次建库同步编排 ──────────────────────────────────


def _drop_unsettled_today(
    bars: list[dict], now: datetime | None = None
) -> list[dict]:
    """剔除未定稿的当日 bar（append-only 语义守卫）。

    价差落库是 append-only——盘中写入的当日 bar 只是半程快照，收盘/结算后
    还会变，而库**永不改写历史行**，一旦写入坏数据永久不可修正。故默认只
    放行「北京时间的昨天及更早」的 bar；当日 bar 需当前时间 ≥ 当日 16:00
    （收盘 15:00 + 结算数据落定缓冲）才视为定稿。
    """
    now = now or datetime.now(_CN_TZ)
    if now.hour >= 16:
        return bars
    today = int(now.strftime("%Y%m%d"))
    return [b for b in bars if int(b["date"]) < today]


def _leg_from_daily_bars(pid: str, n: int) -> tuple[list[dict], str]:
    """限根数取腿（`daily_bars` 薄封装，返回 `(bars, source)` / 失败 `([], reason)`）。"""
    r = daily_bars(pid, n)
    if not r.get("ok"):
        return [], str(r.get("reason") or "")
    return list(r.get("bars") or []), str(r.get("source") or "")


def _full_history_leg(pid: str) -> tuple[list[dict], str]:
    """全史取数：TQ 最近段 + 备源回补更早历史（返回 `(bars, source)`）。

    7727 通道单次有根数上限（实测 2026-12-01 count=65000 只回 700 根），全史
    建库不能只靠主源——TQ 成功后再用新浪/东财备源（本就回全史）回补**早于 TQ
    首日**的区段（重叠区以 TQ 为准，不混源改写）；备源失败不致命（诚实降级为
    仅 TQ 覆盖段）。备源路径本就回全史时直接返回。
    """
    r = daily_bars(pid, _FULL_COUNT)
    if not r.get("ok"):
        return [], str(r.get("reason") or "")
    bars: list[dict] = list(r.get("bars") or [])
    source = str(r.get("source") or "")
    if source != "tq" or not bars:
        return bars, source  # 备源单源即全史
    for name, fetch in (
        ("sina", futures_daily_backup.fetch_sina_futures_daily),
        ("eastmoney", futures_daily_backup.fetch_em_futures_daily),
    ):
        try:
            older = fetch(pid)
        except Exception as exc:  # noqa: BLE001 - 回补失败不致命，下一备源续
            logger.warning("全史回补失败 %s: %s", pid, exc)
            continue
        if older:
            have_min = min(int(b["date"]) for b in bars)
            back = [b for b in older if int(b["date"]) < have_min]
            if back:
                bars = sorted(back + bars, key=lambda b: int(b["date"]))
                source = f"tq+{name}"
            break
    return bars, source


def sync_pair_daily(pair: str, count: int = 0, include_today: bool = False) -> dict[str, Any]:
    """两腿取数 → 价差合成 → append-only 落库（首次建库一次性全史导入）。

    Args:
        pair: 组合（``IC-IM`` 等，内部归一化为固定序）。
        count: 每腿请求根数；默认 0 = 全史（内部译成 `_FULL_COUNT` 大数再进
        取数链——7727 上游拒绝 count<=0；落库幂等由 store 兜底，重跑零副作用）。
        include_today: 强制放行当日 bar（仅限明确知晓当日已定稿的调用方；
        默认剔除未定稿当日 bar——append-only 下写坏即永久，宁缺勿错）。

    Returns:
        成功 ``{ok, pair, added, skipped, total, source, backed_up, bak}``；
        失败 ``{ok: False, reason}``（pair 非法 / 任一腿三源全失败 / 零共同
        交易日）——不抛裸异常、不落半截数据。
    """
    try:
        norm = normalize_pair(pair)
    except ValueError as exc:
        return {"ok": False, "pair": str(pair), "reason": str(exc)}
    a_id, b_id = norm.split("-")
    n = int(count) if count and int(count) > 0 else _FULL_COUNT

    legs: dict[str, tuple[list[dict], str]] = {}
    for leg, pid in (("A", a_id), ("B", b_id)):
        bars_leg, src = (_full_history_leg(pid) if n >= _FULL_COUNT
                         else _leg_from_daily_bars(pid, n))
        if not bars_leg:
            reason = f"{leg}腿 {pid} 取数失败：{src or '无数据'}"
            return {"ok": False, "pair": norm, "reason": reason}
        legs[pid] = (bars_leg, src)

    a_bars, a_src = legs[a_id]
    b_bars, b_src = legs[b_id]
    bars = synthesize_spread_bars(a_bars, b_bars)
    if not bars:
        return {"ok": False, "pair": norm, "reason": "两腿无共同交易日，无法合成价差"}
    if not include_today:
        bars = _drop_unsettled_today(bars)
        if not bars:
            return {"ok": False, "pair": norm,
                    "reason": "仅有未定稿的当日 bar（结算前不落库，盘后重跑）"}

    source = "+".join(dict.fromkeys([a_src, b_src]))  # 两腿同源时去重
    stored = futures_spread_store.append_bars(norm, bars, source=source)
    if not stored.get("ok"):
        return {"ok": False, "pair": norm, "reason": stored.get("reason", "落库失败")}
    # 腿级 OHLC 原料同步落库（SPREAD-05 封板标记判定面；共同交易日子集，
    # INSERT OR IGNORE 幂等；失败不致命——视图层诚实降级，无腿数据只少封板标记）
    try:
        futures_spread_store.append_leg_bars(norm, a_bars, b_bars, source=source)
    except Exception as exc:  # noqa: BLE001 - 原料落库失败记因后继续
        logger.warning("腿级原料落库失败 %s: %s", norm, exc)
    logger.info("价差日K同步 %s：+%d / 跳 %d / 总 %d（源 %s）",
                norm, len(stored["added"]), stored["skipped"], stored["total"], source)
    return {
        "ok": True, "pair": norm,
        "added": stored["added"], "skipped": stored["skipped"],
        "total": stored["total"], "source": source,
        "backed_up": stored["backed_up"], "bak": stored["bak"],
    }


# ── SPREAD-03：价差视图（stale_cache 三档 TTL，index_futures_service 同款）──────

_CACHE_PREFIX = "futures_spread"

# 视图枚举唯一真源（先例：index_futures_service.SUPPORTED_VIEWS）。新增视图要
# 同步四处——本元组、`build_view` 派发、`cache_key`、`ttl_policy`（漏改
# `ttl_policy` 会让新视图落错 TTL 档，FUTB-04 实证）。
SUPPORTED_VIEWS: tuple[str, ...] = ("spread",)


def cache_key(view: str, *, pair: str) -> str:
    """缓存键单点：``futures_spread:spread:<PAIR>``。

    键**必须含 pair**（SPEC 拍板⑥）——六个组合各自独立缓存，互不串台；
    pair 以归一化后的大写固定序入键（调用方传已归一化 pair）。
    """
    if view not in SUPPORTED_VIEWS:
        raise ValueError(f"不支持的 view: {view}（当前支持 {'、'.join(SUPPORTED_VIEWS)}）")
    return f"{_CACHE_PREFIX}:{view}:{str(pair).strip().upper()}"


def ttl_policy(view: str, value: dict[str, Any]) -> tuple[bool, int]:
    """三档 TTL（index_futures_service 同款）：完整 60s / 残缺 15s / 空 5s。

    spread 视图按 bars/stats 判档：bars 空 → 5s 自愈；bars 非空但统计残缺
    （样本 <2，std None，±1σ 带画不出来）→ 15s；其余 60s。
    返回值即 `get_or_set` 的 store 回调契约 ``(是否落缓存, 有效 TTL)``。
    """
    if view not in SUPPORTED_VIEWS:
        raise ValueError(f"不支持的 view: {view}（当前支持 {'、'.join(SUPPORTED_VIEWS)}）")
    if not value.get("bars"):
        return True, stale_cache.TTL_EMPTY_SEC
    if (value.get("stats") or {}).get("std") is None:
        return True, stale_cache.TTL_PARTIAL_SEC
    return True, stale_cache.TTL_FULL_SEC


def _bar_for_board(b: dict) -> dict[str, float | int]:
    """落库行 → REST 契约 bar：只留 date/OHLC（a_close/b_close/source 是
    标记原料与溯源元数据，口径消费在 hub 侧，不出 REST 契约）。"""
    return {"date": int(b["date"]), "open": b["open"], "high": b["high"],
            "low": b["low"], "close": b["close"]}


# 腿级原料回填尝试标记（进程内一次性：SPREAD-02 时代建库的库缺腿原料，首次
# 视图请求触发一次全史同步补齐；失败不重试——避免每次 TTL 过期都打全量取数）
_LEG_BACKFILL_TRIED: set[str] = set()


def _empty_view(pair: str) -> dict[str, Any]:
    """空态骨架（stats 用 ``compute_spread_stats([])`` 的诚实空态，非伪造零值）。"""
    return {"ok": True, "pair": pair, "bars": [],
            "stats": compute_spread_stats([]), "markers": [], "cached_at": ""}


def build_spread(pair: str) -> dict[str, Any]:
    """价差视图构建（后台刷新线程执行）：读库 → 空库/欠新触发同步 → 组装信封。

    同步编排（非阻塞语义由 `stale_cache` 承担——本函数只跑在后台线程）：
    - 库空：`sync_pair_daily` 全史建库；三源全失败 → 抛 RuntimeError，由
      `stale_cache` 折成「空态 + error」短缓存（明确错误态，不静默吞成空表）；
    - 有数据但最后一日早于今天：`sync_pair_daily(count=250)` 增量追赶
      （append-only 幂等，只追新交易日；失败不致命，旧数据照常出）；
    - 数据已是当日（或今日非交易日无新行）：不取数，纯读库组装；
    - 腿级原料回填（SPREAD-05）：价差行在场但 `spread_leg_daily` 覆盖不全
      （SPREAD-02 时代建库的库）→ 全史同步一次补齐（进程内每组合至多一次）。

    markers（SPREAD-05）：`build_markers` 纯函数出跳空/封板标记集合，腿原料
    缺位处封板标记诚实缺省（跳空标记不依赖腿数据，不受影响）。
    """
    norm = normalize_pair(pair)
    bars = futures_spread_store.load_bars(norm)
    today = int(_now().strftime("%Y%m%d"))
    if not bars or int(bars[-1]["date"]) < today:
        sync = sync_pair_daily(norm, count=0 if not bars else _DEFAULT_COUNT)
        if not sync.get("ok"):
            if not bars:
                raise RuntimeError(f"价差日K建库失败：{sync.get('reason')}")
            logger.warning("价差日K增量同步失败 %s：%s", norm, sync.get("reason"))
        bars = futures_spread_store.load_bars(norm)
    if bars and norm not in _LEG_BACKFILL_TRIED:
        _LEG_BACKFILL_TRIED.add(norm)
        missing = ({int(b["date"]) for b in bars}
                   - futures_spread_store.load_leg_dates(norm))
        if missing:
            backfill = sync_pair_daily(norm, count=0)
            if not backfill.get("ok"):
                logger.warning("腿级原料回填失败 %s：%s", norm, backfill.get("reason"))
    legs = {int(r["date"]): r for r in futures_spread_store.load_leg_bars(norm)}
    slim = [_bar_for_board(b) for b in bars]
    return {
        "ok": True, "pair": norm,
        "bars": slim,
        "stats": compute_spread_stats(slim),
        "markers": build_markers(slim, legs),
        "cached_at": _now().strftime("%H:%M:%S"),
    }


def spread(pair: str) -> dict[str, Any]:
    """价差日 K + 统计（缓存语义同 `index_futures_service.snapshot`：旧值优先 /
    后台单飞 / 三档 TTL；缓存信封附 `cache_hit` / `stale` / `loading` 状态位）。

    pair 非法（品种未知 / 格式不对 / 两腿相同）是参数错误、直接返回
    `{"ok": False, "reason"}`（对齐 `chain_detail` 先例，不进缓存）。
    """
    try:
        norm = normalize_pair(pair)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    return stale_cache.get_or_refresh(
        cache_key("spread", pair=norm),
        lambda: build_spread(norm),
        _empty_view(norm),
        policy=lambda value: ttl_policy("spread", value),
    )


def clear_cache(pair: str | None = None) -> None:
    """清空价差视图缓存（测试隔离 / 手工强制刷新）。

    pair 缺省清全部 6 组合（键含 pair，逐一失效）。
    """
    if pair:
        stale_cache.invalidate(cache_key("spread", pair=normalize_pair(pair)))
        return
    ids = [p["id"] for p in PRODUCTS]
    stale_cache.invalidate(*(
        cache_key("spread", pair=f"{a}-{b}")
        for i, a in enumerate(ids) for b in ids[i + 1:]
    ))


# ── SPREAD-03：视图派发（REST 端点与后续 MCP 工具共用，D2 同源先例）──────────

def build_view(view: str = "spread", pair: str = "IC-IM") -> dict:
    """视图派发单点（先例：`index_futures_service.build_view`）。

    只做「view → 入口」的路由与参数归一，不含组装/取数/缓存逻辑。

    Raises:
        ValueError: 未知 view（调用方出口折成 400/error_response）。
    """
    view = (view or "spread").strip().lower()
    if view not in SUPPORTED_VIEWS:
        raise ValueError(f"不支持的 view: {view}（当前支持 {'、'.join(SUPPORTED_VIEWS)}）")
    if view == "spread":
        return spread(pair)
    # SUPPORTED_VIEWS 已加新视图但上面派发漏改 → 显式报错，绝不静默回落
    raise ValueError(f"view 尚未实现: {view}")
