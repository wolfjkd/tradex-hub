"""价差视图测试（SPREAD-03）：`spread(pair)` 信封 + stale_cache 三档 TTL。

`spread` 是 SPREAD-03 的公共视图入口（REST 端点唯一取数面）。测试 mock
`store.load_bars` / `sync_pair_daily`（不打真实网络、不碰真实落库），缓存隔离
经 `clear_cache` + `wait_idle`（index_futures 视图测试同款）。
"""

from __future__ import annotations

import pytest
from tradex.service import futures_spread_service as svc
from tradex.utils import stale_cache

VIEW_KEYS = {"ok", "pair", "bars", "stats", "markers", "cached_at"}
STATS_KEYS = {"n", "start", "end", "last", "mean", "std", "band", "vol",
              "ma20", "ma60", "ma250", "p20", "p80", "pct_now", "hist", "rolling"}
BAR_KEYS = {"date", "open", "high", "low", "close"}


def _recent_dates(n: int) -> list[int]:
    """相对今天往回构造 n 个「YYYYMMDD」交易日（时间敏感测试禁写死死日期）。"""
    from datetime import timedelta
    today = svc._now().date()
    return [int((today - timedelta(days=n - 1 - i)).strftime("%Y%m%d")) for i in range(n)]


def _bars(dates, base=100.0):
    return [{"date": d, "open": base, "high": base + 10, "low": base - 10,
             "close": base + 1, "a_close": base + 1, "b_close": 60.0,
             "source": "tq"} for d in dates]


@pytest.fixture(autouse=True)
def _clean_cache():
    svc.clear_cache()
    svc._LEG_BACKFILL_TRIED.clear()  # SPREAD-05 回填标记每测重置
    stale_cache.wait_idle(timeout=2.0)
    yield
    stale_cache.wait_idle(timeout=2.0)
    svc.clear_cache()
    svc._LEG_BACKFILL_TRIED.clear()


def _seed_bars(monkeypatch, n=2):
    """库里有「截至今天」数据的场景：load_bars 直返，同步永不触发（打桩即断言）。

    SPREAD-05：腿级原料同步打桩成「全覆盖 + 无封板形态」（腿价恒定 → 无 9%
    涨跌幅）——标记为空是数据形态使然，不是占位；回填检查因覆盖全而不触发。
    """
    dates = _recent_dates(n)
    monkeypatch.setattr(svc.futures_spread_store, "load_bars",
                        lambda pair: _bars(dates))
    monkeypatch.setattr(svc.futures_spread_store, "load_leg_dates",
                        lambda pair: set(dates))
    monkeypatch.setattr(svc.futures_spread_store, "load_leg_bars",
                        lambda pair: [{"date": d, "a_high": 100.0, "a_low": 100.0,
                                       "a_close": 100.0, "b_high": 60.0,
                                       "b_low": 60.0, "b_close": 60.0}
                                      for d in dates])

    def _forbidden(*args, **kwargs):
        raise AssertionError("数据为当日时不应触发同步")

    monkeypatch.setattr(svc, "sync_pair_daily", _forbidden)


# ── 缓存键与三档 TTL（四处同步之两处：cache_key / ttl_policy）────────────────

class TestCacheKey:
    def test_key_contains_pair(self):
        assert svc.cache_key("spread", pair="IC-IM") == "futures_spread:spread:IC-IM"

    def test_key_distinguishes_pairs(self):
        assert svc.cache_key("spread", pair="IC-IM") != svc.cache_key("spread", pair="IF-IH")

    def test_unknown_view_raises(self):
        with pytest.raises(ValueError, match="不支持的 view"):
            svc.cache_key("snapshot", pair="IC-IM")


class TestTtlPolicy:
    """三档 TTL：完整 60s / 残缺 15s / 空 5s（SPEC 拍板⑥，逐字对齐）。"""

    def test_empty_bars_five_sec(self):
        assert svc.ttl_policy("spread", {"bars": [], "stats": {}}) == (True, 5)

    def test_stats_incomplete_fifteen_sec(self):
        """bars 非空但样本不足（std None，±1σ 带画不出）→ 残缺档 15s。"""
        value = {"bars": _bars([20240102]), "stats": {"std": None}}
        assert svc.ttl_policy("spread", value) == (True, 15)

    def test_full_sixty_sec(self):
        value = {"bars": _bars([20240102, 20240103]), "stats": {"std": 12.3}}
        assert svc.ttl_policy("spread", value) == (True, 60)

    def test_unknown_view_raises(self):
        with pytest.raises(ValueError, match="不支持的 view"):
            svc.ttl_policy("trend", {})


# ── spread() 视图入口：信封 / 归一化 / 非法 pair / 缓存行为 ───────────────────

