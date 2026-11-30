"""FUTBASIS · FUTB-04：intraday 视图（期指 × 指数分钟线按 HHMM 对齐）。

来源：TradeX 看板 `tradex_app/modules/futures_basis.py` 的 `_fut_minute_points` /
`_idx_minute_points` / `_build_intraday` / `intraday`（下沉前唯一实现）。
本用例是该实现的**行为等价锚**。

锁定的行为（对应工单四条验收）：
1. 时间对齐：期货 HHMM（`bar.hour*100+bar.minute`）× 指数「时间」列
   （`replace(":","")[:4]`）按交集对齐，基差率 round(4)
2. 缺分钟**不补齐**：任一侧缺该分钟 → 该分钟不进序列（看板同款取交集）
3. 非交易时段：两侧分钟线皆空 → `series: []` + 当日 `day` 是**合法答案**，
   不抛错、不标 error，并按「空 5s」短缓存自愈
4. 信封状态位与缓存键：`cache_key("intraday", day=…)` 含交易日（跨日不复用
   昨日序列）；`ttl_policy` 必须读 `series` 而非 `rows`——曾因
   `series_field = "series" if view == "trend" else "rows"` 把 intraday 误判成
   chain，导致完整数据也只落 5s。

边界（D3）：本视图**只做读数**，不落库、不采样——历史落库留看板。
真连用例打 `@pytest.mark.network`，且按「非交易时段合法空」写断言。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradex.data_sources import cffex_fetchers as cffex
from tradex.data_sources import eltdx_fetchers
from tradex.service import index_futures_service as svc
from tradex.tools import index_futures as tool_mod
from tradex.utils import stale_cache
from tradex.utils.cache import cache

CN = ZoneInfo("Asia/Shanghai")
DAY = "20261130"
FROZEN = datetime(2026, 11, 30, 15, 0, 5, tzinfo=CN)


# ════════════════════════════════════════════════════════════════
# 夹具：缓存隔离 + 离线分钟线
# ════════════════════════════════════════════════════════════════

@pytest.fixture(autouse=True)
def _clear_intraday_day_cache():
    """intraday 的键含交易日，根 conftest 的 `_clear_index_futures_cache`
    按**真实**当日清键；本文件把行情时钟冻结在 `DAY`，故按日键补清一刀。

    （按日扩展，不是手抄通用夹具：通用清理仍由根 conftest 单点负责。）
    """
    stale_cache.wait_idle(2.0)
    stale_cache.invalidate(svc.cache_key("intraday", day=DAY))
    yield
    stale_cache.wait_idle(2.0)
    stale_cache.invalidate(svc.cache_key("intraday", day=DAY))


def _patch_minutes(
    monkeypatch,
    *,
    fut: dict[str, list[tuple[int, float]]] | None = None,
    idx: dict[str, list[tuple[str, float]]] | None = None,
) -> None:
    """离线替换两路分钟线取数并冻结行情时钟（不碰网络）。

    - 期货侧：`fetch_futures_minute_points(code, day)` → 预置 `[(HHMM, price)]`
    - 指数侧：`fetch_minute_history(code, trading_date=day)` → 「时间」「价格」两列
      DataFrame（与真实 fetcher 同形）；未预置的品种抛错（缺线语义）
    """
    fut = fut or {}
    idx = idx or {}
    monkeypatch.setattr(svc, "_now", lambda: FROZEN)
    monkeypatch.setattr(
        cffex,
        "fetch_futures_minute_points",
        lambda code, day, market=svc.CFFEX_MARKET: list(fut.get(code, [])),
    )

    def _minute_history(code: str = "", symbol: str = "", trading_date: str = "", **kwargs):
        rows = idx.get(code)
        if rows is None:
            raise RuntimeError(f"no minute history for {code} on {trading_date}")
        return pd.DataFrame([{"时间": t, "价格": p} for t, p in rows])

    monkeypatch.setattr(eltdx_fetchers, "fetch_minute_history", _minute_history)


def _ttl_left(key: str) -> float:
    """条目剩余 TTL（直读内存层元数据）：三档档位本身是验收项。"""
    with cache._memory._lock:
        _value, expires_at = cache._memory._store[key]
    return expires_at - time.time()


def _seed_stale_intraday() -> dict:
    """落一条**已过期**的分时（ttl=0 立即过期）：模拟「有旧值、需后台刷新」。"""
    value = {"day": DAY, "series": [{"t": 930, "IF": -0.5}], "cached_at": "14:00:00"}
    cache.get_or_set(svc.cache_key("intraday", day=DAY), lambda: value, ttl=0)
    return value


# ════════════════════════════════════════════════════════════════
# 1. 时间对齐：HHMM 交集 + 基差率口径
# ════════════════════════════════════════════════════════════════

class TestMinuteAlignment:
    def test_aligns_on_hhmm_and_computes_basis_pct(self, monkeypatch):
        """两侧按 HHMM 对齐：基差率 = (期货 − 现货) ÷ 现货 × 100，round(4)。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4080.0), (932, 4082.0), (933, 4084.0)]},
            idx={"sh000300": [("09:31", 4100.0), ("09:32", 4102.0), ("09:33", 4104.0)]},
        )
        out = svc.build_intraday(DAY)
        assert out["day"] == DAY
        assert out["cached_at"] == "15:00:05"
        assert [r["t"] for r in out["series"]] == [931, 932, 933]
        assert out["series"][0]["IF"] == round((4080.0 - 4100.0) / 4100.0 * 100, 4)
        assert out["series"][0]["IF"] == -0.4878

    def test_index_time_column_parsed_to_hhmm(self, monkeypatch):
        """指数侧从「时间」列取 HHMM（replace(':','')[:4]）；不足 4 位的时间剔除。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0), (1005, 4010.0)]},
            idx={"sh000300": [("09:31", 4100.0), ("9:3", 4101.0), ("1005", 4102.0)]},
        )
        out = svc.build_intraday(DAY)
        assert [r["t"] for r in out["series"]] == [931, 1005]

    def test_series_sorted_by_time(self, monkeypatch):
        """期货侧乱序返回 → 输出仍按 t 升序（看板 sorted(keys) 同款）。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(933, 4084.0), (931, 4080.0), (932, 4082.0)]},
            idx={"sh000300": [("09:31", 4100.0), ("09:32", 4102.0), ("09:33", 4104.0)]},
        )
        assert [r["t"] for r in svc.build_intraday(DAY)["series"]] == [931, 932, 933]

    def test_four_products_share_the_timeline(self, monkeypatch):
        """同一 t 下四品种各一值；输出形状 {t, IF, IH, IC, IM}（看板 series[] 契约）。"""
        _patch_minutes(
            monkeypatch,
            fut={
                "IFL0": [(931, 4080.0)],
                "IHL0": [(931, 2820.0)],
                "ICL0": [(931, 6510.0)],
                "IML0": [(931, 6230.0)],
            },
            idx={
                "sh000300": [("09:31", 4100.0)],
                "sh000016": [("09:31", 2850.0)],
                "sh000905": [("09:31", 6570.0)],
                "sh000852": [("09:31", 6260.0)],
            },
        )
        row = svc.build_intraday(DAY)["series"][0]
        assert set(row) == {"t", "IF", "IH", "IC", "IM"}
        assert row["IF"] == round((4080.0 - 4100.0) / 4100.0 * 100, 4)
        assert row["IC"] == round((6510.0 - 6570.0) / 6570.0 * 100, 4)


