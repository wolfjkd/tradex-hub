"""FUTBASIS · FUTB-02：trend 与 chain 视图（7727 分钟/日 K → 对齐 → 分位 → 视图组装）。

来源：TradeX 看板 `tradex_app/modules/futures_basis.py` 的 `_fut_daily_points` /
`_idx_daily_points` / `_build_trend` / `_gen_month_codes` / `_listed_contracts` /
`_delivery_date_of` / `_history_basis_pct` / `_pctl` / `chain_detail`（下沉前唯一实现）。
本用例是该实现的**行为等价锚**（趋势端点对齐 / 分位边界 / chain 多月份）。

覆盖四层：
  1. 7727 取数层新增两路（分钟线 / 日 K）：`_as_list` 解包语义、ExInstrumentBar 平铺
     字段（year/month/day/close，无 datetime 对象）、走同一独立单例与互斥锁、
     失败返回空列表（缺数语义）
  2. trend：按日键取交集、`[-days:]` 截断、round(4) 口径、当前分位
     （含样本 <20 → 50 的边界）、年化取当前点
  3. chain：月份码生成、交割日、挂牌探测、多月份行排序与字段逐字对齐、
     未知品种 `ok=False`（看板 REST 契约）
  4. MCP 工具：trend / chain 经 `SUPPORTED_VIEWS` 分派；未知 view 仍 ValueError

真连用例一律打 `@pytest.mark.network`（全量门 `-m "not network"` 跳过）。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradex.data_sources import cffex_fetchers as cffex
from tradex.data_sources import eltdx_fetchers
from tradex.service import index_futures_service as svc
from tradex.tools import index_futures as tool_mod

CN = ZoneInfo("Asia/Shanghai")
TODAY = date(2026, 11, 30)


# ════════════════════════════════════════════════════════════════
# 0. 夹具：ExTdxClient 替身与点位构造
# ════════════════════════════════════════════════════════════════

class _FakeEx:
    """最小 ExTdxClient 替身：三路调用（报价 / 日 K / 分钟）都可脚本化。"""

    def __init__(self, quotes=None, bars=None, minutes=None, fail: bool = False):
        self.quotes = quotes or {}
        self.bars = bars or {}
        self.minutes = minutes or {}
        self.fail = fail
        self.calls: list[tuple] = []
        self.closed = 0

    def get_instrument_quote(self, market: int, code: str):
        self.calls.append(("quote", market, code))
        if self.fail:
            raise RuntimeError(f"boom {code}")
        return self.quotes.get(code)

    def get_instrument_bars(self, period: int, market: int, code: str, count: int = 0):
        self.calls.append(("bars", period, market, code, count))
        if self.fail:
            raise RuntimeError(f"boom {code}")
        return self.bars.get(code)

    def get_history_minute_time_data(self, market: int, code: str, day: int):
        self.calls.append(("minute", market, code, day))
        if self.fail:
            raise RuntimeError(f"boom {code}")
        return self.minutes.get(code)

    def close(self):
        self.closed += 1


def _bar(y: int, m: int, d: int, close: float) -> SimpleNamespace:
    """ExInstrumentBar：year/month/day/close 平铺字段（无 datetime 对象，实测 2026-11-26）。"""
    return SimpleNamespace(year=y, month=m, day=d, close=close)


def _minute(hh: int, mm: int, price: float) -> SimpleNamespace:
    return SimpleNamespace(hour=hh, minute=mm, price=price)


def _keys(n: int, end: date = date(2026, 11, 28)) -> list[int]:
    """n 个连续日键（YYYYMMDD int，升序），末日为 end。"""
    return [int((end - timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)][::-1]


@pytest.fixture(autouse=True)
def _reset_ex_state():
    """每条用例前后清空模块级单例与判死窗口（状态是进程级的）。"""
    cffex.reset_client()
    cffex._dead_until = 0.0
    yield
    cffex.reset_client()
    cffex._dead_until = 0.0


# ════════════════════════════════════════════════════════════════
# 1. 7727 取数层：分钟线 / 日 K
# ════════════════════════════════════════════════════════════════

class TestAsList:
    def test_none_and_bare_list(self):
        assert cffex._as_list(None) == []
        assert cffex._as_list([1, 2]) == [1, 2]

    def test_data_container(self):
        """部分接口回 .data 容器（实测分钟/日 K 为裸 list，两种都要吃）。"""
        assert cffex._as_list(SimpleNamespace(data=[3, 4])) == [3, 4]
        assert cffex._as_list(SimpleNamespace(data=None)) == []
        assert cffex._as_list(SimpleNamespace(data="x")) == []


class TestFetchDailyPoints:
    def test_flat_fields_to_yyyymmdd(self, monkeypatch):
        """year/month/day/close 平铺 → (YYYYMMDD, close)。"""
        fake = _FakeEx(bars={"IFL0": [_bar(2026, 11, 27, 4080.0), _bar(2026, 11, 28, 4082.6)]})
        monkeypatch.setattr(cffex, "_build_client", lambda: fake)
        assert cffex.fetch_futures_daily_points("IFL0", 30) == [
            (20261127, 4080.0),
            (20261128, 4082.6),
        ]

    def test_data_container_accepted(self, monkeypatch):
        fake = _FakeEx(bars={"IFL0": SimpleNamespace(data=[_bar(2026, 11, 28, 4082.6)])})
        monkeypatch.setattr(cffex, "_build_client", lambda: fake)
        assert cffex.fetch_futures_daily_points("IFL0", 1) == [(20261128, 4082.6)]

    def test_drops_invalid_bar(self, monkeypatch):
        """key 缺失或 close ≤ 0 → 剔除（看板同款过滤）。"""
        fake = _FakeEx(
            bars={"IFL0": [_bar(0, 0, 0, 4000.0), _bar(2026, 11, 28, 0.0), _bar(2026, 11, 27, 1.0)]}
        )
        monkeypatch.setattr(cffex, "_build_client", lambda: fake)
        assert cffex.fetch_futures_daily_points("IFL0", 5) == [(20261127, 1.0)]

    def test_passes_period_and_count(self, monkeypatch):
        """日 K 周期码 4 + count 透传（看板 get_instrument_bars(4, ...) 原值）。"""
        fake = _FakeEx(bars={})
        monkeypatch.setattr(cffex, "_build_client", lambda: fake)
        cffex.fetch_futures_daily_points("IFL0", 260)
        assert fake.calls == [("bars", 4, cffex.CFFEX_MARKET, "IFL0", 260)]

    def test_failure_returns_empty(self, monkeypatch):
        """两次失败 → [] （缺数语义，不抛、不整单失败）。"""
        monkeypatch.setattr(cffex, "_build_client", lambda: _FakeEx(fail=True))
        assert cffex.fetch_futures_daily_points("IFL0", 30) == []


class TestFetchMinutePoints:
    def test_hour_minute_to_hhmm(self, monkeypatch):
        fake = _FakeEx(
            minutes={"IFL0": [_minute(9, 31, 4080.0), _minute(14, 59, 4082.6)]}
        )
        monkeypatch.setattr(cffex, "_build_client", lambda: fake)
        assert cffex.fetch_futures_minute_points("IFL0", "20261128") == [
            (931, 4080.0),
            (1459, 4082.6),
        ]

    def test_day_passed_as_int(self, monkeypatch):
        """协议要 int 日键（YYYYMMDD），字符串入参须转 int。"""
        fake = _FakeEx(minutes={})
        monkeypatch.setattr(cffex, "_build_client", lambda: fake)
        cffex.fetch_futures_minute_points("IFL0", "20261128")
        assert fake.calls[-1] == ("minute", cffex.CFFEX_MARKET, "IFL0", 20261128)

    def test_drops_zero_price(self, monkeypatch):
        fake = _FakeEx(minutes={"IFL0": [_minute(9, 30, 0.0), _minute(9, 31, 1.0)]})
        monkeypatch.setattr(cffex, "_build_client", lambda: fake)
        assert cffex.fetch_futures_minute_points("IFL0", 20261128) == [(931, 1.0)]

    def test_failure_returns_empty(self, monkeypatch):
        monkeypatch.setattr(cffex, "_build_client", lambda: _FakeEx(fail=True))
        assert cffex.fetch_futures_minute_points("IFL0", 20261128) == []

    def test_shares_single_connection_with_quote(self, monkeypatch):
        """分钟/日 K 必须复用同一个 7727 单例（不得另起连接）。"""
        fake = _FakeEx(
            quotes={"IFL0": SimpleNamespace(price=4082.6, pre_close=4058.6, kaicang=1)},
            bars={"IFL0": [_bar(2026, 11, 28, 4082.6)]},
            minutes={"IFL0": [_minute(9, 31, 4082.6)]},
        )
        built: list[_FakeEx] = []

        def _build():
            built.append(fake)
            return fake

        monkeypatch.setattr(cffex, "_build_client", _build)
        cffex.fetch_futures_quote("IFL0")
        cffex.fetch_futures_daily_points("IFL0", 10)
        cffex.fetch_futures_minute_points("IFL0", 20261128)
        assert len(built) == 1


# ════════════════════════════════════════════════════════════════
# 2. trend 视图：日键对齐 / 截断 / 分位 / 年化
# ════════════════════════════════════════════════════════════════

def _patch_daily_sources(
    monkeypatch,
    *,
    fut: dict[str, list[tuple[int, float]]],
    idx: dict[str, list[tuple[int, float]]],
) -> None:
    """替换两路日 K 取数（离线 fixture，不碰网络），并冻结当日。"""
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 11, 30, 15, 0, 5, tzinfo=CN))
    monkeypatch.setattr(
        cffex, "fetch_futures_daily_points", lambda code, count: list(fut.get(code, []))
    )

    def _kline(code: str, period: str = "day", count: int = 100, **kwargs):
        points = idx.get(code, [])
        if not points:
            raise RuntimeError(f"no kline bars for period={period}")
        return pd.DataFrame(
            [{"日期": str(k), "收盘": v} for k, v in points]
        )

    monkeypatch.setattr(eltdx_fetchers, "fetch_historical_kline", _kline)


def _flat_series(keys: list[int], base: float, step: float = 0.01) -> list[tuple[int, float]]:
    return [(k, base + i * step) for i, k in enumerate(keys)]


class TestTrendAlignment:
    def test_truncates_to_last_days(self, monkeypatch):
        """80 根日 K + days=60 → 只保留最近 60 个对齐点。"""
        keys = _keys(80)
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": _flat_series(keys, 4082.0), "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys], "sh000016": [], "sh000905": [], "sh000852": []},
        )
        out = svc.trend(60)
        assert out["days"] == 60
        assert len(out["series"]) == 60
        assert out["series"][0]["t"] == keys[20]
        assert out["series"][-1]["t"] == keys[-1]

    def test_days_other_than_60_falls_back_to_20(self, monkeypatch):
        """days ∈ {20,60}；其余按 20（看板同款归一化）。"""
        keys = _keys(40)
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": _flat_series(keys, 4082.0), "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys], "sh000016": [], "sh000905": [], "sh000852": []},
        )
        assert svc.trend(7)["days"] == 20
        assert len(svc.trend(7)["series"]) == 20

    def test_intersection_only(self, monkeypatch):
        """现货缺该日 → 该键不出现在序列（取交集，不补齐）。

        用 build_trend(25) 绕开 `[-days:]` 截断：截断按**对齐后的点数**取，
        被剔掉的键只会改变覆盖的日历跨度，不改变点数（看板同款语义）。
        """
        keys = _keys(25)
        idx_points = [(k, 4114.32) for k in keys if k != keys[-3]]
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": _flat_series(keys, 4082.0), "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": idx_points, "sh000016": [], "sh000905": [], "sh000852": []},
        )
        got = [r["t"] for r in svc.build_trend(25)["series"]]
        assert keys[-3] not in got
        assert len(got) == 24

    def test_basis_pct_rounded_to_4(self, monkeypatch):
        keys = _keys(20)
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": [(k, 4082.6) for k in keys], "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys], "sh000016": [], "sh000905": [], "sh000852": []},
        )
        row = svc.trend(20)["series"][-1]
        assert row["IF"] == round((4082.6 - 4114.32) / 4114.32 * 100, 4)

    def test_missing_product_key_absent_in_rows(self, monkeypatch):
        """某品种缺某日 → 该行不含该品种键（看板同款：键缺失而非 null）。"""
        keys = _keys(20)
        ih_keys = keys[:-1]
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": _flat_series(keys, 4082.0), "IHL0": _flat_series(ih_keys, 2825.0),
                 "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys],
                 "sh000016": [(k, 2850.91) for k in ih_keys],
                 "sh000905": [], "sh000852": []},
        )
        out = svc.trend(20)
        assert out["series"][-1]["t"] == keys[-1]
        assert "IH" not in out["series"][-1]
        assert "IF" in out["series"][-1]

    def test_empty_series_is_honest(self, monkeypatch):
        """两路全缺 → series 空、products 数值 None（不抛）。"""
        _patch_daily_sources(monkeypatch, fut={}, idx={})
        out = svc.trend(20)
        assert out["series"] == []
        assert [p["basis_pct"] for p in out["products"]] == [None] * 4
        assert out["cached_at"] == "15:00:05"


class TestTrendPercentile:
    def test_current_point_rank(self, monkeypatch):
        """当前分位 = 序列中 ≤ 当前值的样本占比 ×100（0-100）。"""
        keys = _keys(25)
        # 24 根固定 4082.0 + 末根 4082.6（当前值最大 → 分位 100）
        fut = [(k, 4082.0) for k in keys[:-1]] + [(keys[-1], 4082.6)]
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": fut, "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys], "sh000016": [], "sh000905": [], "sh000852": []},
        )
        if_row = next(p for p in svc.trend(20)["products"] if p["id"] == "IF")
        assert if_row["rank"] == 100.0
        assert if_row["n"] == 20

    def test_sample_below_20_returns_neutral(self, monkeypatch):
        """样本 <20 不足判分布 → 50（边界）。"""
        keys = _keys(10)
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": _flat_series(keys, 4082.0), "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys], "sh000016": [], "sh000905": [], "sh000852": []},
        )
        out = svc.build_trend(10)
        if_row = next(p for p in out["products"] if p["id"] == "IF")
        assert if_row["rank"] == 50.0

    def test_annual_from_latest_point(self, monkeypatch):
        """年化取当前点：升贴水率 ÷ 剩余自然日 × 365（dte=18）。

        年化必须由**未取整**的升贴水率算出（与看板 snapshot / chain 同口径），
        先 round 再年化会在第 3 位小数上漂移。
        """
        keys = _keys(20)
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": [(k, 4082.6) for k in keys], "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys], "sh000016": [], "sh000905": [], "sh000852": []},
        )
        if_row = next(p for p in svc.trend(20)["products"] if p["id"] == "IF")
        raw_pct = (4082.6 - 4114.32) / 4114.32 * 100
        assert if_row["basis_pct"] == round(raw_pct, 4)
        assert if_row["annual"] == round(svc.annualize(raw_pct, TODAY), 3)
        assert if_row["name"] == "沪深300"


# ════════════════════════════════════════════════════════════════
# 3. chain 视图：月份码 / 交割日 / 多月份明细
# ════════════════════════════════════════════════════════════════

class TestContractCalendar:
    def test_month_codes_cover_13_months(self):
        """未来 13 个月份码（YYMM）：覆盖中金所全部挂牌月份。"""
        assert svc._gen_month_codes(TODAY) == [
            2611, 2612, 2701, 2702, 2703, 2704, 2705, 2706, 2707, 2708, 2709, 2710, 2711,
        ]

    def test_delivery_date_of_month_code(self):
        """月份码 → 该月第三个周五。"""
        assert svc._delivery_date_of(2612) == date(2026, 12, 18)
        assert svc._delivery_date_of(2703) == date(2027, 3, 19)

    def test_pctl_linear_interpolation(self):
        """P 分位线性插值；空序列 None。"""
        assert svc._pctl([], 50) is None
        assert svc._pctl([1.0, 2.0, 3.0, 4.0], 50) == pytest.approx(2.5)
        assert svc._pctl([float(i) for i in range(11)], 10) == pytest.approx(1.0)
        assert svc._pctl([5.0], 90) == pytest.approx(5.0)


CHAIN_QUOTES = {
    # 代码: 期货价（现货恒 4000 → 基差率 = (price-4000)/4000×100）
    "IC2612": 4005.0,
    "IC2701": 4002.5,
    "IC2703": 4000.0,
    "IC2706": 4010.0,
}


def _patch_chain_sources(monkeypatch, *, idx_quote: float | None = 4000.0) -> None:
    """IC 四个月份（2612/2701/2703/2706）夹具：期货日 K 收盘 4000..4029，现货恒 4000。

    未挂牌月份（2611 等）无报价 → 探测阶段剔除（`_listed_contracts` 语义）。
    """
    keys = _keys(30)
    bars = {
        code: [_bar(2026, 11, 28, 4000.0 + k) for k in range(30)] for code in CHAIN_QUOTES
    }
    idx_hist = {"sh000905": [(k, 4000.0) for k in keys]}
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 11, 30, 15, 0, 5, tzinfo=CN))
    monkeypatch.setattr(
        cffex,
        "fetch_futures_quote",
        lambda code, market=svc.CFFEX_MARKET: (
            {"price": CHAIN_QUOTES[code], "prev_close": CHAIN_QUOTES[code] - 10.0, "oi": 1000}
            if code in CHAIN_QUOTES
            else None
        ),
    )
    monkeypatch.setattr(
        cffex,
        "fetch_futures_daily_points",
        lambda code, count: [
            (b.year * 10000 + b.month * 100 + b.day, b.close) for b in bars.get(code, [])
        ],
    )

    def _kline(code: str, period: str = "day", count: int = 100, **kwargs):
        points = idx_hist.get(code, [])
        if not points:
            raise RuntimeError("no kline")
        return pd.DataFrame([{"日期": str(k), "收盘": v} for k, v in points])

    def _quote(code: str, **kwargs):
        if idx_quote is None:
            raise RuntimeError("7709 down")
        return pd.DataFrame([{"最新价": idx_quote}])

    monkeypatch.setattr(eltdx_fetchers, "fetch_historical_kline", _kline)
    monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote", _quote)


class TestChainView:
    def test_multi_month_rows_sorted_by_dte(self, monkeypatch):
        """四个月份按剩余天数升序，类型/到期/剩余逐字对齐。"""
        _patch_chain_sources(monkeypatch)
        out = svc.chain_detail("IC")
        assert out["ok"] is True
        assert out["id"] == "IC" and out["name"] == "中证500"
        assert out["idx_price"] == 4000.0
        assert [r["code"] for r in out["rows"]] == ["IC2612", "IC2701", "IC2703", "IC2706"]
        assert [r["dte"] for r in out["rows"]] == [18, 46, 109, 200]
        assert [r["expiry"] for r in out["rows"]] == ["12-18", "01-15", "03-19", "06-18"]
        assert [r["type"] for r in out["rows"]] == ["次月", "远月", "季月", "季月"]

    def test_row_fields_match_dashboard(self, monkeypatch):
        """rows[] 字段与看板 chain_detail 同形（前端 TS 类型即契约）。"""
        _patch_chain_sources(monkeypatch)
        row = svc.chain_detail("IC")["rows"][0]
        assert set(row) == {
            "code", "type", "expiry", "dte", "fut_price", "fut_chg_pct",
            "basis", "basis_pct", "annual", "hist_n", "rank", "status", "action",
        }
        assert row["fut_price"] == 4005.0
        assert row["fut_chg_pct"] == pytest.approx(round(10.0 / 3995.0 * 100, 3))
        assert row["basis"] == 5.0
        assert row["basis_pct"] == pytest.approx(round(0.125, 4))
        assert row["annual"] == pytest.approx(round(0.125 / 18 * 365, 3))
        assert row["hist_n"] == 30
        assert row["rank"] == 20.0

    def test_status_and_action_labels(self, monkeypatch):
        _patch_chain_sources(monkeypatch)
        rows = {r["code"]: r for r in svc.chain_detail("IC")["rows"]}
        assert rows["IC2612"]["status"] == "升水"
        assert rows["IC2612"]["action"] == "观望"

    def test_percentile_summary_pooled(self, monkeypatch):
        """分位汇总 = 各合约历史序列合并池（n = 4 × 30）。"""
        _patch_chain_sources(monkeypatch)
        p = svc.chain_detail("IC")["percentiles"]
        assert p["n"] == 120
        assert p["p10"] == pytest.approx(0.0725)
        assert p["p50"] == pytest.approx(0.3625)
        assert p["p90"] == pytest.approx(0.6525)

    def test_unknown_product_keeps_dashboard_contract(self, monkeypatch):
        """未知品种返回 ok=False + reason（看板 REST 原样返回，不改 500）。"""
        _patch_chain_sources(monkeypatch)
        assert svc.chain_detail("XX") == {"ok": False, "reason": "未知品种 XX"}

    def test_index_down_degrades_to_none(self, monkeypatch):
        """现货取数失败 → basis/basis_pct/annual/rank/status/action 全 None，行仍在。"""
        _patch_chain_sources(monkeypatch, idx_quote=None)
        out = svc.chain_detail("IC")
        assert out["ok"] is True and out["idx_price"] is None
        row = out["rows"][0]
        assert row["fut_price"] == 4005.0
        assert row["basis"] is None and row["basis_pct"] is None
        assert row["rank"] is None and row["status"] is None and row["action"] is None

    def test_unlisted_codes_skipped(self, monkeypatch):
        """月份码探测：无报价的月份不进 rows（挂牌探测语义）。"""
        _patch_chain_sources(monkeypatch)
        rows = svc.chain_detail("IC")["rows"]
        assert "IC2611" not in [r["code"] for r in rows]

    def test_index_daily_fetched_once_per_call(self, monkeypatch):
        """同一指数的 260 根日 K 每次调用只取一次（旧实现每个合约各拉一遍）。"""
        _patch_chain_sources(monkeypatch)
        inner = eltdx_fetchers.fetch_historical_kline
        calls: list[str] = []

        def _counting(code: str, period: str = "day", count: int = 100, **kwargs):
            calls.append(code)
            return inner(code, period=period, count=count, **kwargs)

        monkeypatch.setattr(eltdx_fetchers, "fetch_historical_kline", _counting)
        svc.chain_detail("IC")
        assert calls == ["sh000905"]

    def test_contract_without_history_keeps_row(self, monkeypatch):
        """新挂牌合约无日 K → 行仍在，hist_n=0 且分位落 50（样本 <20 中性）。"""
        _patch_chain_sources(monkeypatch)
        inner = cffex.fetch_futures_daily_points
        monkeypatch.setattr(
            cffex,
            "fetch_futures_daily_points",
            lambda code, count: [] if code == "IC2701" else inner(code, count),
        )
        row = next(r for r in svc.chain_detail("IC")["rows"] if r["code"] == "IC2701")
        assert row["fut_price"] == 4002.5
        assert row["hist_n"] == 0
        assert row["rank"] == 50.0


# ════════════════════════════════════════════════════════════════
# 4. MCP 工具：视图分派
# ════════════════════════════════════════════════════════════════

class TestMcpToolViews:
    def test_supported_views_tuple(self):
        assert tool_mod.SUPPORTED_VIEWS == ("snapshot", "trend", "chain", "intraday")

    def test_trend_view_dispatch(self, monkeypatch):
        keys = _keys(20)
        _patch_daily_sources(
            monkeypatch,
            fut={"IFL0": _flat_series(keys, 4082.0), "IHL0": [], "ICL0": [], "IML0": []},
            idx={"sh000300": [(k, 4114.32) for k in keys], "sh000016": [], "sh000905": [], "sh000852": []},
        )
        payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis(view="trend", days=20)))
        assert payload["days"] == 20
        assert len(payload["series"]) == 20
        assert [p["id"] for p in payload["products"]] == ["IF", "IH", "IC", "IM"]

    def test_chain_view_dispatch_normalizes_product(self, monkeypatch):
        _patch_chain_sources(monkeypatch)
        payload = json.loads(
            asyncio.run(tool_mod.get_index_futures_basis(view="chain", product="ic"))
        )
        assert payload["ok"] is True
        assert [r["code"] for r in payload["rows"]][0] == "IC2612"

    def test_chain_default_product_is_ic(self, monkeypatch):
        _patch_chain_sources(monkeypatch)
        payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis(view="chain")))
        assert payload["id"] == "IC"

    def test_unknown_view_still_value_error(self):
        payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis(view="bogus")))
        assert payload["error"] is True
        assert "bogus" in payload["message"]
        assert "trend" in payload["message"] and "chain" in payload["message"]

    def test_chain_unknown_product_surfaces_ok_false(self, monkeypatch):
        """MCP 侧也走看板契约（ok=False），不抛错、不冒充空数据。"""
        _patch_chain_sources(monkeypatch)
        payload = json.loads(
            asyncio.run(tool_mod.get_index_futures_basis(view="chain", product="ZZ"))
        )
        assert payload["ok"] is False
        assert "ZZ" in payload["reason"]


# ════════════════════════════════════════════════════════════════
# 5. 真连（network 标）
# ════════════════════════════════════════════════════════════════

@pytest.mark.network
def test_real_trend_series_non_empty():
    """7727 真连：四品种年化趋势至少一条序列有数。"""
    out = svc.trend(20)
    assert out["series"], f"trend 序列为空：{out}"
    assert any(set(row) & {"IF", "IH", "IC", "IM"} for row in out["series"])


@pytest.mark.network
def test_real_chain_has_at_least_two_months():
    """7727 真连：IC 合约链月份 ≥ 2（当季合约挂牌规律）。"""
    out = svc.chain_detail("IC")
    assert out["ok"] is True
    assert len(out["rows"]) >= 2, f"合约链月份不足：{out}"
