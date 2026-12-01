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
              "ma20", "ma60", "ma250", "p20", "p80", "pct_now", "rolling"}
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
    stale_cache.wait_idle(timeout=2.0)
    yield
    stale_cache.wait_idle(timeout=2.0)
    svc.clear_cache()


def _seed_bars(monkeypatch, n=2):
    """库里有「截至今天」数据的场景：load_bars 直返，同步永不触发（打桩即断言）。"""
    dates = _recent_dates(n)
    monkeypatch.setattr(svc.futures_spread_store, "load_bars",
                        lambda pair: _bars(dates))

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
        assert out["markers"] == []  # SPREAD-05 占位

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