class TestSpreadView:
    def test_envelope_shape_and_bar_keys(self, monkeypatch):
        _seed_bars(monkeypatch, 2)
        out = svc.spread("IC-IM")
        assert set(out) - {"cache_hit", "stale", "loading"} == VIEW_KEYS
        assert out["ok"] is True and out["pair"] == "IC-IM"
        assert [b["date"] for b in out["bars"]] == _recent_dates(2)
        for b in out["bars"]:
            assert set(b) == BAR_KEYS  # a_close/b_close/source 不出 REST 契约
        assert set(out["stats"]) == STATS_KEYS
        assert out["stats"]["n"] == 2 and out["stats"]["last"] == 101.0
        assert out["markers"] == []  # 恒定腿价 + 零波动 → 无封板/跳空（诚实空，非占位）

    def test_pair_normalized_fixed_order(self, monkeypatch):
        _seed_bars(monkeypatch, 1)
        assert svc.spread("im-ic")["pair"] == "IC-IM"
        assert svc.spread("IM_IC")["pair"] == "IC-IM"

    def test_invalid_pair_error_object(self):
        """非法 pair 是参数错误：`{ok: False, reason}` 原样返回，不进缓存（chain 先例）。"""
        out = svc.spread("IC-RB")
        assert out == {"ok": False, "reason": out["reason"]}
        assert "组合" in out["reason"]
        out = svc.spread("IC-IC")
        assert out["ok"] is False and "两腿相同" in out["reason"]

    def test_first_request_syncs_empty_db(self, monkeypatch):
        """库空 → 后台建库（全史口径）→ 信封带数据；无旧值时请求线程最多等 5s。"""
        state = {"synced": False}

        def fake_load(pair):
            return _bars([20240102]) if state["synced"] else []

        def fake_sync(pair, count=0, include_today=False):
            state["synced"] = True
            assert count == 0  # 首次建库 = 全史（count=0 由 sync 内部译成 _FULL_COUNT）
            return {"ok": True, "pair": pair, "added": [20240102], "skipped": 0,
                    "total": 1, "source": "tq", "backed_up": False, "bak": ""}

        monkeypatch.setattr(svc.futures_spread_store, "load_bars", fake_load)
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_dates",
                            lambda pair: {20240102})  # 建库即带腿原料 → 无回填
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_bars", lambda pair: [])
        monkeypatch.setattr(svc, "sync_pair_daily", fake_sync)
        out = svc.spread("IC-IM")
        assert out["ok"] is True and [b["date"] for b in out["bars"]] == [20240102]

    def test_first_sync_failure_error_envelope(self, monkeypatch):
        """建库三源全失败 → 空态 + error 短缓存（明确错误态，不静默吞成空表）。"""
        monkeypatch.setattr(svc.futures_spread_store, "load_bars", lambda pair: [])
        monkeypatch.setattr(svc, "sync_pair_daily",
                            lambda pair, count=0, include_today=False: {
                                "ok": False, "pair": pair, "reason": "三源均失败"})
        out = svc.spread("IC-IM")
        assert out["ok"] is True and out["bars"] == []
        assert "价差日K建库失败" in out["error"] and "三源均失败" in out["error"]

    def test_incremental_sync_when_behind_today(self, monkeypatch):
        """最后一日早于今天 → 增量同步（count=250 小额追赶，非全史）。"""
        bars = _bars([20240101, 20240102])
        monkeypatch.setattr(svc.futures_spread_store, "load_bars", lambda pair: list(bars))
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_dates",
                            lambda pair: {int(b["date"]) for b in bars})
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_bars", lambda pair: [])
        calls = []

        def fake_sync(pair, count=0, include_today=False):
            calls.append(count)
            bars.append(_bars([20240103])[0])
            return {"ok": True, "pair": pair, "added": [20240103], "skipped": 0,
                    "total": 3, "source": "tq", "backed_up": False, "bak": ""}

        monkeypatch.setattr(svc, "sync_pair_daily", fake_sync)
        out = svc.spread("IC-IM")
        assert calls == [svc._DEFAULT_COUNT]  # 增量口径：默认 250 根
        assert [b["date"] for b in out["bars"]] == [20240101, 20240102, 20240103]

    def test_incremental_sync_failure_keeps_old_bars(self, monkeypatch):
        """增量同步失败不致命：旧数据照常出（诚实降级，不抛错）。"""
        bars = _bars([20240101, 20240102])
        monkeypatch.setattr(svc.futures_spread_store, "load_bars", lambda pair: list(bars))
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_dates",
                            lambda pair: {int(b["date"]) for b in bars})
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_bars", lambda pair: [])
        monkeypatch.setattr(svc, "sync_pair_daily",
                            lambda pair, count=0, include_today=False: {
                                "ok": False, "pair": pair, "reason": "三源均失败"})
        out = svc.spread("IC-IM")
        assert out["ok"] is True and len(out["bars"]) == 2 and "error" not in out

    def test_cache_hit_on_second_call(self, monkeypatch):
        _seed_bars(monkeypatch, 2)
        first = svc.spread("IC-IM")
        assert first["cache_hit"] is False
        second = svc.spread("IC-IM")
        strip = lambda d: {k: v for k, v in d.items() if k != "cache_hit"}
        assert second["cache_hit"] is True and strip(second) == strip(first)

    def test_same_pair_different_case_shares_cache(self, monkeypatch):
        """归一化在缓存键之前：`im-ic` 与 `IC-IM` 是同一条目（不双份取数）。"""
        _seed_bars(monkeypatch, 1)
        assert svc.spread("im-ic")["cache_hit"] is False
        assert svc.spread("IC-IM")["cache_hit"] is True


