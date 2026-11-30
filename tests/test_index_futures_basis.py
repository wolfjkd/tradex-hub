"""FUTBASIS · FUTB-01：期指升贴水快照（7727 取数 → 口径纯函数 → 服务层 → MCP）。

来源：TradeX 看板 `tradex_app/modules/futures_basis.py`（下沉前的唯一实现）。
本用例是该实现的**行为等价锚**：纯函数逐个平移、黄金样本离线锁定。

覆盖四层：
  1. 口径纯函数 8 个（含三处边界：现货 ≤0 返回 (0,0)、交割日当天按 1 天防除零、
     样本 <20 分位返回 50）
  2. 7727 取数层：模块级单例 / 串行互斥 / 判死窗口 / 重试 2 次 / 缺数返回 None
  3. 服务层快照：2026-11-30 收盘黄金样本（夹具 §1.4）逐字段一致，容差 0.01
  4. MCP 工具：`register(mcp)` 函数轨真实在册 + view 校验 + 自洽校验

真连用例一律打 `@pytest.mark.network`（全量门 `-m "not network"` 跳过）。
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradex.data_sources import cffex_fetchers as cffex
from tradex.data_sources import eltdx_fetchers
from tradex.service import index_futures_service as svc
from tradex.tools import index_futures as tool_mod

CN = ZoneInfo("Asia/Shanghai")

# ── 2026-11-30 收盘黄金样本（64 号交接文档 §1.4）───────────────────────────
GOLD_FUT = {
    "IFL0": {"price": 4082.6, "prev_close": 4058.6, "oi": 88409},
    "IHL0": {"price": 2825.8, "prev_close": 2827.0, "oi": 35249},
    "ICL0": {"price": 6517.6, "prev_close": 6307.6, "oi": 152223},
    "IML0": {"price": 6238.8, "prev_close": 5958.8, "oi": 339098},
}
GOLD_IDX = {
    "sh000300": 4114.32,
    "sh000016": 2850.91,
    "sh000905": 6572.73,
    "sh000852": 6265.01,
}
GOLD_ROWS = {
    # id: (期货, 现货, 基差, 升贴水率, 年化)
    "IF": (4082.6, 4114.32, -31.72, -0.77, -15.63),
    "IH": (2825.8, 2850.91, -25.11, -0.88, -17.86),
    "IC": (6517.6, 6572.73, -55.13, -0.84, -17.01),
    "IM": (6238.8, 6265.01, -26.21, -0.42, -8.48),
}
GOLD_DAY = date(2026, 11, 30)
GOLD_DTE = 18  # 2026-11-30 → 2026-12-18（当月第三个周五）


# ════════════════════════════════════════════════════════════════
# 1. 口径纯函数（8 个，行为须与看板逐字等价）
# ════════════════════════════════════════════════════════════════

class TestDeliveryDate:
    def test_next_third_friday_from_nov_end(self):
        """2026-11-30（周一）→ 2026-12-18（12 月第三个周五）。"""
        assert svc.next_delivery_date(GOLD_DAY) == date(2026, 12, 18)

    def test_before_third_friday_stays_same_month(self):
        """11 月第三个周五 = 11/20；11/18 未到 → 当月（看板同名用例平移）。"""
        assert svc.next_delivery_date(date(2026, 11, 18)) == date(2026, 11, 20)

    def test_on_delivery_day_returns_same_day(self):
        """交割日当天：>= 判定，不推到次月。"""
        assert svc.next_delivery_date(date(2026, 12, 18)) == date(2026, 12, 18)

    def test_cross_year(self):
        """2026-12-25 已过 12 月交割 → 2027-01-15（1 月第三个周五）。"""
        assert svc.next_delivery_date(date(2026, 12, 25)) == date(2027, 1, 15)

    def test_delivery_day_is_friday(self):
        """交割日必为周五（看板同名用例平移）。"""
        assert svc.next_delivery_date(date(2026, 11, 26)).weekday() == 4

    def test_default_now_uses_cn_today(self, monkeypatch):
        monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 11, 30, 15, 0, 0, tzinfo=CN))
        assert svc.next_delivery_date() == date(2026, 12, 18)


class TestAnnualize:
    def test_gold_sample_if(self):
        """IF：-0.77% ÷ 18 天 × 365 = -15.61%（样本四舍五入 -15.63）。"""
        assert svc.annualize(-0.77, GOLD_DAY) == pytest.approx(-15.6139, abs=1e-3)

    def test_premium_positive(self):
        """升水年化为正（看板同名用例平移）。"""
        assert svc.annualize(0.3, GOLD_DAY) > 0

    def test_delivery_day_guards_division_by_zero(self):
        """交割日当天剩余 0 天 → 按 1 天算（防除零，边界）。"""
        assert svc.annualize(-0.77, date(2026, 12, 18)) == pytest.approx(-281.05, abs=1e-3)


class TestBasisOf:
    def test_gold_sample(self):
        basis, pct = svc.basis_of(4082.6, 4114.32)
        assert basis == pytest.approx(-31.72, abs=1e-6)
        assert pct == pytest.approx(-31.72 / 4114.32 * 100, abs=1e-9)

    def test_premium_positive(self):
        """期货高于现货 → 基差与升贴水率同为正（看板同名用例平移）。"""
        basis, pct = svc.basis_of(3900.0, 3894.59)
        assert basis > 0 and pct > 0

    @pytest.mark.parametrize("fut,idx", [(4082.6, 0), (4082.6, -1.0), (0, 4114.32), (None, 4114.32)])
    def test_illegal_input_returns_zero_pair(self, fut, idx):
        """现货 ≤0 或期货缺失 → (0, 0)：上游坏数据不冒充口径（边界）。"""
        assert svc.basis_of(fut, idx) == (0.0, 0.0)


class TestAlignPairSeries:
    def test_intersection_only(self):
        """取两侧交集，现货缺/≤0 的键剔除。"""
        fut = [(930, 100.0), (931, 200.0), (932, 300.0)]
        idx = [(930, 50.0), (932, 0.0)]
        assert svc.align_pair_series(fut, idx) == [(930, 100.0)]

    def test_drops_bad_spot(self):
        """现货 ≤0 → 该键剔除（看板同名用例平移）。"""
        assert svc.align_pair_series([(930, 100.0)], [(930, -1.0)]) == []

    def test_empty_sides(self):
        assert svc.align_pair_series([], [(930, 1.0)]) == []
        assert svc.align_pair_series([(930, 1.0)], []) == []


class TestPercentileRank:
    def test_small_sample_returns_neutral(self):
        """样本 <20 不足判分布 → 50（边界）。"""
        assert svc.percentile_rank([float(i) for i in range(19)], 5.0) == 50.0

    def test_full_sample_rank(self):
        series = [float(i) for i in range(20)]
        assert svc.percentile_rank(series, 9.0) == pytest.approx(50.0)
        assert svc.percentile_rank(series, 19.0) == pytest.approx(100.0)
        assert svc.percentile_rank(series, -1.0) == pytest.approx(0.0)


class TestStatusLabel:
    @pytest.mark.parametrize(
        "pct,want",
        [
            (-3.01, "极深贴水"),
            (-3.0, "极深贴水"),
            (-1.51, "深贴水"),
            (-1.5, "深贴水"),
            (-1.49, "贴水"),
            (-0.01, "贴水"),
            (0.0, "升水"),
            (1.49, "升水"),
            (1.5, "极深升水"),
            (9.9, "极深升水"),
        ],
    )
    def test_thresholds(self, pct, want):
        assert svc.status_label(pct) == want


class TestActionLabel:
    @pytest.mark.parametrize(
        "pct,want",
        [(-3.0, "买入"), (-1.5, "可持有"), (-0.01, "可持有"), (0.0, "观望"), (2.0, "观望")],
    )
    def test_thresholds(self, pct, want):
        assert svc.action_label(pct) == want


class TestContractType:
    def test_near_months(self):
        assert svc.contract_type_of(0, date(2027, 3, 19)) == "当月"
        assert svc.contract_type_of(1, date(2027, 3, 19)) == "次月"

    def test_quarter_vs_far(self):
        assert svc.contract_type_of(2, date(2027, 3, 19)) == "季月"
        assert svc.contract_type_of(2, date(2027, 2, 19)) == "远月"


class TestConstants:
    def test_product_mapping(self):
        """四品种映射与期货代码一字不差（看板口径）。"""
        assert [(p["id"], p["fut"], p["idx"]) for p in svc.PRODUCTS] == [
            ("IF", "IFL0", "sh000300"),
            ("IH", "IHL0", "sh000016"),
            ("IC", "ICL0", "sh000905"),
            ("IM", "IML0", "sh000852"),
        ]

    def test_cffex_market_is_dashboard_defined(self):
        """CFFEX 市场号 47 是看板自定常量（ExTdxClient 无此属性），须随常量迁移。"""
        assert svc.CFFEX_MARKET == 47


# ════════════════════════════════════════════════════════════════
# 2. 7727 取数层（独立单例 / 串行互斥 / 判死 / 重试）
# ════════════════════════════════════════════════════════════════

class _FakeEx:
    """最小 ExTdxClient 替身：记录调用次数，可按脚本抛错。"""

    def __init__(self, fail_times: int = 0, quote: dict | None = None):
        self.calls = 0
        self.closed = 0
        self.fail_times = fail_times
        self.quote = quote

    def get_instrument_quote(self, market: int, code: str):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError(f"boom {code}")
        return SimpleNamespace(**self.quote) if self.quote else None

    def close(self):
        self.closed += 1


@pytest.fixture(autouse=True)
def _reset_ex_state():
    """每条用例前后清空模块级单例与判死窗口（状态是进程级的）。"""
    cffex.reset_client()
    cffex._dead_until = 0.0
    yield
    cffex.reset_client()
    cffex._dead_until = 0.0


class TestFetcherSingleton:
    def test_single_module_level_instance(self, monkeypatch):
        """同模块内两次取客户端 → 同一个对象，构造只发生一次。"""
        built: list[_FakeEx] = []

        def _build() -> _FakeEx:
            client = _FakeEx()
            built.append(client)
            return client

        monkeypatch.setattr(cffex, "_build_client", _build)
        assert cffex._get_client() is cffex._get_client()
        assert len(built) == 1

    def test_reset_drops_and_closes(self, monkeypatch):
        """重置即关闭旧连接（防 socket 泄漏 + 坏连接复用）。"""
        client = _FakeEx()
        monkeypatch.setattr(cffex, "_build_client", lambda: client)
        assert cffex._get_client() is client
        cffex.reset_client()
        assert client.closed == 1
        assert cffex._client is None

    def test_independent_from_7709_client(self):
        """7727 取数层不得复用 hub 7709 客户端（两套协议独立）。"""
        assert not hasattr(cffex, "_ex_client")
        assert not hasattr(cffex, "fetch_realtime_quote")
        assert not hasattr(eltdx_fetchers, "_ex_client")


class TestFetcherSerialization:
    def test_concurrent_calls_never_overlap(self, monkeypatch):
        """单连接共享、协议帧不允许交错 → 调用必须互斥串行。"""
        monkeypatch.setattr(cffex, "_build_client", lambda: _FakeEx())
        state = {"active": 0, "peak": 0}
        guard = threading.Lock()

        def _fn(_client):
            with guard:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            threading.Event().wait(0.03)
            with guard:
                state["active"] -= 1
            return "ok"

        threads = [threading.Thread(target=cffex.call, args=(_fn,)) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        assert state["peak"] == 1


class TestFetcherRetryAndDeadWindow:
    def test_retry_twice_then_success(self, monkeypatch):
        """首次失败 → 重建一次即成功（重试 2 次语义）。"""
        client = _FakeEx(fail_times=1, quote={"price": 4082.6, "pre_close": 4058.6, "kaicang": 88409})
        monkeypatch.setattr(cffex, "_build_client", lambda: client)
        assert cffex.fetch_futures_quote("IFL0") == {
            "price": 4082.6,
            "prev_close": 4058.6,
            "oi": 88409,
        }
        assert client.calls == 2

    def test_two_failures_open_dead_window(self, monkeypatch):
        """两次都失败 → 判死 10s，窗口内快速失败不再碰上游。"""
        client = _FakeEx(fail_times=99)
        monkeypatch.setattr(cffex, "_build_client", lambda: client)
        assert cffex.fetch_futures_quote("IFL0") is None
        assert client.calls == 2
        calls_before = client.calls
        assert cffex.fetch_futures_quote("IHL0") is None
        assert client.calls == calls_before  # 窗口内未再调用

    def test_dead_window_expires(self, monkeypatch):
        """判死窗口过期后恢复尝试。"""
        client = _FakeEx(fail_times=99)
        monkeypatch.setattr(cffex, "_build_client", lambda: client)
        cffex.fetch_futures_quote("IFL0")
        cffex._dead_until = 0.0  # 模拟时间流逝
        cffex.fetch_futures_quote("IFL0")
        assert client.calls == 4

    def test_no_price_means_missing_product(self, monkeypatch):
        """报价无价 → None（缺品种语义，不抛）。"""
        monkeypatch.setattr(
            cffex, "_build_client", lambda: _FakeEx(quote={"price": None, "pre_close": 1.0, "kaicang": 0})
        )
        assert cffex.fetch_futures_quote("IFL0") is None


# ════════════════════════════════════════════════════════════════
# 3. 服务层快照（黄金样本离线 fixture）
# ════════════════════════════════════════════════════════════════

def _patch_gold_sources(monkeypatch, *, missing: str | None = None) -> None:
    """用 2026-11-30 收盘数据替换两路取数（离线 fixture，不碰网络）。"""
    monkeypatch.setattr(
        svc, "_now", lambda: datetime(2026, 11, 30, 15, 0, 5, tzinfo=CN)
    )

    def _fut(code: str, market: int = svc.CFFEX_MARKET) -> dict | None:
        assert market == svc.CFFEX_MARKET
        if code == missing:
            return None
        return dict(GOLD_FUT[code])

    def _idx(code: str) -> pd.DataFrame | None:
        if code == missing:
            return None
        return pd.DataFrame([{"最新价": GOLD_IDX[code]}])

    monkeypatch.setattr(cffex, "fetch_futures_quote", _fut)
    monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote", _idx)


class TestSnapshotGoldSample:
    def test_four_products_field_by_field(self, monkeypatch):
        """四品种逐字段对齐 §1.4 黄金样本（容差 0.01）。"""
        _patch_gold_sources(monkeypatch)
        snap = svc.snapshot()

        assert snap["count"] == 4
        assert snap["cached_at"] == "15:00:05"
        rows = {r["id"]: r for r in snap["items"]}
        assert list(rows) == ["IF", "IH", "IC", "IM"]
        for pid, (fut, idx, basis, pct, annual) in GOLD_ROWS.items():
            row = rows[pid]
            assert row["fut_price"] == pytest.approx(fut, abs=0.01)
            assert row["idx_price"] == pytest.approx(idx, abs=0.01)
            assert row["basis"] == pytest.approx(basis, abs=0.01)
            assert row["basis_pct"] == pytest.approx(pct, abs=0.01)
            assert row["annual"] == pytest.approx(annual, abs=0.01)
            assert row["days_to_expiry"] == GOLD_DTE
        assert rows["IF"]["oi"] == 88409

    def test_row_shape_matches_dashboard(self, monkeypatch):
        """items[] 字段与看板同形（前端 TS 类型即契约）。"""
        _patch_gold_sources(monkeypatch)
        row = svc.snapshot()["items"][0]
        assert set(row) == {
            "id", "name", "fut_code", "fut_price", "idx_price",
            "basis", "basis_pct", "annual", "days_to_expiry", "oi",
        }
        assert row["name"] == "沪深300"
        assert row["fut_code"] == "IFL0"

    def test_self_consistent(self, monkeypatch):
        """自洽校验：基差 = 期货 − 现货；升贴水率 = 基差 ÷ 现货 × 100。"""
        _patch_gold_sources(monkeypatch)
        for row in svc.snapshot()["items"]:
            assert row["basis"] == pytest.approx(row["fut_price"] - row["idx_price"], abs=0.01)
            assert row["basis_pct"] == pytest.approx(
                row["basis"] / row["idx_price"] * 100, abs=0.01
            )

    def test_missing_product_degrades_to_none(self, monkeypatch):
        """单品种缺数 → 该行字段 None（前端显示 --），count 减一，不抛。"""
        _patch_gold_sources(monkeypatch, missing="IHL0")
        snap = svc.snapshot()
        assert snap["count"] == 3
        ih = next(r for r in snap["items"] if r["id"] == "IH")
        assert ih["fut_price"] is None and ih["basis_pct"] is None
        assert ih["days_to_expiry"] == GOLD_DTE

    def test_index_exception_degrades(self, monkeypatch):
        """现货取数抛错 → 该品种缺数（不整单失败）。"""
        _patch_gold_sources(monkeypatch)

        def _boom(_code: str):
            raise RuntimeError("7709 down")

        monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote", _boom)
        snap = svc.snapshot()
        assert snap["count"] == 0
        assert [r["fut_price"] for r in snap["items"]] == [None] * 4


# ════════════════════════════════════════════════════════════════
# 4. MCP 工具
# ════════════════════════════════════════════════════════════════

class TestMcpTool:
    def test_registered_via_register_function(self):
        """只走 register(mcp) 函数轨（装饰器轨已删除，用了会静默消失）。"""
        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP("test-index-futures")
        tool_mod.register(mcp)
        assert "get_index_futures_basis" in mcp._tool_manager._tools

    def test_snapshot_view_returns_four_products(self, monkeypatch):
        _patch_gold_sources(monkeypatch)
        raw = asyncio.run(tool_mod.get_index_futures_basis(view="snapshot"))
        payload = json.loads(raw)
        assert payload["count"] == 4
        assert [r["id"] for r in payload["items"]] == ["IF", "IH", "IC", "IM"]

    def test_default_view_is_snapshot(self, monkeypatch):
        _patch_gold_sources(monkeypatch)
        payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis()))
        assert payload["count"] == 4

    def test_unsupported_view_is_value_error(self):
        """未实现视图 → ValueError 语义（不静默返回空快照）。"""
        payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis(view="trend")))
        assert payload["error"] is True
        assert "trend" in payload["message"]

    def test_service_failure_surfaces_as_error(self, monkeypatch):
        def _boom() -> dict:
            raise RuntimeError("upstream down")

        monkeypatch.setattr(svc, "snapshot", _boom)
        payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis()))
        assert payload["error"] is True
        assert "upstream down" in payload["message"]


# ════════════════════════════════════════════════════════════════
# 5. 真连（network 标）
# ════════════════════════════════════════════════════════════════

@pytest.mark.network
def test_real_four_products_quote():
    """7727 真连：四品种主力连续报价非空。"""
    for product in svc.PRODUCTS:
        quote = cffex.fetch_futures_quote(product["fut"])
        assert quote is not None, f"{product['fut']} 无报价"
        assert quote["price"] > 0


@pytest.mark.network
def test_real_mcp_end_to_end_self_consistent():
    """真连端到端：经 MCP 工具取快照，四品种齐全且自洽（工单 129/131 落盘为可重复用例）。

    自洽口径：基差 = 期货价 − 现货价；升贴水率 = 基差 ÷ 现货 × 100。
    """
    payload = json.loads(asyncio.run(tool_mod.get_index_futures_basis(view="snapshot")))
    assert payload.get("error") is not True, payload
    assert payload["count"] == 4, f"四品种不全：{payload}"
    for row in payload["items"]:
        assert row["fut_price"] > 0 and row["idx_price"] > 0
        assert row["basis"] == pytest.approx(row["fut_price"] - row["idx_price"], abs=0.02)
        assert row["basis_pct"] == pytest.approx(
            row["basis"] / row["idx_price"] * 100, abs=0.01
        )
        assert row["days_to_expiry"] >= 0
