"""期指升贴水服务层（FUTBASIS 下沉，2026-11-30；FUTB-02 补 trend / chain、FUTB-04 补 intraday）。

口径与字段形态与 TradeX 看板 `tradex_app/modules/futures_basis.py`（下沉前唯一
实现）**逐字等价**：

- 基差 = 期货价 − 现货指数价
- 升贴水率 = 基差 ÷ 现货 × 100（%）
- 年化 = 升贴水率 ÷ 剩余自然日 × 365（交割日 = 每月第三个周五，主力连续按
  最近交割月近似）
- 颜色由前端定（升水红 / 贴水绿），后端只出数值

视图（同一工具 `get_index_futures_basis` 的 view 参数）：
- `snapshot`：四品种当前快照（FUTB-01）
- `trend`：多日日终基差率序列 + 四品种当前年化与**窗口**分位（FUTB-02）
- `chain`：单品种全挂牌合约明细 + **合约全史**分位（FUTB-02）
- `intraday`：当日分时基差率（期货 × 指数分钟线按 HHMM 对齐；FUTB-04）
  — **只做读数**：不落库、不采样（历史落库留看板，D3）

分层：本模块不直接碰网络——期货走 `cffex_fetchers`（7727 扩展协议，独立
单例），现货走 `eltdx_fetchers`（7709 标准协议，已在 SmartRouter 注册）。
依赖方向只能是 `tradex → tradex-hub`，本模块不得 import `tradex_app`。

缓存（FUTB-03，2026-11-30）：四视图全部经 `utils/stale_cache` 出入——**请求线程
绝不等上游**（有旧值先返旧值 + 后台单飞刷新；无旧值最多等 5s），三档 TTL（完整
60s / 残缺 15s / 空 5s）由 `ttl_policy` 经 `get_or_set` 的 store 回调表达，本模块
**不 import cache、不手写 get/set**（硬约定 7）。缓存键由 `cache_key` 单点生成。
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..data_sources import cffex_fetchers
from ..utils import stale_cache

logger = logging.getLogger("tradex.index_futures")

_CN_TZ = ZoneInfo("Asia/Shanghai")

# ── 常量（看板口径，随常量一起迁移）─────────────────────────────
PRODUCTS: list[dict[str, str]] = [
    {"id": "IF", "name": "沪深300", "fut": "IFL0", "idx": "sh000300"},
    {"id": "IH", "name": "上证50", "fut": "IHL0", "idx": "sh000016"},
    {"id": "IC", "name": "中证500", "fut": "ICL0", "idx": "sh000905"},
    {"id": "IM", "name": "中证1000", "fut": "IML0", "idx": "sh000852"},
]
# 中金所扩展市场号：看板自定常量（ExTdxClient 无 CFFEX_MARKET 属性）。
# 唯一真源在取数层 `cffex_fetchers`，此处按引用取用，禁止第二处硬编码
CFFEX_MARKET = cffex_fetchers.CFFEX_MARKET

_CACHE_PREFIX = "index_futures"


# ── 缓存键与三档 TTL（FUTB-03）─────────────────────────────────

def cache_key(
    view: str, *, days: int = 20, product: str | None = None, day: str | None = None
) -> str:
    """缓存键单点（每视图/参数各一键）。

    覆盖 `snapshot` / `trend:20|60` / `chain:<product>` / `intraday:<交易日>`。
    intraday 的键**必须含交易日**：跨日若复用同一键，开盘后头 60 秒会拿到
    昨日序列（看板单键 `intraday` 的已知边界，下沉时按日分键修正）。
    未传 `day` 时取当日（`YYYYMMDD`）。
    """
    if view == "snapshot":
        return f"{_CACHE_PREFIX}:snapshot"
    if view == "trend":
        return f"{_CACHE_PREFIX}:trend:{60 if days == 60 else 20}"
    if view == "intraday":
        return f"{_CACHE_PREFIX}:intraday:{day or _today().strftime('%Y%m%d')}"
    return f"{_CACHE_PREFIX}:chain:{(product or 'IC').strip().upper()}"


def ttl_policy(view: str, value: dict[str, Any]) -> tuple[bool, int]:
    """三档 TTL（看板 `_cache_ttl` 同款）：完整 60s / 残缺 15s / 空 5s。

    「残缺」只对快照成立（缺品种数已知）；trend / intraday / chain 与看板一致
    只有空/非空两档。**series 类视图（trend / intraday）读 `series`，chain 读
    `rows`**——按 `view != "trend"` 折叠会把 intraday 误判成 chain，完整分时
    也只落 5s（FUTB-04 回归锁）。今后新增**输出 series 的视图**必须并入此判定。
    返回值即 `get_or_set` 的 store 回调契约 `(是否落缓存, 有效 TTL)`。
    """
    if view == "snapshot":
        count = int(value.get("count") or 0)
        if count == 0:
            return True, stale_cache.TTL_EMPTY_SEC
        if count < len(PRODUCTS):
            return True, stale_cache.TTL_PARTIAL_SEC
        return True, stale_cache.TTL_FULL_SEC
    series_field = "series" if view in ("trend", "intraday") else "rows"
    if not value.get(series_field):
        return True, stale_cache.TTL_EMPTY_SEC
    return True, stale_cache.TTL_FULL_SEC


_EMPTY_SNAPSHOT: dict[str, Any] = {"items": [], "count": 0, "cached_at": ""}


def _empty_trend(days: int) -> dict[str, Any]:
    return {"days": days, "series": [], "products": [], "cached_at": ""}


def _empty_chain(prod: dict[str, str]) -> dict[str, Any]:
    return {
        "ok": True, "id": prod["id"], "name": prod["name"], "idx_price": None,
        "rows": [],
        "percentiles": {
            "n": 0, "p10": None, "p25": None, "p50": None, "p75": None, "p90": None,
        },
        "cached_at": "",
    }


def _empty_intraday(day: str) -> dict[str, Any]:
    """分时空态骨架（与看板 `intraday()` 的空态同形：带当日 day）。"""
    return {"day": day, "series": [], "cached_at": ""}


def _now() -> datetime:
    """当前中国市场时间（看板 `now_cn()` 的 hub 版本；测试冻结在此）。"""
    return datetime.now(_CN_TZ)


def _today() -> date:
    return _now().date()


# ── 纯函数（pytest 锚正确性；金额/比率关键代码，与看板逐字等价）─────────

def next_delivery_date(now: date | None = None) -> date:
    """股指期货交割日：每月第三个周五；当月已过 → 次月。主力连续按最近交割月近似。"""
    d = now or _today()
    for add_month in range(0, 3):
        y, m = d.year, d.month + add_month
        y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
        # 当月第三个周五
        first = date(y, m, 1)
        first_friday = first + timedelta(days=(4 - first.weekday()) % 7)
        third = first_friday + timedelta(days=14)
        if third >= d:
            return third
    return third  # pragma: no cover —— 循环 3 个月必命中


def annualize(basis_pct: float, now: date | None = None) -> float:
    """年化升贴水率（%）：贴水率 ÷ 剩余自然日 × 365。交割日当天 → 0 天，按 1 天防除零。"""
    days = max((next_delivery_date(now) - (now or _today())).days, 1)
    return basis_pct / days * 365


def basis_of(fut_price: float, idx_price: float) -> tuple[float, float]:
    """(基差, 升贴水率%)。现货非法（≤0）时返回 (0.0, 0.0)——上游坏数据不冒充口径。"""
    if not idx_price or idx_price <= 0 or not fut_price:
        return 0.0, 0.0
    basis = fut_price - idx_price
    return basis, basis / idx_price * 100


def align_pair_series(
    fut_points: list[tuple[int, float]],
    idx_points: list[tuple[int, float]],
) -> list[tuple[int, float]]:
    """按分钟/日键对齐两组 (key, price)，输出 (key, 基差率%)。

    key：分时传 HHMM int、多日传 YYYYMMDD int；取两侧交集，现货 ≤0 剔除。
    fut_points 按 key 升序假设成立（上游分钟/日K 均按时间序返回）。
    """
    idx_map = dict(idx_points)
    out: list[tuple[int, float]] = []
    for key, fut_price in fut_points:
        idx_price = idx_map.get(key)
        if idx_price is None or idx_price <= 0 or not fut_price:
            continue
        out.append((key, (fut_price - idx_price) / idx_price * 100))
    return out


def percentile_rank(series: list[float], value: float) -> float:
    """当前值在历史序列中的百分位（0-100）：≤value 的样本占比。

    序列为该合约上市以来的日终基差率；样本 <20 不足判分布 → 返回 50（中性，不冒充分位）。
    """
    n = len(series)
    if n < 20:
        return 50.0
    below = sum(1 for x in series if x <= value)
    return below / n * 100


def status_label(basis_pct: float) -> str:
    """状态标签（按升贴水率绝对水平）：≤-3 极深贴水 / ≤-1.5 深贴水 / <0 贴水 /
    <1.5 升水 / ≥1.5 极深升水。"""
    if basis_pct <= -3:
        return "极深贴水"
    if basis_pct <= -1.5:
        return "深贴水"
    if basis_pct < 0:
        return "贴水"
    if basis_pct < 1.5:
        return "升水"
    return "极深升水"


def action_label(basis_pct: float) -> str:
    """操作参考（多头替代持仓视角：深贴水买期货替代现货吃基差收敛）。策略参考非指令。"""
    if basis_pct <= -3:
        return "买入"
    if basis_pct <= -1.5:
        return "可持有"
    if basis_pct < 0:
        return "可持有"
    return "观望"


def contract_type_of(months_ahead: int, expiry: date) -> str:
    """合约类型：与当前月差 0 = 当月、1 = 次月，季月月份（3/6/9/12）标季月，其余远月。"""
    if months_ahead == 0:
        return "当月"
    if months_ahead == 1:
        return "次月"
    return "季月" if expiry.month in (3, 6, 9, 12) else "远月"


# ── 取数（期货 7727 / 现货 7709，两组互不依赖）─────────────────────

def _fut_quotes() -> dict[str, dict[str, float]]:
    """四品种主力连续实时报价。单品种失败 → 缺品种（前端显示 --）。"""
    out: dict[str, dict[str, float]] = {}
    for p in PRODUCTS:
        quote = cffex_fetchers.fetch_futures_quote(p["fut"], CFFEX_MARKET)
        if quote is not None:
            out[p["id"]] = quote
    return out


def _idx_quotes() -> dict[str, float]:
    """四现货指数实时价。返回 {id: price}。

    串行拉取（hub 7709 客户端非线程安全，并发拉 count 会掉）；与期货组在
    两个线程里并行执行。
    """
    from ..data_sources.eltdx_fetchers import fetch_realtime_quote

    out: dict[str, float] = {}
    for p in PRODUCTS:
        try:
            df = fetch_realtime_quote(p["idx"])
            if df is None or df.empty:
                continue
            price = float(df.iloc[0].get("最新价") or 0)
            if price > 0:
                out[p["id"]] = price
        except Exception as e:  # noqa: BLE001 - 单品种缺失不影响其余三品种
            logger.warning("现货指数失败 %s: %s", p["idx"], e)
    return out


# ── 快照组装 ──────────────────────────────────────────────

def build_snapshot() -> dict[str, Any]:
    """四品种总览构建：期货与现货两组并行取数，输出与看板 `items[]` 同形。"""
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="futures-snap") as pool:
        f_fut = pool.submit(_fut_quotes)
        f_idx = pool.submit(_idx_quotes)
        fut = f_fut.result()
        idx = f_idx.result()
    today = _today()
    dte = (next_delivery_date(today) - today).days
    rows: list[dict[str, Any]] = []
    for p in PRODUCTS:
        f, i = fut.get(p["id"]), idx.get(p["id"])
        if not f or not i:
            rows.append({
                "id": p["id"], "name": p["name"], "fut_code": p["fut"],
                "fut_price": None, "idx_price": None, "basis": None,
                "basis_pct": None, "annual": None, "days_to_expiry": dte,
                "oi": None,
            })
            continue
        basis, pct = basis_of(f["price"], i)
        rows.append({
            "id": p["id"], "name": p["name"], "fut_code": p["fut"],
            "fut_price": round(f["price"], 2), "idx_price": round(i, 2),
            "basis": round(basis, 2), "basis_pct": round(pct, 4),
            "annual": round(annualize(pct, today), 3),
            "days_to_expiry": dte, "oi": f["oi"],
        })
    return {
        "items": rows,
        "count": sum(1 for r in rows if r["fut_price"] is not None),
        "cached_at": _now().strftime("%H:%M:%S"),
    }


def snapshot() -> dict[str, Any]:
    """四品种升贴水快照（IF/IH/IC/IM 期货价、现货价、基差、升贴水率、年化、剩余天数）。

    缓存语义（FUTB-03）：命中即返；过期先返旧值 + 后台单飞刷新；无旧值最多等
    `FIRST_WAIT_SEC`。返回信封附 `cache_hit` / `stale` / `loading` 三个状态位，
    数据时刻见 `cached_at`。
    """
    return stale_cache.get_or_refresh(
        cache_key("snapshot"),
        build_snapshot,
        _EMPTY_SNAPSHOT,
        policy=lambda value: ttl_policy("snapshot", value),
    )


# ── 多日趋势（日 K 对齐 → 日终基差率序列）────────────────────────

def _fut_daily_points(days: int) -> dict[str, list[tuple[int, float]]]:
    """四品种期货日 K 点（7727 扩展协议，串行；单品种失败缺线）。"""
    out: dict[str, list[tuple[int, float]]] = {}
    for p in PRODUCTS:
        try:
            out[p["id"]] = cffex_fetchers.fetch_futures_daily_points(p["fut"], days + 10)
        except Exception as e:  # noqa: BLE001 - 单品种失败缺线，其余品种照常
            logger.warning("多日期货失败 %s: %s", p["id"], e)
    return out


def _idx_kline_points(count: int, symbol: str) -> list[tuple[int, float]]:
    """现货指数日 K 点（7709 标准协议）：`[(YYYYMMDD, 收盘)]`。

    中文列名解析（与看板同款）：日期取字符串前 8 位数字，收盘 ≤0 剔除。
    失败由调用方处理（`_idx_daily_points` 按单品种缺线吞掉；chain 视图让异常
    上抛由 MCP 出口报错，不静默折叠成空链）。
    """
    from ..data_sources.eltdx_fetchers import fetch_historical_kline

    idx_df = fetch_historical_kline(symbol, period="day", count=count)
    pts: list[tuple[int, float]] = []
    if idx_df is not None and hasattr(idx_df, "columns"):
        for _, row in idx_df.iterrows():
            d_raw = str(row.get("日期", row.get("date", "")))
            key = int("".join(ch for ch in d_raw if ch.isdigit())[:8] or 0)
            close = float(row.get("收盘", row.get("close", 0)) or 0)
            if key and close > 0:
                pts.append((key, close))
    return pts


def _idx_daily_points(days: int) -> dict[str, list[tuple[int, float]]]:
    """四现货指数日 K 点（7709 标准协议，串行；单品种失败缺线）。"""
    out: dict[str, list[tuple[int, float]]] = {}
    for p in PRODUCTS:
        try:
            out[p["id"]] = _idx_kline_points(days + 10, p["idx"])
        except Exception as e:  # noqa: BLE001 - 单品种失败缺线
            logger.warning("多日现货失败 %s: %s", p["idx"], e)
    return out


def build_trend(days: int) -> dict[str, Any]:
    """多日日终基差率构建：期货/现货两组并行取数 → 按日键对齐 → 取最近 days 点。

    返回 `days` / `series` / `cached_at` 与看板 `trend()` 逐字同形；
    `products[]` 为本层补充的当前值摘要（年化与当前分位只对**最新一点**成立——
    历史点年化需对应交易日的 dte，看板未定义该口径，不擅自发明）。

    `rank` 的口径是**窗口分位**（当前值在最近 days 个交易日样本中的位置），
    与 `chain_detail` 的「合约上市以来全史分位」不是同一个口径，两者不可互比；
    样本 <20 时按 `percentile_rank` 契约返回 50（中性，不冒充分位）。
    """
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="futures-trend") as pool:
        f_fut = pool.submit(_fut_daily_points, days)
        f_idx = pool.submit(_idx_daily_points, days)
        fut = f_fut.result()
        idx = f_idx.result()
    aligned: dict[str, list[tuple[int, float]]] = {}
    for p in PRODUCTS:
        aligned[p["id"]] = align_pair_series(fut.get(p["id"], []), idx.get(p["id"], []))[-days:]
    per_id = {pid: dict(points) for pid, points in aligned.items()}
    keys = sorted(set().union(*(s.keys() for s in per_id.values()))) if per_id else []
    series = [
        {"t": k, **{pid: round(per_id[pid][k], 4) for pid in per_id if k in per_id[pid]}}
        for k in keys
    ]
    today = _today()
    products: list[dict[str, Any]] = []
    for p in PRODUCTS:
        values = [v for _, v in aligned[p["id"]]]
        latest = values[-1] if values else None
        products.append({
            "id": p["id"],
            "name": p["name"],
            "basis_pct": round(latest, 4) if latest is not None else None,
            "annual": round(annualize(latest, today), 3) if latest is not None else None,
            "rank": round(percentile_rank(values, latest), 1) if latest is not None else None,
            "n": len(values),
        })
    return {
        "days": days,
        "series": series,
        "products": products,
        "cached_at": _now().strftime("%H:%M:%S"),
    }


def trend(days: int = 20) -> dict[str, Any]:
    """多日日终基差率（days ∈ {20, 60}，其余按 20——看板同款归一化）。

    缓存语义同 `snapshot`：按 days 分键（`trend:20` / `trend:60`），两档互不影响。
    """
    days = 60 if days == 60 else 20
    return stale_cache.get_or_refresh(
        cache_key("trend", days=days),
        lambda: build_trend(days),
        _empty_trend(days),
        policy=lambda value: ttl_policy("trend", value),
    )


# ── 全合约链（全挂牌合约 + 历史分位 + 状态/操作标签）───────────────

def _gen_month_codes(now: date | None = None) -> list[int]:
    """未来 13 个月份码（YYMM int）：中金所挂牌规律 = 当月/次月/季月，覆盖全部挂牌。"""
    d = now or _today()
    codes: list[int] = []
    for off in range(0, 13):
        m = d.month + off
        y = d.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        codes.append(y % 100 * 100 + m)
    return codes


def _listed_contracts(prefix: str) -> list[str]:
    """逐个报价探测挂牌合约（月份码生成 → 有价即挂牌）。

    13 次探测曾经每次调用都做一遍；FUTB-03 起整个 chain 视图按 `chain:<product>`
    落缓存（完整 60s），探测成本被视图级缓存摊平——不必再单独手写「当日缓存」
    （硬约定 7 禁手写 get/set）。
    """
    out: list[str] = []
    for code_int in _gen_month_codes():
        code = f"{prefix}{code_int:04d}"
        quote = cffex_fetchers.fetch_futures_quote(code)
        if quote is not None:
            out.append(code)
    return out


def _delivery_date_of(yymm: int) -> date:
    """合约月份（YYMM int）→ 交割日（该月第三个周五）。"""
    y, m = 2000 + yymm // 100, yymm % 100
    return next_delivery_date(date(y, m, 1))


def _history_basis_pct(fut: str, idx_points: list[tuple[int, float]]) -> tuple[list[float], int]:
    """合约上市以来日终基差率序列（合约日 K × 现货日 K 对齐）+ 序列长度。

    现货日 K 由调用方**每品种只取一次**后传入（同一指数的 260 根日 K 在缺省
    实现里会被每个合约各拉一遍，纯属同源重复）。本函数不缓存、不触网取现货。
    """
    fut_pts: list[tuple[int, float]] = cffex_fetchers.fetch_futures_daily_points(fut, 260)
    series = align_pair_series(fut_pts, idx_points)
    return [v for _, v in series], len(series)


def _pctl(values: list[float], p: float) -> float | None:
    """序列 P 分位（线性插值）；空序列 None。"""
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo_i, hi_i = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo_i] + (s[hi_i] - s[lo_i]) * (k - lo_i)


def chain_detail(product_id: str, now: date | None = None) -> dict[str, Any]:
    """单品种全挂牌合约明细（缓存入口）。

    未知品种是参数错误、不进缓存（原样返回看板 REST 契约 `{"ok": False, "reason"}`）；
    其余情况经 `stale_cache` 三段式读取，键为 `chain:<product>`。

    刷新失败且无旧值时返回**空链 + `error` 字段**（看板 `_refresh_worker` 失败分支
    同形：`{**empty, "error": str(e)[:160]}`），供 FUTB-06 的 shim 原样回传。
    """
    prod = next((p for p in PRODUCTS if p["id"] == product_id), None)
    if prod is None:
        return {"ok": False, "reason": f"未知品种 {product_id}"}
    return stale_cache.get_or_refresh(
        cache_key("chain", product=prod["id"]),
        lambda: _build_chain(prod, now),
        _empty_chain(prod),
        policy=lambda value: ttl_policy("chain", value),
    )


def _build_chain(prod: dict[str, str], now: date | None = None) -> dict[str, Any]:
    """全挂牌合约明细构建（后台刷新线程执行）。

    历史分位口径 V1 = 合约自身上市以来日终基差率分位（看板同款）；
    与 trend 视图的 `rank`（**窗口**分位）口径不同，两者不可互比。样本不足
    20 时 `percentile_rank` 返回 50（中性，看板既定语义）。
    """
    today = now or _today()

    from ..data_sources.eltdx_fetchers import fetch_realtime_quote

    codes = _listed_contracts(prod["id"])  # IFL0 → id 即前缀（IF）
    idx_price: float | None = None
    try:
        df = fetch_realtime_quote(prod["idx"])
        if df is not None and not df.empty:
            idx_price = float(df.iloc[0].get("最新价") or 0) or None
    except Exception as e:  # noqa: BLE001 - 现货失败 → 基差整列 None，行仍在
        logger.warning("现货指数失败 %s: %s", prod["idx"], e)
    # 同一指数的历史日 K 只取一次，供全部挂牌合约对齐（避免 N 次同源重复拉取）
    idx_points = _idx_kline_points(260, prod["idx"])

    rows: list[dict[str, Any]] = []
    pct_series_all: list[float] = []
    for code in codes:
        yymm = int(code[len(prod["id"]):])
        expiry = _delivery_date_of(yymm)
        dte = (expiry - today).days
        quote = cffex_fetchers.fetch_futures_quote(code)
        if quote is None:
            continue
        f_price = quote["price"]
        prev_close = quote["prev_close"]
        fut_chg_pct = ((f_price - prev_close) / prev_close * 100) if prev_close else None
        basis, pct = basis_of(f_price, idx_price or 0) if idx_price else (None, None)
        values, n_hist = _history_basis_pct(code, idx_points)
        rank = percentile_rank(values, pct) if pct is not None else None
        pct_series_all.extend(values)
        months_ahead = (expiry.year - today.year) * 12 + expiry.month - today.month
        rows.append({
            "code": code,
            "type": contract_type_of(months_ahead, expiry),
            "expiry": expiry.strftime("%m-%d"),
            "dte": dte,
            "fut_price": round(f_price, 1),
            "fut_chg_pct": round(fut_chg_pct, 3) if fut_chg_pct is not None else None,
            "basis": round(basis, 1) if basis is not None else None,
            "basis_pct": round(pct, 4) if pct is not None else None,
            "annual": round(pct / max(dte, 1) * 365, 3) if pct is not None else None,
            "hist_n": n_hist,
            "rank": round(rank, 1) if rank is not None else None,
            "status": status_label(pct) if pct is not None else None,
            "action": action_label(pct) if pct is not None else None,
        })
    rows.sort(key=lambda r: r["dte"])
    return {
        "ok": True,
        "id": prod["id"],
        "name": prod["name"],
        "idx_price": idx_price,
        "rows": rows,
        "percentiles": {
            "n": len(pct_series_all),
            "p10": _pctl(pct_series_all, 10), "p25": _pctl(pct_series_all, 25),
            "p50": _pctl(pct_series_all, 50), "p75": _pctl(pct_series_all, 75),
            "p90": _pctl(pct_series_all, 90),
        },
        "cached_at": _now().strftime("%H:%M:%S"),
    }


# ── 当日分时（期货 × 指数分钟线按 HHMM 对齐）─────────────────────

def _fut_minute_points(day: str) -> dict[str, list[tuple[int, float]]]:
    """四品种期货分钟点（7727 扩展协议，串行；单品种失败缺线）。

    取数层 `fetch_futures_minute_points` 已就位（FUTB-02 补齐），本视图是其
    第一个生产消费方。返回 `[(HHMM int, 价格)]`。
    """
    out: dict[str, list[tuple[int, float]]] = {}
    for p in PRODUCTS:
        try:
            out[p["id"]] = cffex_fetchers.fetch_futures_minute_points(p["fut"], day)
        except Exception as e:  # noqa: BLE001 - 单品种失败缺线，其余品种照常
            logger.warning("分时期货失败 %s: %s", p["id"], e)
    return out


def _idx_minute_points(day: str) -> dict[str, list[tuple[int, float]]]:
    """四现货指数分钟点（7709 标准协议，串行；单品种失败缺线）。

    中文列名解析（与看板同款）：时间取「时间」列，`replace(":","")[:4]` 转
    HHMM int（不足 4 位的坏行剔除）；价格取「价格」（缺失回退 price / close），
    ≤0 剔除。
    """
    from ..data_sources.eltdx_fetchers import fetch_minute_history

    out: dict[str, list[tuple[int, float]]] = {}
    for p in PRODUCTS:
        try:
            idx_df = fetch_minute_history(p["idx"], trading_date=day)
            pts: list[tuple[int, float]] = []
            if idx_df is not None and hasattr(idx_df, "columns"):
                for _, row in idx_df.iterrows():
                    t = str(row.get("时间", row.get("time", "")))
                    price = float(row.get("价格", row.get("price", row.get("close", 0))) or 0)
                    if len(t) >= 4 and price > 0:
                        hhmm = int(t.replace(":", "")[:4].ljust(4, "0"))
                        pts.append((hhmm, price))
            out[p["id"]] = pts
        except Exception as e:  # noqa: BLE001 - 单品种失败缺线
            logger.warning("分时现货失败 %s: %s", p["idx"], e)
    return out


def build_intraday(day: str | None = None) -> dict[str, Any]:
    """当日分时基差率构建（后台刷新线程执行；期货/现货两组并行）。

    输出 `{day, series:[{t, IF, IH, IC, IM}], cached_at}` 与看板 `_build_intraday`
    逐字同形：按 HHMM 取两侧**交集**（缺分钟不补齐、不插值），行按 t 升序，
    某品种缺该分钟 → 该行不含该品种键（看板同款：键缺失而非 null）。

    非交易时段 / 收盘后两侧分钟线可能都为空 → `series: []` + 当日 `day` 是
    **合法答案**，不是失败（不抛错、不造 error）。
    """
    day = day or _today().strftime("%Y%m%d")
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="futures-intraday") as pool:
        f_fut = pool.submit(_fut_minute_points, day)
        f_idx = pool.submit(_idx_minute_points, day)
        fut = f_fut.result()
        idx = f_idx.result()
    per_id: dict[str, dict[int, float]] = {}
    for p in PRODUCTS:
        per_id[p["id"]] = dict(align_pair_series(fut.get(p["id"], []), idx.get(p["id"], [])))
    keys = sorted(set().union(*(s.keys() for s in per_id.values()))) if per_id else []
    series = [
        {"t": k, **{pid: round(per_id[pid][k], 4) for pid in per_id if k in per_id[pid]}}
        for k in keys
    ]
    return {"day": day, "series": series, "cached_at": _now().strftime("%H:%M:%S")}


def intraday() -> dict[str, Any]:
    """当日分时基差率（缓存语义同 `snapshot`：旧值优先 / 后台单飞 / 三档 TTL）。

    键为 `intraday:<交易日>`——跨日切新键，开盘后不会读到昨日序列。
    空分时按 5s 短缓存自愈；请求线程绝不等上游。
    """
    day = _today().strftime("%Y%m%d")
    return stale_cache.get_or_refresh(
        cache_key("intraday", day=day),
        lambda: build_intraday(day),
        _empty_intraday(day),
        policy=lambda value: ttl_policy("intraday", value),
    )


# ── 缓存运维面（预热 / 强制刷新）────────────────────────────────

def warm_snapshot() -> None:
    """预热快照缓存（网关启动调用；只起后台刷新线程，立即返回）。"""
    stale_cache.warm(
        cache_key("snapshot"),
        build_snapshot,
        _EMPTY_SNAPSHOT,
        policy=lambda value: ttl_policy("snapshot", value),
    )


def clear_cache(day: str | None = None) -> None:
    """清空四视图缓存（测试隔离 / 手工强制刷新）。

    intraday 的键含交易日，无参时清当日；测试若冻结了行情时钟，传入该日
    即可精确清除对应的日键。
    """
    keys = [cache_key("snapshot")]
    keys += [cache_key("trend", days=d) for d in (20, 60)]
    keys += [cache_key("chain", product=p["id"]) for p in PRODUCTS]
    keys += [cache_key("intraday", day=day)]
    stale_cache.invalidate(*keys)


# ── 视图派发（MCP 工具与 REST 端点共用，FUTB-05 / D2）───────────────

# 视图枚举唯一真源。放在 service 而非 tools，是为了守住 routes → service 的
# 单向分层：REST 端点不得 import tools（tools 会把 mcp.server.fastmcp 拖进
# API 层）。tools/index_futures.py 以同名别名 re-export 本元组。
# 新增视图要同步四处——本元组、下方 `build_view` 派发、`cache_key`、`ttl_policy`
# （漏改 `ttl_policy` 会让新视图落错 TTL 档，FUTB-04 实证）。
SUPPORTED_VIEWS: tuple[str, ...] = ("snapshot", "trend", "chain", "intraday")


def build_view(view: str = "snapshot", days: int = 20, product: str = "IC") -> dict:
    """视图派发单点（MCP 工具与 REST 端点共用）。

    只做「view → 四个入口」的路由与幂等参数归一（view 去空格小写、product
    大写），**不含**组装、取数、缓存逻辑——那些在各 `build_*` / 入口函数里。
    两条入口因此天然同源：同一函数、同一参数、同一份返回体。

    Raises:
        ValueError: 未知 view（MCP 出口折成 error_response；REST 经
            `serve_envelope` 折成 400 + 40001）。
    """
    view = (view or "snapshot").strip().lower()
    if view not in SUPPORTED_VIEWS:
        raise ValueError(f"不支持的 view: {view}（当前支持 {'、'.join(SUPPORTED_VIEWS)}）")
    if view == "snapshot":
        return snapshot()
    if view == "trend":
        return trend(days)
    if view == "chain":
        return chain_detail((product or "IC").strip().upper())
    if view == "intraday":
        return intraday()
    # SUPPORTED_VIEWS 已加新视图但上面派发漏改 → 显式报错，绝不静默回落 snapshot
    raise ValueError(f"view 尚未实现: {view}")
