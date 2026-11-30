"""缓存层「过期旧值可读」原语测试（FUTB-00，2026-11-30）。

背景：TradeX 看板 2026-11-27 的 30 秒超时修复依赖「过期先返旧值 + 后台刷新」，
该语义在 hub 缓存层此前无落点（`get` 过期即删、`get_or_set` 同步阻塞）。
本票只补读取原语，不改 `get` / `get_or_set` 对外语义。

锁定的行为：
1. 条目存在且已过期 → get_stale 返回上次有效值；get 仍返回 None
2. 条目不存在 / 已被 invalidate → 两种读取均返回空（防失效后读到脏旧值）
3. 过期条目不再由 get 立即删除，改由 cleanup 与 LRU 淘汰回收
4. 旁路读不提升 LRU 顺序（避免旧值挤掉有效条目），不计入 hit/miss
5. 文件层不提供 stale 读取；None 不缓存（失败不冻结）
"""

import time

import pytest

from tradex.utils.cache import TTLCache, TwoLevelCache


@pytest.fixture()
def c(tmp_path):
    return TwoLevelCache(cache_dir=str(tmp_path / "c"), file_enabled=False)


class TestTTLCacheStaleRead:
    """内存层原语：过期可读、失效即空、cleanup 回收、LRU 不被旁路读影响。"""

    def test_stale_read_returns_last_value_when_expired(self):
        """刚过期：get_stale 返回旧值，get 仍返回 None（对外语义不变）。"""
        m = TTLCache()
        m.set("k", {"v": 1}, ttl=0)
        time.sleep(0.01)

        assert m.get("k") is None
        assert m.get_stale("k") == {"v": 1}

    def test_stale_read_returns_live_value_before_expiry(self):
        """未过期：两种读取都返回当前值，get_stale 不因「非过期」而返回空。"""
        m = TTLCache()
        m.set("k", "v", ttl=60)

        assert m.get("k") == "v"
        assert m.get_stale("k") == "v"

    def test_stale_read_none_for_missing_key(self):
        """条目不存在 → 空。"""
        m = TTLCache()
        assert m.get_stale("never-written") is None

    def test_stale_read_none_after_invalidate(self):
        """显式失效后，新旧两种读取都返回空（防「失效后读到脏旧值」）。"""
        m = TTLCache()
        m.set("k", "v", ttl=0)
        time.sleep(0.01)
        m.invalidate("k")

        assert m.get("k") is None
        assert m.get_stale("k") is None

    def test_stale_read_none_after_cleanup(self):
        """cleanup 回收过期条目后，旧值不可再读。"""
        m = TTLCache()
        m.set("k", "v", ttl=0)
        time.sleep(0.01)

        assert m.cleanup() == 1
        assert m.get_stale("k") is None

    def test_expired_entry_kept_until_cleanup(self):
        """过期条目不再被 get 立即删除：size 口径不变（含可能过期条目）。"""
        m = TTLCache()
        m.set("k", "v", ttl=0)
        time.sleep(0.01)

        assert m.get("k") is None
        assert m.size == 1
        assert m.cleanup() == 1
        assert m.size == 0

    def test_expired_entry_reclaimed_by_lru(self):
        """过期条目由 LRU 淘汰兜底回收，不会无限堆积。"""
        m = TTLCache(max_size=2)
        m.set("a", 1, ttl=0)
        time.sleep(0.01)
        m.set("b", 2, ttl=60)
        m.set("c", 3, ttl=60)  # 超限，淘汰最旧（a）

        assert m.get_stale("a") is None
        assert m.get_stale("b") == 2
        assert m.get_stale("c") == 3

    def test_stale_read_does_not_promote_lru(self):
        """旁路读不改变 LRU 顺序：读旧值不能让它逃过下一次淘汰。"""
        m = TTLCache(max_size=2)
        m.set("a", 1, ttl=0)
        time.sleep(0.01)
        m.set("b", 2, ttl=60)

        assert m.get_stale("a") == 1  # 旁路读，不应 move_to_end
        m.set("c", 3, ttl=60)  # 淘汰仍是最旧的 a

        assert m.get_stale("a") is None
        assert m.get_stale("b") == 2
        assert m.get_stale("c") == 3

    def test_stale_read_not_counted_in_hit_rate(self):
        """旁路读不计入 hit/miss，命中率口径保持只反映 get。"""
        m = TTLCache()
        m.set("k", "v", ttl=60)
        m.get("k")

        before = m.stats
        m.get_stale("k")
        after = m.stats

        assert after["hits"] == before["hits"]
        assert after["misses"] == before["misses"]


class TestTwoLevelCacheStaleRead:
    """外观层：内存层旁路读，文件层不参与。"""

    def test_stale_read_returns_expired_memory_value(self, c):
        c.set("k", {"v": 1}, ttl=0)
        time.sleep(0.01)

        assert c.get("k") is None
        assert c.get_stale("k") == {"v": 1}

    def test_stale_read_none_after_invalidate(self, c):
        c.set("k", "v", ttl=0)
        time.sleep(0.01)
        c.invalidate("k")

        assert c.get("k") is None
        assert c.get_stale("k") is None

    def test_stale_read_does_not_touch_file_layer(self, tmp_path):
        """文件层无 stale 语义：内存层清空后（等价进程重启）旧值不可读。"""
        c = TwoLevelCache(cache_dir=str(tmp_path / "c"), file_enabled=True)
        c.set("k", {"v": 1}, ttl=7200)  # >=1h 同时落文件
        c._memory.clear()

        assert c.get_stale("k") is None  # stale 只认内存层，且不回填
        assert c.get("k") == {"v": 1}  # get 仍可经文件层回填

    def test_none_result_not_stale_cached(self, c):
        """None 不缓存（失败不冻结）：factory 返回 None 时旧值也不存在。"""
        calls = []

        def factory():
            calls.append(1)
            return None

        assert c.get_or_set("k", factory, ttl=60) is None
        assert c.get_or_set("k", factory, ttl=60) is None
        assert len(calls) == 2
        assert c.get_stale("k") is None

    def test_get_or_set_still_recomputes_after_expiry(self, c):
        """get_or_set 行为不变：过期后重算，不读旧值。"""
        calls = []

        def factory():
            calls.append(1)
            return {"n": len(calls)}

        assert c.get_or_set("k", factory, ttl=0) == {"n": 1}
        assert c.get_or_set("k", factory, ttl=0) == {"n": 2}
        assert len(calls) == 2
