"""FUTBASIS · FUTB-07：黄金样本离线回归（64 号交接文档 §1.4 固化 fixture）。

**为什么单开一条**：FUTB-01/02 的黄金样本断言写在各自的实现测试里（内联常量），
本票把它固化成**独立 JSON fixture**（`tests/fixtures/futures_basis_golden_20261130.json`），
好处有三：

1. **永久保留**：2026-11-30 收盘的四品种快照 + IC 合约链四个月份 + trend(60)
   `products[]`（年化 / 窗口分位）三块数据一次性入档，不随测试文件重写而丢失；
2. **跨票复用**：FUTB-07 的双端真连回归（`scripts/check_futures_parity.py`）与本
   离线用例读同一份样本，口径只有一个真源；
3. **口径可重算**：fixture 里存的是**原始记录**（快照价、trend 序列、链行），
   用例从记录**重算**年化/分位/基差率，而不是拿记录去比记录——真实数值语义
   （分位口径、年化公式）因此被独立锁定。

**时效纪律**：本 fixture 只用于离线（取数层 monkeypatch）。拿它硬比当日真连值
跨日必红——当日一致性由 `tests/test_futures_cross_endpoint.py`（network）负责。

覆盖：① fixture 内部自洽（doc_1_4 段 ↔ 记录段）② 快照四品种逐字段
③ trend(60) 分位/年化的独立重算 ④ IC 链四合约价格派生口径与行序。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradex.data_sources import cffex_fetchers as cffex
from tradex.data_sources import eltdx_fetchers
from tradex.service import index_futures_service as svc

CN = ZoneInfo("Asia/Shanghai")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "futures_basis_golden_20261130.json"
GOLD_DAY = date(2026, 11, 30)
GOLD_DTE = 18  # 2026-11-30 → 2026-12-18（当月第三个周五）

SNAPSHOT_KEYS = {
    "id", "name", "fut_code", "fut_price", "idx_price",
    "basis", "basis_pct", "annual", "days_to_expiry", "oi",
}
CHAIN_ROW_KEYS = {
    "code", "type", "expiry", "dte", "fut_price", "fut_chg_pct", "basis",
    "basis_pct", "annual", "hist_n", "rank", "status", "action",
}


@pytest.fixture(scope="module")
def golden() -> dict:
    """黄金样本（模块内共享；只读）。"""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# ════════════════════════════════════════════════════════════════
# 1. fixture 内部自洽：§1.4 人工录入段 ↔ 端点记录段
# ════════════════════════════════════════════════════════════════

class TestFixtureIntegrity:
    def test_meta_pins_trade_date_and_tolerance(self, golden):
        """meta 声明交易日与容差（0.01 = 工单口径），且样本不被误当当日值。"""
        assert golden["meta"]["trade_date"] == "2026-11-30"
        assert golden["meta"]["tolerance_abs"] == 0.01
        assert "禁止拿它硬比当日真连值" in golden["meta"]["note"]

    def test_doc_rows_match_recorded_snapshot(self, golden):
        """§1.4 人工录入的四品种数 ↔ 端点记录的快照（两侧独立来源，防单侧改坏）。"""
        recorded = {r["id"]: r for r in golden["snapshot"]["items"]}
        assert [d["id"] for d in golden["doc_1_4"]["snapshot"]] == ["IF", "IH", "IC", "IM"]
        for doc in golden["doc_1_4"]["snapshot"]:
            row = recorded[doc["id"]]
            assert row["name"] == doc["name"]
            for field in ("fut_price", "idx_price", "basis", "basis_pct", "annual"):
                assert row[field] == pytest.approx(doc[field], abs=0.01), f"{doc['id']}.{field}"
            assert row["days_to_expiry"] == GOLD_DTE

    def test_doc_rows_match_recorded_chain(self, golden):
        """§1.4 记的 IC 四月份升贴水率 ↔ 链记录（§1.4 只留两位小数）。"""
        recorded = {r["code"]: r for r in golden["chain_IC"]["rows"]}
        assert [d["code"] for d in golden["doc_1_4"]["chain_IC"]] == list(recorded)
        for doc in golden["doc_1_4"]["chain_IC"]:
            assert recorded[doc["code"]]["basis_pct"] == pytest.approx(
                doc["basis_pct"], abs=0.01), doc["code"]

    def test_doc_rank_matches_trend_products(self, golden):
        """§1.4 的 60 日分位 ↔ trend60.products[].rank（同一天同一口径）。"""
        products = {p["id"]: p for p in golden["trend60"]["products"]}
        for doc in golden["doc_1_4"]["snapshot"]:
            assert products[doc["id"]]["rank"] == pytest.approx(doc["rank_60"], abs=0.01)


# ════════════════════════════════════════════════════════════════
# 2. 快照：四品种逐字段（取数层 monkeypatch，离线）
# ════════════════════════════════════════════════════════════════

def _patch_snapshot_sources(monkeypatch, golden: dict) -> None:
    """用 fixture 记录的价格替换两路取数；时钟冻结在收盘时刻。"""
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 11, 30, 15, 0, 5, tzinfo=CN))
    fut = {r["fut_code"]: {"price": r["fut_price"], "oi": r["oi"]}
           for r in golden["snapshot"]["items"]}
    by_id = {r["id"]: r["idx_price"] for r in golden["snapshot"]["items"]}
    idx = {p["idx"]: by_id[p["id"]] for p in svc.PRODUCTS}

    monkeypatch.setattr(cffex, "fetch_futures_quote",
                        lambda code, market=svc.CFFEX_MARKET: dict(fut[code]) if code in fut else None)
    monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote",
                        lambda code: pd.DataFrame([{"最新价": idx[code]}]) if code in idx else None)


class TestSnapshotGolden:
    def test_four_products_field_by_field(self, monkeypatch, golden):
        """四品种：期货价 / 现货 / 基差 / 升贴水率 / 年化 / 剩余天数 / 持仓，容差 0.01。"""
        _patch_snapshot_sources(monkeypatch, golden)
        snap = svc.snapshot()

        assert snap["count"] == 4
        rows = {r["id"]: r for r in snap["items"]}
        assert list(rows) == ["IF", "IH", "IC", "IM"]
        recorded = {r["id"]: r for r in golden["snapshot"]["items"]}
        for pid, gold in recorded.items():
            row = rows[pid]
            for field in ("fut_price", "idx_price", "basis", "basis_pct", "annual"):
                assert row[field] == pytest.approx(gold[field], abs=0.01), f"{pid}.{field}"
            assert row["days_to_expiry"] == gold["days_to_expiry"] == GOLD_DTE
            assert row["oi"] == pytest.approx(gold["oi"])
            assert row["name"] == gold["name"]
            assert row["fut_code"] == gold["fut_code"]

    def test_row_shape_is_board_contract(self, monkeypatch, golden):
        """items[] 键集合与看板契约逐字一致（多/少键都是破前端契约）。"""
        _patch_snapshot_sources(monkeypatch, golden)
        for row in svc.snapshot()["items"]:
            assert set(row) == SNAPSHOT_KEYS
        assert set(golden["snapshot"]["items"][0]) == SNAPSHOT_KEYS


# ════════════════════════════════════════════════════════════════
# 3. trend(60)：从记录序列重算分位与年化（口径独立锁定）
# ════════════════════════════════════════════════════════════════

class TestTrend60Golden:
    def test_series_covers_four_products_for_every_day(self, golden):
        """trend 序列每天四品种齐全（缺键会让前端折线断开，看板同款要求）。"""
        series = golden["trend60"]["series"]
        assert golden["trend60"]["days"] == 60
        assert len(series) == 60
        for row in series:  # 1 个 t + 4 个品种键
            assert set(row) == {"t", "IF", "IH", "IC", "IM"}
            assert isinstance(row["t"], int)

    def test_rank_and_annual_recomputed_from_series(self, golden):
        """用记录的 60 日序列**重算**窗口分位与年化，须等于记录的 products[]。

        这是本 fixture 的核心价值：比的是「口径能否从真实序列复现」，
        而不是「记录是否等于记录」。样本 <20 返回 50 的边界另由 FUTB-02 用例锁定。
        """
        series = golden["trend60"]["series"]
        for prod in golden["trend60"]["products"]:
            pid = prod["id"]
            values = [row[pid] for row in series]
            assert prod["n"] == len(values) == 60
            assert values[-1] == pytest.approx(prod["basis_pct"], abs=0.01)
            # 记录值按 build_trend 口径取整（rank 1 位）后再对
            assert round(svc.percentile_rank(values, values[-1]), 1) == prod["rank"]
            # 序列是 4 位小数存档，年化把舍入误差放大约 365/dte≈20 倍 → 容差 0.01
            assert svc.annualize(values[-1], GOLD_DAY) == pytest.approx(prod["annual"], abs=0.01)

    def test_products_order_and_keys(self, golden):
        """products[] 按 IF/IH/IC/IM 原序，键集合固定（hub 补充段，shim 会剥）。"""
        prods = golden["trend60"]["products"]
        assert [p["id"] for p in prods] == ["IF", "IH", "IC", "IM"]
        assert set(prods[0]) == {"id", "name", "basis_pct", "annual", "rank", "n"}


# ════════════════════════════════════════════════════════════════
# 4. IC 合约链：四合约价格派生口径 + 行序 + 类型
# ════════════════════════════════════════════════════════════════

def _patch_chain_sources(monkeypatch, golden: dict) -> None:
    """链视图取数替换：四合约报价 + 现货价；历史序列置空（fixture 未记录历史）。

    历史相关字段（`hist_n` / `rank` / `percentiles`）与昨收相关字段（`fut_chg_pct`）
    不在离线断言内——2026-11-30 的逐日历史与各合约昨收 §1.4 未记录，硬造只会
    变成「拿输入凑输出」；这三类由双端真连用例（network）对齐真实上游覆盖。
    """
    chain = golden["chain_IC"]
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 11, 30, 15, 0, 5, tzinfo=CN))
    quotes = {r["code"]: {"price": r["fut_price"], "prev_close": 0.0,
                          "oi": 0.0} for r in chain["rows"]}
    idx_price = chain["idx_price"]

    monkeypatch.setattr(cffex, "fetch_futures_quote",
                        lambda code, market=svc.CFFEX_MARKET: dict(quotes[code]) if code in quotes else None)
    monkeypatch.setattr(cffex, "fetch_futures_daily_points", lambda code, count: [])
    monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote",
                        lambda code: pd.DataFrame([{"最新价": idx_price}]))
    monkeypatch.setattr(eltdx_fetchers, "fetch_historical_kline",
                        lambda symbol, period="day", count=260: None)


class TestChainGolden:
    def test_rows_match_golden_by_code(self, monkeypatch, golden):
        """IC 四合约：期货价 / 基差 / 升贴水率 / 年化 / 类型 / 到期 / dte，容差 0.01。"""
        _patch_chain_sources(monkeypatch, golden)
        out = svc.chain_detail("IC")

        assert out["ok"] is True
        assert out["id"] == "IC" and out["name"] == "中证500"
        assert out["idx_price"] == pytest.approx(golden["chain_IC"]["idx_price"], abs=0.01)

        rows = {r["code"]: r for r in out["rows"]}
        gold_rows = {r["code"]: r for r in golden["chain_IC"]["rows"]}
        assert list(rows) == list(gold_rows) == ["IC2612", "IC2701", "IC2703", "IC2706"]
        for code, gold in gold_rows.items():
            row = rows[code]
            assert row["type"] == gold["type"], code
            assert row["expiry"] == gold["expiry"], code
            assert row["dte"] == gold["dte"], code
            assert row["fut_price"] == pytest.approx(gold["fut_price"], abs=0.01), code
            assert row["basis"] == pytest.approx(gold["basis"], abs=0.01), code
            assert row["basis_pct"] == pytest.approx(gold["basis_pct"], abs=0.01), code
            assert row["annual"] == pytest.approx(gold["annual"], abs=0.01), code
            assert row["status"] == gold["status"], code
            assert row["action"] == gold["action"], code

    def test_row_shape_is_board_contract(self, monkeypatch, golden):
        """rows[] 键集合与看板契约逐字一致。"""
        _patch_chain_sources(monkeypatch, golden)
        for row in svc.chain_detail("IC")["rows"]:
            assert set(row) == CHAIN_ROW_KEYS
        assert set(golden["chain_IC"]["rows"][0]) == CHAIN_ROW_KEYS

    def test_rows_sorted_by_dte(self, monkeypatch, golden):
        """行序按剩余天数升序（看板同款；前端直接按顺序渲染，不排序）。"""
        _patch_chain_sources(monkeypatch, golden)
        dtes = [r["dte"] for r in svc.chain_detail("IC")["rows"]]
        assert dtes == sorted(dtes) == [18, 46, 109, 200]
