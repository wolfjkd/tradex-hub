"""
TTL-based two-level cache for AKShare data.

Caching strategy:
- Realtime quotes: 30 seconds (memory only)
- Daily price data: 5 minutes (memory only)
- Financial statements: 24 hours (memory + file)
- Company info: 24 hours (memory + file)
- Macro data: 7 days (memory + file)

Two-level cache:
- Level 1: In-memory LRU with TTL (fast, volatile)
- Level 2: File-based JSON cache (persistent across restarts)

Thread-safe with threading.Lock and configurable max_size LRU eviction.

Stale reads (FUTB-00): expired memory entries stay readable via ``get_stale()``
until ``cleanup()`` or LRU eviction reclaims them; ``get()`` still returns None
for expired entries (its contract is unchanged).
"""

import hashlib
import json
import logging
import time
import threading
from pathlib import Path
from typing import Any
from collections import OrderedDict

logger = logging.getLogger(__name__)

# Default TTL values in seconds
TTL_REALTIME = 30         # Real-time quotes
TTL_DAILY = 300           # 5 minutes for daily price
TTL_FINANCIAL = 86400     # 24 hours for financial data
TTL_COMPANY = 86400       # 24 hours for company info
TTL_MACRO = 604800        # 7 days for macro data

# TTL 阈值：超过此值的数据同时写入文件缓存
FILE_CACHE_TTL_THRESHOLD = 3600  # 1 hour


class TTLCache:
    """Thread-safe TTL cache backed by OrderedDict with LRU eviction.

    Args:
        max_size: Maximum number of entries. Oldest entries evicted when exceeded.
                  0 means unlimited (default: 5000).
    """

    def __init__(self, max_size: int = 5000):
        self._store: OrderedDict[str, tuple[Any, float]] = OrderedDict()
        self._max_size = max_size
        self._lock = threading.Lock()
        self._hit_count: int = 0
        self._miss_count: int = 0

    def get(self, key: str) -> Any | None:
        """Get a cached value if it exists and hasn't expired.

        过期条目**不在此处删除**（FUTB-00，2026-11-30）：保留上次有效值供
        `get_stale` 读取，回收交给 `cleanup` 与 LRU 淘汰。
        """
        with self._lock:
            entry = self._store.get(key)
            if entry is not None:
                value, expires_at = entry
                if time.time() < expires_at:
                    # Move to end (most recently used)
                    self._store.move_to_end(key)
                    self._hit_count += 1
                    return value
            self._miss_count += 1
        return None

    def get_stale(self, key: str) -> Any | None:
        """读取条目上次有效值，**不判过期**（「过期旧值可读」原语，FUTB-00）。

        与 `get` 的分工：`get` 只返回新鲜值；本方法在条目已过期时仍返回旧值，
        供「过期先返旧值 + 后台刷新」链路使用（FUTB-03）。

        旁路读语义：不提升 LRU 顺序（避免旧值挤掉有效条目）、不计入 hit/miss
        （命中率口径保持只反映 `get`）。

        Returns:
            条目上次写入的值；条目不存在、已被 `invalidate` 或已被 `cleanup` /
            LRU 淘汰移除时返回 None。
        """
        with self._lock:
            entry = self._store.get(key)
            return None if entry is None else entry[0]

    def set(self, key: str, value: Any, ttl: int = TTL_DAILY) -> None:
        """Store a value with a TTL in seconds."""
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (value, time.time() + ttl)
            # LRU eviction
            while self._max_size > 0 and len(self._store) > self._max_size:
                self._store.popitem(last=False)

    def invalidate(self, key: str) -> None:
        """Remove a specific cached entry."""
        with self._lock:
            self._store.pop(key, None)

    def clear(self) -> None:
        """Clear all cached entries."""
        with self._lock:
            self._store.clear()
            self._hit_count = 0
            self._miss_count = 0

    def cleanup(self) -> int:
        """Remove all expired entries. Returns number of entries removed."""
        now = time.time()
        with self._lock:
            expired = [k for k, (_, exp) in self._store.items() if now >= exp]
            for k in expired:
                del self._store[k]
        return len(expired)

    @property
    def size(self) -> int:
        """Number of entries in cache (including possibly expired)."""
        with self._lock:
            return len(self._store)

    @property
    def hit_rate(self) -> float:
        """Cache hit rate (0.0 ~ 1.0)."""
        total = self._hit_count + self._miss_count
        return self._hit_count / total if total > 0 else 0.0

    @property
    def stats(self) -> dict:
        """Cache statistics."""
        with self._lock:
            total = self._hit_count + self._miss_count
            return {
                "size": len(self._store),
                "max_size": self._max_size,
                "hits": self._hit_count,
                "misses": self._miss_count,
                "hit_rate": self._hit_count / total if total > 0 else 0.0,
            }