# ── build_view 派发（四处同步之另外两处的联动入口）────────────────────────────

class TestBuildView:
    def test_dispatch_spread(self, monkeypatch):
        _seed_bars(monkeypatch, 1)
        out = svc.build_view("spread", pair="IC-IM")
        assert out["pair"] == "IC-IM" and out["ok"] is True

    def test_dispatch_normalizes_view_name(self, monkeypatch):
        _seed_bars(monkeypatch, 1)
        assert svc.build_view(" Spread ", pair="ic-im")["pair"] == "IC-IM"

    def test_unknown_view_raises(self):
        with pytest.raises(ValueError, match="不支持的 view"):
            svc.build_view("nope")

    def test_supported_views_all_dispatchable(self, monkeypatch):
        """SUPPORTED_VIEWS 元组与 build_view 派发必须一一对应（漏改即红）。"""
        _seed_bars(monkeypatch, 1)
        for view in svc.SUPPORTED_VIEWS:
            assert svc.build_view(view)["ok"] is True


# ── SPREAD-05：markers 透出 + 腿级原料回填 ────────────────────────────────────

class TestMarkersInView:
    """视图 markers 面：跳空/封板从腿级原料纯函数产出，缺料诚实缺省。"""

    def _seed_with_legs(self, monkeypatch, n=3, leg_close_a=None, closes=None):
        dates = _recent_dates(n)
        bars = []
        for i, d in enumerate(dates):
            c = closes[i] if closes else 101.0
            bars.append({"date": d, "open": 100.0, "high": 110.0, "low": 90.0,
                         "close": c, "a_close": 100.0, "b_close": 60.0,
                         "source": "tq"})
        a_c = leg_close_a if leg_close_a is not None else [100.0] * n
        legs = [{"date": d, "a_high": a_c[i], "a_low": a_c[i], "a_close": a_c[i],
                 "b_high": 60.0, "b_low": 60.0, "b_close": 60.0}
                for i, d in enumerate(dates)]
        monkeypatch.setattr(svc.futures_spread_store, "load_bars", lambda pair: bars)
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_dates",
                            lambda pair: set(dates))
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_bars",
                            lambda pair: legs)

        def _forbidden(*args, **kwargs):
            raise AssertionError("腿原料全覆盖时不应触发同步")

        monkeypatch.setattr(svc, "sync_pair_daily", _forbidden)
        return dates, legs

    def test_limit_marker_surfaced(self, monkeypatch):
        """A 腿末日涨停（收=高、涨幅 ≥9%）→ 视图 markers 透出封板标记。"""
        n = 3
        a_c = [100.0, 100.0, 110.0]
        dates, _legs = self._seed_with_legs(monkeypatch, n=n, leg_close_a=a_c)
        out = svc.spread("IC-IM")
        limits = [m for m in out["markers"] if m["type"] == "limit"]
        assert len(limits) == 1
        assert limits[0]["side"] == "up"
        assert limits[0]["date"] == dates[-1]

    def test_markers_equal_pure_function_output(self, monkeypatch):
        """视图 markers 与 build_markers 纯函数输出逐字段一致（透出面单锁）。"""
        n = 40
        closes = [101.0 + (1.0 if i % 2 else -1.0) for i in range(n)]
        _dates, legs = self._seed_with_legs(monkeypatch, n=n, closes=closes)
        out = svc.spread("IC-IM")
        expected = svc.build_markers(out["bars"],
                                     {int(r["date"]): r for r in legs})
        assert out["markers"] == expected

    def test_missing_legs_no_backfill_after_flag(self, monkeypatch):
        """腿原料缺位：触发一次全史同步回填后不再重试（进程内一次性标记）。"""
        dates = _recent_dates(3)
        bars = _bars(dates)
        monkeypatch.setattr(svc.futures_spread_store, "load_bars", lambda pair: list(bars))
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_dates", lambda pair: set())
        monkeypatch.setattr(svc.futures_spread_store, "load_leg_bars", lambda pair: [])
        calls = []

        def fake_sync(pair, count=0, include_today=False):
            calls.append(count)
            return {"ok": True, "pair": pair, "added": [], "skipped": 0,
                    "total": 3, "source": "tq", "backed_up": False, "bak": ""}

        monkeypatch.setattr(svc, "sync_pair_daily", fake_sync)
        first = svc.spread("IC-IM")
        stale_cache.invalidate(svc.cache_key("spread", pair="IC-IM"))
        second = svc.spread("IC-IM")
        assert len(calls) == 1 and calls[0] == 0  # 全史回填一次（count=0）
        assert first["markers"] == [] and second["markers"] == []  # 无料 → 诚实无封板

    def test_backfill_not_triggered_when_legs_cover(self, monkeypatch):
        """腿原料已全覆盖 → 不触发任何同步（打桩即断言）。"""
        self._seed_with_legs(monkeypatch, n=3)
        out = svc.spread("IC-IM")
        assert out["ok"] is True