# ════════════════════════════════════════════════════════════════
# 2. 缺分钟不补齐（只取交集）
# ════════════════════════════════════════════════════════════════

class TestIntersectionOnly:
    def test_futures_minute_without_index_is_dropped(self, monkeypatch):
        """期货有、指数缺 → 该分钟不进序列（不插值、不取前值补齐）。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0), (932, 4001.0), (933, 4002.0)]},
            idx={"sh000300": [("09:31", 4100.0), ("09:33", 4102.0)]},
        )
        out = svc.build_intraday(DAY)
        assert [r["t"] for r in out["series"]] == [931, 933]
        assert all("IF" in r for r in out["series"])

    def test_index_minute_without_futures_is_ignored(self, monkeypatch):
        """指数有、期货缺 → 同样不进序列（对齐以期货分钟为主序）。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0)]},
            idx={"sh000300": [("09:31", 4100.0), ("09:32", 4102.0)]},
        )
        assert [r["t"] for r in svc.build_intraday(DAY)["series"]] == [931]

    def test_missing_product_key_absent_not_null(self, monkeypatch):
        """某品种全天缺数 → 行里不含该键（看板同款：键缺失而非 null）。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0)]},
            idx={"sh000300": [("09:31", 4100.0)]},
        )
        row = svc.build_intraday(DAY)["series"][0]
        assert set(row) == {"t", "IF"}

    def test_nonpositive_index_price_excluded(self, monkeypatch):
        """现货价 ≤0 → align_pair_series 剔除该分钟（不冒充口径）。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0), (932, 4001.0)]},
            idx={"sh000300": [("09:31", 0.0), ("09:32", 4100.0)]},
        )
        assert [r["t"] for r in svc.build_intraday(DAY)["series"]] == [932]

    def test_one_product_failure_does_not_kill_others(self, monkeypatch):
        """单品种取数抛错 → 该品种缺线，其余品种照常（不整单失败）。"""
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0)]},
            idx={"sh000300": [("09:31", 4100.0)]},
        )
        # IH/IC/IM 两侧都未预置 → 期货侧返回空、指数侧抛错，均按缺线处理
        out = svc.build_intraday(DAY)
        assert [r["t"] for r in out["series"]] == [931]
        assert set(out["series"][0]) == {"t", "IF"}


