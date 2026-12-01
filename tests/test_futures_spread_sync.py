"""价差日 K 建库同步编排测试（SPREAD-02）：两腿取数 → 合成 → 落库。

`sync_pair_daily` 是首次建库入口（工单验收：从数据通道拉全历史一次性导入）。
测试 mock `daily_bars`（不打真实网络）+ 落库目录指向 tmp。
"""

from __future__ import annotations

import pytest
from tradex.service import futures_spread_service as svc
from tradex.service import futures_spread_store as store


def _bars(dates, base=100.0):
    return [{"date": d, "open": base, "high": base + 10, "low": base - 10,
             "close": base + 1, "volume": 1000.0} for d in dates]


@pytest.fixture()
def tmp_store(monkeypatch, tmp_path):
    monkeypatch.setenv(store.ENV_DATA_DIR, str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _no_backup_network(monkeypatch):
    """sync 走全史回补时会试备源——统一 mock 掉，绝不打真实网络。"""
    def _down(sym):
        raise RuntimeError("backup down")
    monkeypatch.setattr(svc.futures_daily_backup, "fetch_sina_futures_daily", _down)
    monkeypatch.setattr(svc.futures_daily_backup, "fetch_em_futures_daily", _down)


class TestSyncPairDaily:
    def test_first_import(self, monkeypatch, tmp_store):
        """首次建库：双腿全历史取数 → 合成 → 全部落库。"""
        calls = []

        def fake_daily_bars(product, count=0):
            calls.append((product, count))
            bars = {
                "IC": _bars([20240102, 20240103], 100.0),
                "IM": _bars([20240102, 20240103], 60.0),
            }[product]
            return {"ok": True, "product": product, "source": "tq", "bars": bars}

        monkeypatch.setattr(svc, "daily_bars", fake_daily_bars)
        r = svc.sync_pair_daily("im-ic")
        assert r["ok"] is True and r["pair"] == "IC-IM"
        assert r["added"] == [20240102, 20240103]
        assert r["source"] == "tq"  # 两腿同源去重
        # 全历史口径：count 默认 0 → 内部译成 _FULL_COUNT 大数（7727 拒绝 count<=0）
        assert calls == [("IC", svc._FULL_COUNT), ("IM", svc._FULL_COUNT)]
        rows = store.load_bars("IC-IM")
        assert [x["close"] for x in rows] == [40.0, 40.0]  # (101.0)-(61.0)
        # SPREAD-05：腿级 OHLC 原料同步落库（共同交易日子集）
        legs = store.load_leg_bars("IC-IM")
        assert [x["date"] for x in legs] == [20240102, 20240103]
        assert legs[0]["a_close"] == 101.0 and legs[0]["b_close"] == 61.0

    def test_incremental_idempotent(self, monkeypatch, tmp_store):
        """重跑幂等：已有日期跳过、只追加新交易日。"""
        monkeypatch.setattr(svc, "daily_bars", lambda p, count=0: {
            "ok": True, "product": p, "source": "tq",
            "bars": _bars([20240102, 20240103], 100.0 if p == "IC" else 60.0),
        })
        first = svc.sync_pair_daily("IC-IM")
        assert first["added"] == [20240102, 20240103]
        second = svc.sync_pair_daily("IC-IM")
        assert second["added"] == [] and second["skipped"] == 2
        assert second["backed_up"] is False

    def test_invalid_pair_error_object(self, tmp_store):
        r = svc.sync_pair_daily("IC-RB")
        assert r["ok"] is False and "组合" in r["reason"]

    def test_leg_failure_error_object(self, monkeypatch, tmp_store):
        """任一腿三源全失败 → 明确错误对象（含失败腿标识），不落库。"""
        def fake(product, count=0):
            if product != "IC":
                return {"ok": False, "product": product, "reason": "三源均失败"}
            return {"ok": True, "product": product, "source": "tq",
                    "bars": _bars([20240102])}

        monkeypatch.setattr(svc, "daily_bars", fake)
        r = svc.sync_pair_daily("IC-IM")
        assert r["ok"] is False
        assert "IM" in r["reason"] and "三源均失败" in r["reason"]
        assert store.load_bars("IC-IM") == []

    def test_no_common_days_error_object(self, monkeypatch, tmp_store):
        """两腿日期零交集 → 明确错误对象，不落库。"""
        monkeypatch.setattr(svc, "daily_bars", lambda p, count=0: {
            "ok": True, "product": p, "source": "tq",
            "bars": _bars([20240102] if p == "IC" else [20240105]),
        })
        r = svc.sync_pair_daily("IC-IM")
        assert r["ok"] is False and "共同交易日" in r["reason"]
        assert store.load_bars("IC-IM") == []


class TestFullHistoryBackfill:
    """全史回补：TQ 7727 单次有根数上限，备源回补早于 TQ 首日的区段。"""

    def test_tq_truncated_backfilled_from_sina(self, monkeypatch, tmp_store):
        def fake_daily_bars(product, count=0):
            # TQ 只回最近 2 根（模拟 7727 根数上限）
            return {"ok": True, "product": product, "source": "tq",
                    "bars": _bars([20240103, 20240104], 100.0 if product == "IC" else 60.0)}
        monkeypatch.setattr(svc, "daily_bars", fake_daily_bars)
        monkeypatch.setattr(svc.futures_daily_backup, "fetch_sina_futures_daily",
                            lambda sym: _bars([20240101, 20240102, 20240103, 20240104],
                                              100.0 if sym == "IC" else 60.0))
        r = svc.sync_pair_daily("IC-IM")
        assert r["ok"] is True and r["source"] == "tq+sina"
        assert r["added"] == [20240101, 20240102, 20240103, 20240104]
        assert [b["date"] for b in store.load_bars("IC-IM")] == [20240101, 20240102, 20240103, 20240104]

    def test_tq_primacy_on_overlap(self, monkeypatch, tmp_store):
        """重叠区以 TQ 为准：回补只取早于 TQ 首日的日期，不混源改写。"""
        def fake_daily_bars(product, count=0):
            return {"ok": True, "product": product, "source": "tq",
                    "bars": _bars([20240103], 100.0 if product == "IC" else 60.0)}
        monkeypatch.setattr(svc, "daily_bars", fake_daily_bars)
        # 备源给同日但不同价 + 更早一日：同日价必须不被采纳
        monkeypatch.setattr(svc.futures_daily_backup, "fetch_sina_futures_daily",
                            lambda sym: _bars([20240102, 20240103], 200.0 if sym == "IC" else 60.0))
        r = svc.sync_pair_daily("IC-IM")
        assert r["ok"] is True
        rows = store.load_bars("IC-IM")
        assert [b["date"] for b in rows] == [20240102, 20240103]
        assert rows[-1]["close"] == 40.0   # TQ 价 101-61=40，备源价 201-61=140 未混入

    def test_backfill_failure_degrades_honest(self, monkeypatch, tmp_store):
        """备源全失败 → 仅 TQ 覆盖段照常落库（诚实降级，不阻断建库）。"""
        monkeypatch.setattr(svc, "daily_bars", lambda p, count=0: {
            "ok": True, "product": p, "source": "tq",
            "bars": _bars([20240102], 100.0 if p == "IC" else 60.0),
        })  # 备源由 autouse fixture 打死
        r = svc.sync_pair_daily("IC-IM")
        assert r["ok"] is True and r["source"] == "tq" and r["added"] == [20240102]


class TestUnsettledTodayGuard:
    """结算守卫：append-only 下未定稿当日 bar 宁缺勿错（半日快照不可修正）。"""

    def test_intraday_drops_today(self):
        now = svc.datetime(2024, 1, 5, 12, 0)  # 午间
        bars = _bars([20240103, 20240104, 20240105])
        assert [b["date"] for b in svc._drop_unsettled_today(bars, now)] == [20240103, 20240104]

    def test_after_settlement_keeps_today(self):
        now = svc.datetime(2024, 1, 5, 16, 30)  # 收盘 + 结算缓冲后
        bars = _bars([20240104, 20240105])
        assert [b["date"] for b in svc._drop_unsettled_today(bars, now)] == [20240104, 20240105]

    def test_sync_defaults_to_guard(self, monkeypatch, tmp_store):
        """sync 默认走守卫：盘中取到当日 bar 不落库；include_today 显式放行。"""
        monkeypatch.setattr(svc, "daily_bars", lambda p, count=0: {
            "ok": True, "product": p, "source": "tq",
            "bars": _bars([20240102, 20240103], 100.0 if p == "IC" else 60.0),
        })
        # 20240103 设为「今天」：now 当日 12 点（半日快照）
        real_drop = svc._drop_unsettled_today
        monkeypatch.setattr(
            svc, "_drop_unsettled_today",
            lambda bars, now=None: real_drop(bars, svc.datetime(2024, 1, 3, 12, 0)),
        )
        r = svc.sync_pair_daily("IC-IM")
        assert r["ok"] is True and r["added"] == [20240102]
        assert [b["date"] for b in store.load_bars("IC-IM")] == [20240102]


class TestLegAppendBestEffort:
    """SPREAD-05：腿级原料落库失败不致命（sync 主面照常成功，视图层诚实降级）。"""

    def test_leg_store_failure_does_not_fail_sync(self, monkeypatch, tmp_store):
        monkeypatch.setattr(svc, "daily_bars", lambda p, count=0: {
            "ok": True, "product": p, "source": "tq",
            "bars": _bars([20240102], 100.0 if p == "IC" else 60.0),
        })

        def _boom(*args, **kwargs):
            raise RuntimeError("leg store down")

        monkeypatch.setattr(store, "append_leg_bars", _boom)
        r = svc.sync_pair_daily("IC-IM")
        assert r["ok"] is True and r["added"] == [20240102]
        assert len(store.load_bars("IC-IM")) == 1  # 价差主面不受影响

