"""期指升贴水服务层（FUTBASIS 下沉，2026-11-30；本票只做快照视图）。

口径与字段形态与 TradeX 看板 `tradex_app/modules/futures_basis.py`（下沉前唯一
实现）**逐字等价**：

- 基差 = 期货价 − 现货指数价
- 升贴水率 = 基差 ÷ 现货 × 100（%）
- 年化 = 升贴水率 ÷ 剩余自然日 × 365（交割日 = 每月第三个周五，主力连续按
  最近交割月近似）
- 颜色由前端定（升水红 / 贴水绿），后端只出数值

分层：本模块不直接碰网络——期货走 `cffex_fetchers`（7727 扩展协议，独立
单例），现货走 `eltdx_fetchers`（7709 标准协议，已在 SmartRouter 注册）。
依赖方向只能是 `tradex → tradex-hub`，本模块不得 import `tradex_app`。

本票（FUTB-01）为同步取数：首次调用会等上游（快照允许）。「过期先返旧值 +
后台单飞刷新 + 三档 TTL」由 FUTB-03 落在 cache 层原语上，不在本模块手写缓存。
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..data_sources import cffex_fetchers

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

    本票（FUTB-01）同步取数；缓存与后台刷新语义由 FUTB-03 落地。
    """
    return build_snapshot()