# ════════════════════════════════════════════════════════════════
# 3. 非交易时段 / 收盘后：空 series 是合法答案
# ════════════════════════════════════════════════════════════════

class TestNonTradingSession:
    def test_both_sides_empty_is_legal_answer(self, monkeypatch):
        """两侧分钟线皆空 → series: [] + 当日 day，不抛错、不标 error。"""
        _patch_minutes(monkeypatch, fut={}, idx={})
        out = svc.build_intraday(DAY)
        assert out == {"day": DAY, "series": [], "cached_at": "15:00:05"}

    def test_empty_series_is_not_an_error_envelope(self, monkeypatch):
        """空分时不是失败：信封无 error 字段（失败才由 stale_cache 落 error）。"""
        _patch_minutes(monkeypatch, fut={}, idx={})
        out = svc.intraday()
        assert out["series"] == []
        assert out["day"] == DAY
        assert "error" not in out

    def test_empty_series_lives_5s(self, monkeypatch):
        """空分时短缓存 5s 自愈（收盘/非交易时段的合法空不锁死 60s）。"""
        _patch_minutes(monkeypatch, fut={}, idx={})
        assert svc.intraday()["series"] == []
        assert 3.0 < _ttl_left(svc.cache_key("intraday", day=DAY)) <= 5.0


# ════════════════════════════════════════════════════════════════
# 4. 缓存键 / 三档 TTL / 信封状态位
# ════════════════════════════════════════════════════════════════

class TestIntradayCache:
    def test_cache_key_contains_trading_day(self):
        """键含交易日：跨日不得复用昨日序列。"""
        assert svc.cache_key("intraday", day="20261130") == "index_futures:intraday:20261130"
        assert svc.cache_key("intraday", day="20261201") != svc.cache_key(
            "intraday", day="20261130"
        )

    def test_cache_key_defaults_to_today(self, monkeypatch):
        monkeypatch.setattr(svc, "_now", lambda: FROZEN)
        assert svc.cache_key("intraday") == "index_futures:intraday:20261130"

    def test_cache_key_four_views_distinct(self):
        keys = {
            svc.cache_key("snapshot"),
            svc.cache_key("trend", days=20),
            svc.cache_key("trend", days=60),
            svc.cache_key("chain", product="IC"),
            svc.cache_key("intraday", day=DAY),
        }
        assert len(keys) == 5
        assert svc.cache_key("intraday", day=DAY).startswith("index_futures:intraday:")

    def test_ttl_policy_reads_series_not_rows(self):
        """回归锁：intraday 曾因 `series_field = 'series' if view == 'trend' else 'rows'`
        被误判成 chain → 完整数据也只落 5s。"""
        assert svc.ttl_policy("intraday", {"day": DAY, "series": [{"t": 931}]}) == (True, 60)
        assert svc.ttl_policy("intraday", {"day": DAY, "series": []}) == (True, 5)

    def test_full_series_lives_60s(self, monkeypatch):
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0)]},
            idx={"sh000300": [("09:31", 4100.0)]},
        )
        svc.intraday()
        assert 58.0 < _ttl_left(svc.cache_key("intraday", day=DAY)) <= 60.0

    def test_first_call_miss_then_hit(self, monkeypatch):
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0)]},
            idx={"sh000300": [("09:31", 4100.0)]},
        )
        first = svc.intraday()
        assert first["cache_hit"] is False
        assert [r["t"] for r in first["series"]] == [931]

        second = svc.intraday()
        assert second["cache_hit"] is True
        assert "stale" not in second and "loading" not in second

    def test_stale_returns_old_series_and_refreshes(self, monkeypatch):
        """过期先返旧值：请求线程立返旧序列（stale=True），后台单飞刷新。"""
        _seed_stale_intraday()
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0)]},
            idx={"sh000300": [("09:31", 4100.0)]},
        )
        t0 = time.monotonic()
        out = svc.intraday()
        elapsed = time.monotonic() - t0

        assert elapsed < 0.2, f"请求线程等了 {elapsed:.3f}s（应立返旧值）"
        assert out["stale"] is True
        assert out["cache_hit"] is False
        assert out["series"] == [{"t": 930, "IF": -0.5}]

        assert stale_cache.wait_idle(5.0) is True
        refreshed = cache.get_stale(svc.cache_key("intraday", day=DAY))
        assert refreshed["series"] == [{"t": 931, "IF": round((4000.0 - 4100.0) / 4100.0 * 100, 4)}]


