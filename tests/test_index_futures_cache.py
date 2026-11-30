"""FUTBASIS · FUTB-03：缓存与后台刷新语义 + 启动预热。

对齐来源：TradeX 看板 `tradex_app/modules/futures_basis.py`（2026-11-27 30 秒超时
修复的成果）——`_cache_ttl` / `_cached_or_warm` / `_refresh_worker` / `_start_refresh`
/ `REFRESH_STALE_SEC` 五处语义原样下沉到 hub 缓存层。

锁定的行为（对应工单七条验收）：
1. 三档 TTL：完整 60s / 残缺 15s / 空 5s，经 `get_or_set` 的 store 回调表达
2. 过期先返旧值：上游挂住时请求线程 100ms 内返回旧值（`stale: True`）
3. 单飞：同一 key 并发 10 请求只触发 1 次取数
4. 刷新失败不覆盖旧值（`None` 不缓存）；无旧值时落 5s 错误信封（与看板同形）
5. 无旧值最多等 5s，超时返空态 + 后台继续拉（`loading: True`）
6. 网关启动预热非阻塞、可跳过、测试环境零取数
7. 信封标注 `cache_hit` / `stale` / `loading` + `cached_at`（数据时间戳）

时间断言不真 sleep：上游「挂住」一律用 `threading.Event` 表达；每个用例收尾
排空后台刷新线程（`stale_cache.wait_idle`），避免 monkeypatch 撤销后线程打到真网。
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradex.data_sources import cffex_fetchers as cffex
from tradex.data_sources import eltdx_fetchers
from tradex.service import index_futures_service as svc
from tradex.utils import stale_cache, warmup
from tradex.utils.cache import cache

CN = ZoneInfo("Asia/Shanghai")

# 2026-11-30 收盘黄金样本（64 号交接文档 §1.4）——本票只关缓存语义，
# 数值正确性由 test_index_futures_basis.py 锁；此处取同一组数避免第二套真值。
FUT = {"IFL0": 4082.6, "IHL0": 2825.8, "ICL0": 6517.6, "IML0": 6238.8}
IDX = {"sh000300": 4114.32, "sh000016": 2850.91, "sh000905": 6572.73, "sh000852": 6265.01}


# ════════════════════════════════════════════════════════════════
# 夹具：缓存隔离 + 离线取数
# ════════════════════════════════════════════════════════════════

@pytest.fixture()
def gold(monkeypatch):
    """离线取数：四品种报价 + 四指数现价 + 冻结的行情时钟。"""
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 11, 30, 15, 0, 5, tzinfo=CN))

    def _fut(code: str, market: int = svc.CFFEX_MARKET):
        return {"price": FUT[code], "prev_close": FUT[code] - 10.0, "oi": 100}

    def _idx(code: str):
        return pd.DataFrame([{"最新价": IDX[code]}])

    monkeypatch.setattr(cffex, "fetch_futures_quote", _fut)
    monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote", _idx)


def _ttl_left(key: str) -> float:
    """条目剩余 TTL（直读内存层元数据）：TTL 档位本身是验收项，只能看 expires_at。"""
    with cache._memory._lock:
        _value, expires_at = cache._memory._store[key]
    return expires_at - time.time()


def _seed_stale_snapshot() -> dict:
    """落一条**已过期**的完整快照（ttl=0 立即过期）：模拟「有旧值、需后台刷新」。"""
    value = {
        "items": [{"id": p["id"], "name": p["name"]} for p in svc.PRODUCTS],
        "count": len(svc.PRODUCTS),
        "cached_at": "14:00:00",
    }
    cache.get_or_set(svc.cache_key("snapshot"), lambda: value, ttl=0)
    return value


# ════════════════════════════════════════════════════════════════
# 1. 三档 TTL（看板 _cache_ttl 同款）
# ════════════════════════════════════════════════════════════════

class TestThreeTierTtl:
    def test_snapshot_full_is_60(self):
        assert svc.ttl_policy("snapshot", {"items": [{}] * 4, "count": 4}) == (True, 60)

    def test_snapshot_partial_is_15(self):
        """缺品种 → 15s：上游短暂抖动不能把「缺一个品种」锁死 60 秒。"""
        assert svc.ttl_policy("snapshot", {"items": [{}] * 3, "count": 3}) == (True, 15)

    def test_snapshot_empty_is_5(self):
        assert svc.ttl_policy("snapshot", {"items": [], "count": 0}) == (True, 5)

    def test_trend_full_is_60_empty_is_5(self):
        assert svc.ttl_policy("trend", {"days": 20, "series": [{"t": 20261130}]}) == (True, 60)
        assert svc.ttl_policy("trend", {"days": 20, "series": []}) == (True, 5)

    def test_chain_full_is_60_empty_is_5(self):
        assert svc.ttl_policy("chain", {"ok": True, "rows": [{"code": "IC2612"}]}) == (True, 60)
        assert svc.ttl_policy("chain", {"ok": True, "rows": []}) == (True, 5)

    def test_constants_match_dashboard(self):
        """常量归属与取值（看板 futures_basis 2026-11-27 口径）。"""
        assert (
            stale_cache.TTL_FULL_SEC,
            stale_cache.TTL_PARTIAL_SEC,
            stale_cache.TTL_EMPTY_SEC,
        ) == (60, 15, 5)
        assert stale_cache.REFRESH_STALE_SEC == 45.0
        assert stale_cache.FIRST_WAIT_SEC == 5.0


# ════════════════════════════════════════════════════════════════
# 2. 缓存落地：命中语义 + TTL 真的生效（写路径只走 get_or_set）
# ════════════════════════════════════════════════════════════════

class TestCacheLanding:
    def test_first_call_builds_second_call_hits(self, gold):
        first = svc.snapshot()
        assert first["cache_hit"] is False
        assert first["count"] == 4

        second = svc.snapshot()
        assert second["cache_hit"] is True
        assert second["count"] == 4

    def test_full_snapshot_entry_lives_60s(self, gold):
        svc.snapshot()
        assert 58.0 < _ttl_left(svc.cache_key("snapshot")) <= 60.0

    def test_empty_result_lives_5s(self, gold, monkeypatch):
        """空结果短缓存：页面/复盘 5 秒后能自愈，不被空态锁死。"""
        monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote", lambda code: None)
        assert svc.snapshot()["count"] == 0
        assert 3.0 < _ttl_left(svc.cache_key("snapshot")) <= 5.0

    def test_partial_result_lives_15s(self, gold, monkeypatch):
        inner = eltdx_fetchers.fetch_realtime_quote
        monkeypatch.setattr(
            eltdx_fetchers,
            "fetch_realtime_quote",
            lambda code: None if code == "sh000016" else inner(code),
        )
        assert svc.snapshot()["count"] == 3
        assert 13.0 < _ttl_left(svc.cache_key("snapshot")) <= 15.0

    def test_cached_at_is_data_timestamp(self, gold):
        """cached_at 是构建时刻（数据时间戳）；命中不刷新它。"""
        assert svc.snapshot()["cached_at"] == "15:00:05"
        assert svc.snapshot()["cached_at"] == "15:00:05"


# ════════════════════════════════════════════════════════════════
# 3. 过期先返旧值（请求线程绝不等上游）
# ════════════════════════════════════════════════════════════════

class TestStaleWhileRevalidate:
    def test_stale_returns_within_100ms_while_upstream_hangs(self, gold):
        """上游挂住 → 请求线程 100ms 内拿到旧值 + 后台刷新已起飞。"""
        _seed_stale_snapshot()
        release = threading.Event()
        entered = threading.Event()

        def _hang(code: str, market: int = svc.CFFEX_MARKET):
            entered.set()
            release.wait(10)
            return {"price": FUT[code], "prev_close": 1.0, "oi": 1}

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(cffex, "fetch_futures_quote", _hang)
        try:
            t0 = time.monotonic()
            out = svc.snapshot()
            elapsed = time.monotonic() - t0

            assert elapsed < 0.1, f"请求线程等了 {elapsed:.3f}s（应 < 100ms）"
            assert out["stale"] is True
            assert out["cache_hit"] is False
            assert out["count"] == 4  # 旧值原样返回
            assert out["cached_at"] == "14:00:00"
            assert entered.wait(2.0), "后台刷新线程未起飞"
        finally:
            release.set()
            stale_cache.wait_idle(5.0)
            monkeypatch.undo()

    def test_stale_marker_not_written_back_to_cache(self, gold):
        """旧值上的 stale 标记只加在返回副本，不回写缓存条目。"""
        seeded = _seed_stale_snapshot()
        svc.snapshot()
        stale_cache.wait_idle(5.0)

        assert "stale" not in seeded
        assert "stale" not in (cache.get_stale(svc.cache_key("snapshot")) or {})


# ════════════════════════════════════════════════════════════════
# 4. 单飞（同一 key 只允许一个刷新线程）
# ════════════════════════════════════════════════════════════════

class TestSingleFlight:
    def test_ten_concurrent_cold_requests_trigger_one_fetch(self, monkeypatch):
        """并发 10 请求（无旧值）→ 只取数一轮四品种。"""
        calls: list[str] = []
        lock = threading.Lock()

        def _slow(code: str, market: int = svc.CFFEX_MARKET):
            with lock:
                calls.append(code)
            time.sleep(0.2)  # 制造并发窗口（不是等上游，是让 10 个请求真的撞车）
            return {"price": FUT[code], "prev_close": 1.0, "oi": 1}

        monkeypatch.setattr(cffex, "fetch_futures_quote", _slow)
        monkeypatch.setattr(
            eltdx_fetchers,
            "fetch_realtime_quote",
            lambda code: pd.DataFrame([{"最新价": IDX[code]}]),
        )

        barrier = threading.Barrier(10)
        results: list[dict] = []

        def _call():
            barrier.wait(5)
            results.append(svc.snapshot())

        threads = [threading.Thread(target=_call) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)

        assert len(results) == 10
        assert all(r["count"] == 4 for r in results)
        assert sorted(calls) == sorted(FUT), f"取数被触发了 {len(calls)} 次（应为一轮 4 次）"

    def test_repeated_stale_calls_reuse_single_refresh_thread(self, monkeypatch):
        """刷新在飞时重复请求只返旧值，不起第二个线程（REFRESH_STALE_SEC 之前）。"""
        _seed_stale_snapshot()
        starts: list[int] = []
        gate = threading.Event()

        def _slow_build():
            starts.append(1)
            gate.wait(10)
            return {"items": [], "count": 0, "cached_at": ""}

        monkeypatch.setattr(svc, "build_snapshot", _slow_build)
        try:
            for _ in range(5):
                assert svc.snapshot()["stale"] is True
            assert len(starts) == 1
        finally:
            gate.set()
            stale_cache.wait_idle(5.0)

    def test_clear_cache_does_not_break_single_flight(self, monkeypatch):
        """清值不打断在飞刷新：不许借「清缓存」再造第二个并发取数。"""
        _seed_stale_snapshot()
        starts: list[int] = []
        gate = threading.Event()
        empty = {"items": [], "count": 0, "cached_at": ""}

        def _slow_build():
            starts.append(1)
            gate.wait(10)
            return dict(empty)

        monkeypatch.setattr(svc, "build_snapshot", _slow_build)
        try:
            assert svc.snapshot()["stale"] is True  # 刷新已起飞
            svc.clear_cache()  # 只清值，线程仍在飞
            out = stale_cache.get_or_refresh(
                svc.cache_key("snapshot"),
                svc.build_snapshot,
                empty,
                policy=lambda value: svc.ttl_policy("snapshot", value),
                wait_sec=0.05,
            )
            assert out["loading"] is True
            assert len(starts) == 1, "清缓存后另起了刷新线程（单飞被破坏）"
        finally:
            gate.set()
            stale_cache.wait_idle(5.0)


# ════════════════════════════════════════════════════════════════
# 5. 刷新失败：不覆盖旧值；无旧值 → 5s 错误信封（看板同形）
# ════════════════════════════════════════════════════════════════

class TestRefreshFailure:
    def test_failure_keeps_old_value(self, monkeypatch):
        seeded = _seed_stale_snapshot()

        def _boom(code: str, market: int = svc.CFFEX_MARKET):
            raise RuntimeError("7727 down")

        monkeypatch.setattr(cffex, "fetch_futures_quote", _boom)
        out = svc.snapshot()
        assert out["stale"] is True and out["count"] == 4  # 先返旧值

        assert stale_cache.wait_idle(5.0) is True
        kept = cache.get_stale(svc.cache_key("snapshot"))
        assert kept == seeded, "刷新失败改写了旧值（None 不缓存语义被破坏）"
        assert "error" not in kept

    def test_failure_without_old_value_returns_error_envelope(self, monkeypatch):
        """无旧值 + 刷新失败 → 空态 + error（看板 {**empty, 'error'} 同形），短缓存 5s。"""

        def _boom(code: str, market: int = svc.CFFEX_MARKET):
            raise RuntimeError("7727 down")

        monkeypatch.setattr(cffex, "fetch_futures_quote", _boom)
        out = svc.snapshot()

        assert out["count"] == 0 and out["items"] == []
        assert "7727 down" in out["error"]
        assert "loading" not in out  # 失败已定论，不装成「还在加载」
        assert stale_cache.wait_idle(5.0) is True
        assert "error" in (cache.get_stale(svc.cache_key("snapshot")) or {})
        assert 0.0 < _ttl_left(svc.cache_key("snapshot")) <= 5.0

    def test_error_envelope_is_not_reported_as_hit(self, monkeypatch):
        """失败信封虽在缓存里，5s 内也不得标成有效命中（cache_hit 不谎报）。"""

        def _boom(code: str, market: int = svc.CFFEX_MARKET):
            raise RuntimeError("7727 down")

        monkeypatch.setattr(cffex, "fetch_futures_quote", _boom)
        first = svc.snapshot()
        assert "7727 down" in first["error"] and first["cache_hit"] is False

        second = svc.snapshot()  # 5s 内读到同一失败信封
        assert "7727 down" in second["error"]
        assert second["cache_hit"] is False, "失败信封被当成有效命中"

    def test_chain_failure_returns_dashboard_shaped_envelope(self, monkeypatch):
        """chain 部分失败 → 空链 + error 字段（FUTB-02 遗留：最终信封定义）。"""

        def _boom(code: str, market: int = svc.CFFEX_MARKET):
            raise RuntimeError("7727 down")

        monkeypatch.setattr(cffex, "fetch_futures_quote", _boom)
        out = svc.chain_detail("IC")

        assert out["ok"] is True
        assert out["id"] == "IC" and out["name"] == "中证500"
        assert out["idx_price"] is None and out["rows"] == []
        assert out["percentiles"] == {
            "n": 0, "p10": None, "p25": None, "p50": None, "p75": None, "p90": None,
        }
        assert "7727 down" in out["error"]


# ════════════════════════════════════════════════════════════════
# 6. 无旧值：最多等 FIRST_WAIT_SEC，超时返空态 + 后台继续拉
# ════════════════════════════════════════════════════════════════

class TestColdPathWaitBudget:
    def test_timeout_returns_loading_and_background_finishes(self):
        gate = threading.Event()
        key = "futb03:test:cold"
        built: list[int] = []

        def _factory():
            built.append(1)
            gate.wait(10)
            return {"value": 42}

        try:
            out = stale_cache.get_or_refresh(
                key, _factory, {"value": 0},
                policy=lambda v: (True, stale_cache.TTL_FULL_SEC),
                wait_sec=0.05,
            )
            assert out["loading"] is True
            assert out["value"] == 0
            assert out["cache_hit"] is False
        finally:
            gate.set()

        assert stale_cache.wait_idle(5.0) is True
        assert built == [1]
        assert cache.get(key) == {"value": 42}, "超时后后台应继续拉并补齐缓存"

    def test_cold_success_returns_real_data_not_loading(self, gold):
        out = svc.snapshot()
        assert out["count"] == 4
        assert "loading" not in out and "stale" not in out


# ════════════════════════════════════════════════════════════════
# 7. 网关启动预热（非阻塞 / 可跳过 / 测试环境零取数）
# ════════════════════════════════════════════════════════════════

def _enter_lifespan_once() -> None:
    """只跑 hub 自己的 lifespan 钩子（不进 FastMCP session manager，见 test_http_server 注）。"""
    from tradex.server import _server_lifespan

    async def _run():
        async with _server_lifespan(None):
            pass

    asyncio.run(_run())


class TestStartupWarmup:
    def test_skipped_in_pytest_env(self):
        assert warmup.should_skip() is True

    def test_env_switch_disables_warmup(self, monkeypatch):
        monkeypatch.setenv("TRADEX_WARMUP", "0")
        assert warmup.should_skip() is True

    def test_start_returns_immediately_and_warms_in_background(self, monkeypatch):
        called = threading.Event()
        monkeypatch.setattr(warmup, "should_skip", lambda: False)
        monkeypatch.setattr(warmup, "_warm_snapshot", lambda: called.set())

        t0 = time.monotonic()
        assert warmup.start_background_warmup() is True
        elapsed = time.monotonic() - t0

        assert elapsed < 0.1, f"预热阻塞了 {elapsed:.3f}s（lifespan 必须立即返回）"
        assert called.wait(2.0) is True

    def test_lifespan_hook_calls_warmup(self, monkeypatch):
        started: list[int] = []
        monkeypatch.setattr(
            warmup, "start_background_warmup", lambda: started.append(1) or True
        )
        _enter_lifespan_once()
        assert started == [1]

    def test_lifespan_does_not_touch_network_in_test_env(self, monkeypatch):
        """测试环境（pytest）进 lifespan 不得触发任何取数——否则全量门变慢/挂住。"""
        calls: list[tuple] = []

        def _boom(*args, **kwargs):
            calls.append(args)
            raise AssertionError("测试环境不得取数")

        monkeypatch.setattr(cffex, "fetch_futures_quote", _boom)
        monkeypatch.setattr(eltdx_fetchers, "fetch_realtime_quote", _boom)

        _enter_lifespan_once()
        time.sleep(0.05)  # 给可能的野线程一点机会（有的话这里是最后一次抓它）
        assert calls == []

    def test_warmup_does_not_block_and_fills_cache(self, monkeypatch):
        """预热跑完 → 首次调用直接命中（复盘首调即有数）。"""
        built = threading.Event()

        def _slow_build():
            built.set()
            return {"items": [{}] * 4, "count": 4, "cached_at": "20:00:00"}

        monkeypatch.setattr(svc, "build_snapshot", _slow_build)
        svc.warm_snapshot()

        assert built.wait(2.0) is True
        assert stale_cache.wait_idle(5.0) is True
        assert svc.snapshot()["cache_hit"] is True


# ════════════════════════════════════════════════════════════════
# 8. 信封与 key 覆盖
# ════════════════════════════════════════════════════════════════

class TestEnvelopeAndKeys:
    def test_hit_envelope_has_no_stale_or_loading(self, gold):
        svc.snapshot()
        out = svc.snapshot()
        assert out["cache_hit"] is True
        assert "stale" not in out and "loading" not in out

    def test_unknown_product_bypasses_cache(self):
        """未知品种是参数错，不进缓存（也不占 key）。"""
        assert svc.chain_detail("XX") == {"ok": False, "reason": "未知品种 XX"}
        assert cache.get_stale(svc.cache_key("chain", product="XX")) is None

    def test_cache_keys_cover_four_views(self):
        """四视图各一键：snapshot / trend:20|60 / chain:<product> / intraday:<交易日>。

        FUTB-03 时本用例锁的是「intraday 不在覆盖范围」；FUTB-04 扩视图后同步
        改成四视图断言（是**边界锁随票推进**，不是回归失败）。
        """
        assert svc.cache_key("snapshot") == "index_futures:snapshot"
        assert svc.cache_key("trend", days=20) == "index_futures:trend:20"
        assert svc.cache_key("trend", days=60) == "index_futures:trend:60"
        assert svc.cache_key("trend", days=7) == "index_futures:trend:20"
        assert svc.cache_key("chain", product="ic") == "index_futures:chain:IC"
        assert svc.cache_key("intraday", day="20261130") == "index_futures:intraday:20261130"


# ════════════════════════════════════════════════════════════════
# 9. 过期条目回收（FUTB-00 遗留：生产代码无 cleanup 调度）
# ════════════════════════════════════════════════════════════════

class TestCleanupScheduling:
    def test_cleanup_throttled_to_interval(self, monkeypatch):
        calls: list[int] = []
        monkeypatch.setattr(stale_cache, "_last_cleanup", 0.0)
        monkeypatch.setattr(stale_cache.cache, "cleanup", lambda: calls.append(1) or 0)

        stale_cache._maybe_cleanup(now=10_000.0)
        stale_cache._maybe_cleanup(now=10_030.0)
        assert len(calls) == 1, "同一节流窗口内重复 cleanup"

        stale_cache._maybe_cleanup(now=10_061.0)
        assert len(calls) == 2

    def test_expired_entries_reclaimed_by_refresh_worker(self, monkeypatch):
        key = "futb03:test:cleanup"
        cache.get_or_set(key, lambda: {"v": 1}, ttl=0)
        assert cache.get_stale(key) == {"v": 1}

        monkeypatch.setattr(stale_cache, "_last_cleanup", 0.0)
        stale_cache._maybe_cleanup()
        assert cache.get_stale(key) is None