class FileCache:
    """文件级缓存，进程重启不丢失。

    使用 JSON 文件存储缓存数据，支持 TTL 过期。
    适用于长 TTL 数据（财报、公司信息、宏观数据等）。

    Args:
        cache_dir: 缓存文件目录路径
    """

    def __init__(self, cache_dir: str = ".cache"):
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _key_to_path(self, key: str) -> Path:
        """将缓存键转换为文件路径。"""
        safe_key = hashlib.md5(key.encode()).hexdigest()
        return self._cache_dir / f"{safe_key}.json"

    def get(self, key: str) -> Any | None:
        """从 JSON 文件读取缓存。

        Args:
            key: 缓存键

        Returns:
            缓存值，未命中或已过期返回 None
        """
        path = self._key_to_path(key)
        if not path.exists():
            return None

        try:
            with self._lock:
                data = json.loads(path.read_text(encoding="utf-8"))
                if time.time() < data.get("expires_at", 0):
                    return data.get("value")
                # 已过期，删除文件
                path.unlink(missing_ok=True)
        except Exception as exc:
            logger.debug("文件缓存读取失败 %s: %s", key, exc)
        return None

    def set(self, key: str, value: Any, ttl: int) -> None:
        """写入 JSON 文件缓存。

        Args:
            key: 缓存键
            value: 缓存值（必须 JSON 可序列化）
            ttl: TTL 秒数
        """
        path = self._key_to_path(key)
        data = {
            "key": key,
            "value": value,
            "expires_at": time.time() + ttl,
            "created_at": time.time(),
        }
        try:
            with self._lock:
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            logger.debug("文件缓存写入失败 %s: %s", key, exc)

    def invalidate(self, key: str) -> None:
        """删除指定缓存文件。"""
        path = self._key_to_path(key)
        with self._lock:
            path.unlink(missing_ok=True)

    def clear(self) -> int:
        """清空所有文件缓存，返回删除的文件数。"""
        count = 0
        with self._lock:
            for path in self._cache_dir.glob("*.json"):
                try:
                    path.unlink()
                    count += 1
                except Exception:
                    pass
        return count

    def cleanup(self) -> int:
        """清理过期文件，返回删除的数量。"""
        count = 0
        now = time.time()
        with self._lock:
            for path in self._cache_dir.glob("*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if now >= data.get("expires_at", 0):
                        path.unlink(missing_ok=True)
                        count += 1
                except Exception:
                    path.unlink(missing_ok=True)
                    count += 1
        return count

    @property
    def size(self) -> int:
        """缓存文件数量。"""
        return len(list(self._cache_dir.glob("*.json")))


class TwoLevelCache:
    """两级缓存：内存(LRU) + 文件(JSON)。

    短 TTL 数据（< 1小时）仅写入内存；
    长 TTL 数据（>= 1小时）同时写入内存和文件，进程重启后从文件恢复。

    Args:
        max_size: 内存缓存最大条目数
        cache_dir: 文件缓存目录
        file_enabled: 是否启用文件缓存
    """

    def __init__(
        self,
        max_size: int = 5000,
        cache_dir: str = ".cache",
        file_enabled: bool = True,
    ):
        self._memory = TTLCache(max_size)
        self._file = FileCache(cache_dir) if file_enabled else None
        self._file_enabled = file_enabled

    def get(self, key: str) -> Any | None:
        """读取缓存：先查内存，未命中再查文件。

        Args:
            key: 缓存键

        Returns:
            缓存值，未命中返回 None
        """
        # Level 1: 内存缓存
        result = self._memory.get(key)
        if result is not None:
            return result

        # Level 2: 文件缓存
        if self._file is not None:
            result = self._file.get(key)
            if result is not None:
                # 文件命中，回填内存缓存（短期 TTL 避免内存膨胀）
                self._memory.set(key, result, ttl=min(TTL_DAILY, 3600))
                return result

        return None

    def get_stale(self, key: str) -> Any | None:
        """读取内存层上次有效值（过期可读），**不查文件层**。

        文件层条目 TTL 均 >= FILE_CACHE_TTL_THRESHOLD（1 小时），而「过期先返
        旧值」场景全是 60s 级短 TTL（不落文件），故文件层不提供 stale 语义
        （FUTB-00 边界）。`invalidate` 会同时清内存与文件，失效后本方法同样返回空。

        Args:
            key: 缓存键

        Returns:
            内存层条目上次写入的值；条目不存在或已被 `invalidate` 清除时返回 None。
        """
        return self._memory.get_stale(key)

    def set(self, key: str, value: Any, ttl: int = TTL_DAILY) -> None:
        """写入缓存：内存必写，长 TTL 数据同时写文件。

        Args:
            key: 缓存键
            value: 缓存值
            ttl: TTL 秒数
        """
        # Level 1: 始终写入内存
        self._memory.set(key, value, ttl)

        # Level 2: 长 TTL 数据写入文件
        if self._file is not None and ttl >= FILE_CACHE_TTL_THRESHOLD:
            self._file.set(key, value, ttl)

    def invalidate(self, key: str) -> None:
        """同时清除内存和文件缓存。"""
        self._memory.invalidate(key)
        if self._file is not None:
            self._file.invalidate(key)

    def get_or_set(
        self,
        key: str,
        factory,
        ttl: int = TTL_DAILY,
        *,
        store=None,
        out: dict | None = None,
    ) -> Any:
        """读-算-写一体入口：序列化边界收进缓存层（批次C4，2026-11-11）。

        调用方一律传/收 Python 对象（dict/list/DataFrame…），不再各自判型
        loads/dumps：
          - 读：命中为历史 json.dumps 写入的 str 条目时自动 loads 还原；
            非 JSON 字符串原样返回（tools 层 df_to_json 字符串缓存不走本接口）。
          - 写：factory() 返回值对象直存（内存层原样、文件层本就 JSON 落盘）；
            **None 不缓存**——保持「失败/空值不冻结」语义（空结果下次重算）。

        Args:
            key: 缓存键
            factory: 未命中时的取数回调（无参），异常向上抛且不缓存
            ttl: TTL 秒数（store 传了则被忽略）
            store: （QI-STD-05 扩展，2026-11-18）可选回调 store(value) ->
                (bool, int)——动态落缓存决策（是否落 + 有效 TTL 依赖 factory
                产物时用，如信封对象按 partial 决定 enabled 与 ttl_seconds）；
            out: （QI-STD-05 扩展）可选 dict——命中写 out["cache_hit"]=True、
                未命中 False，调用方标注信封 cache_hit 用，替代手写
                「dict(cached) + 标志」样板。

        Returns:
            缓存命中值（已还原为对象）或 factory() 结果
        """
        cached = self.get(key)
        if cached is not None:
            if isinstance(cached, str):
                try:
                    value = json.loads(cached)
                except (ValueError, TypeError):
                    logger.debug("get_or_set: 非 JSON 字符串条目原样返回 %s", key)
                    value = cached
            else:
                value = cached
            if out is not None:
                out["cache_hit"] = True
            return value
        value = factory()
        if value is not None:
            if store is None:
                self.set(key, value, ttl)
            else:
                do_store, eff_ttl = store(value)
                if do_store:
                    self.set(key, value, eff_ttl)
        if out is not None:
            out["cache_hit"] = False
        return value

    def clear(self) -> None:
        """清空所有缓存。"""
        self._memory.clear()
        if self._file is not None:
            self._file.clear()

    def cleanup(self) -> int:
        """清理过期条目，返回清理数量。"""
        count = self._memory.cleanup()
        if self._file is not None:
            count += self._file.cleanup()
        return count

    @property
    def stats(self) -> dict:
        """缓存统计信息。"""
        stats = self._memory.stats
        stats["file_size"] = self._file.size if self._file else 0
        stats["file_enabled"] = self._file_enabled
        return stats


# Global cache instance (two-level cache)
cache = TwoLevelCache()