# ════════════════════════════════════════════════════════════════
# 5. MCP 工具：视图扩展 + 出口形态
# ════════════════════════════════════════════════════════════════

class TestToolIntraday:
    def test_supported_views_now_include_intraday(self):
        assert tool_mod.SUPPORTED_VIEWS == ("snapshot", "trend", "chain", "intraday")

    def test_intraday_dispatch_shape(self, monkeypatch):
        _patch_minutes(
            monkeypatch,
            fut={"IFL0": [(931, 4000.0)]},
            idx={"sh000300": [("09:31", 4100.0)]},
        )
        payload = json.loads(
            asyncio.run(tool_mod.get_index_futures_basis(view="intraday"))
        )
        assert payload["day"] == DAY
        assert payload["series"] == [
            {"t": 931, "IF": round((4000.0 - 4100.0) / 4100.0 * 100, 4)}
        ]
        assert payload["cache_hit"] is False

    def test_unknown_view_lists_intraday(self):
        payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis(view="bogus")))
        assert payload["error"] is True
        assert "intraday" in payload["message"]

    def test_tool_still_single_exit_shape(self):
        """出口形态不变：`return mcp_serve(...)` 直出（护栏 check_exit_shapes 认这一形态）。"""
        src = inspect.getsource(tool_mod.get_index_futures_basis)
        assert "return mcp_serve(" in src
        assert "to_thread(" not in src


# ════════════════════════════════════════════════════════════════
# 6. D3 边界：只做读数，不落库不采样
# ════════════════════════════════════════════════════════════════

def test_no_persistence_in_service_module():
    """历史落库与 60s 采样留看板（D3）：hub 服务层不得引入落库依赖。"""
    src = inspect.getsource(svc)
    for forbidden in ("sqlite3", "futures_history", "INSERT INTO"):
        assert forbidden not in src, f"服务层出现落库痕迹：{forbidden}"


# ════════════════════════════════════════════════════════════════
# 7. 真连（network 标）：非交易时段空 series 是合法答案
# ════════════════════════════════════════════════════════════════

@pytest.mark.network
def test_real_intraday_returns_legal_shape():
    """7727 + 7709 真连：返回当日分时；收盘/非交易时段 series 为空**不判失败**。"""
    out = svc.intraday()
    assert out["day"], f"缺当日 day：{out}"
    assert isinstance(out["series"], list)
    assert "error" not in out

    for row in out["series"]:
        assert isinstance(row["t"], int)
        products = set(row) - {"t"}
        assert products, "行内至少一个品种"
        assert products <= {"IF", "IH", "IC", "IM"}

    if out["series"]:
        ts = [r["t"] for r in out["series"]]
        assert ts == sorted(ts), "分时未按时间升序"
        assert all(900 <= t <= 1500 for t in ts), f"出现非交易时段键：{ts[:5]}"
