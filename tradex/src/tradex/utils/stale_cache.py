"""过期先返旧值 + 单飞后台刷新 + 三档 TTL（FUTB-03，2026-11-30）。

把 TradeX 看板 2026-11-27「30 秒超时修复」的成果原样下沉到 hub：
**请求线程绝不等上游**——有旧值先返旧值、后台单飞刷新、三档 TTL、网关启动预热。
看板侧原实现（`tradex_app/modules/futures_basis.py` 的 `_cached_or_warm` /
`_refresh_worker` / `_start_refresh` / `_cache_ttl` / `REFRESH_STALE_SEC`）是唯一语义来源。

与硬约定 7（缓存序列化边界）的关系——本模块是 rule 7 的**唯一收口点**：

- **写路径**一律 `cache.get_or_set(..., store=policy)`：三档 TTL 由 `store` 回调
  `(value) -> (bool, int)` 表达，**不手写 set**，也不手写 TTL 判断；
- **读路径**只用缓存层两个读原语：`cache.get`（只认未过期值）与 `cache.get_stale`
  （FUTB-00 原语「过期可读」，工单明文指定本票用它做「过期先返旧值」）。两者都是
  **纯读**——不写值、不选 TTL，因此不属于表三所禁的「手写 get/set 缓存样板」；
- 服务层零缓存代码（service 不 `import cache`），全部经本模块出入。

失败语义（与看板同形，但更严）：

- 刷新失败**不覆盖旧值**（`None` 不缓存 / 失败不冻结），旧值原样留在缓存里；
- 无旧值时才落「空态 + `error`」短缓存（`TTL_EMPTY_SEC`）：既把失败原因透出去，
  又不至于把「持续故障」打成每次请求都同步等上游的循环。这与表二（rule 5
  fetcher 空态豁免）**不同层**——fetcher 仍按原语义抛出/缺数，本模块只是把
  一次后台刷新失败折叠成**工具体信封**里的 `error` 字段（看板 `_refresh_worker`
  失败分支同形，FUTB-06 的 shim 可原样回传），不静默、不吞成空表充数据。

过期条目回收（FUTB-00 遗留）：生产代码此前无 `cleanup()` 调度，过期条目只靠
LRU 挤出回收。本模块让后台刷新线程收尾时顺带做**节流**（`CLEANUP_INTERVAL_SEC`）
的 `cache.cleanup()`——刷新由请求驱动，热路径下即等价于「每分钟回收一次」，
不额外常驻线程。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from .cache import cache

logger = logging.getLogger(__name__)

# ── 机制常量（取值来源：看板 futures_basis 2026-11-27 口径）──────────────
TTL_FULL_SEC = 60       # 完整数据
TTL_PARTIAL_SEC = 15    # 残缺数据（缺品种）：上游抖动不把缺口锁死 60 秒
TTL_EMPTY_SEC = 5       # 空数据：5 秒后自愈
REFRESH_STALE_SEC = 45.0  # 单飞刷新超过此时长仍未返回 → 允许再起一个（防永久卡死）
FIRST_WAIT_SEC = 5.0      # 无旧值时请求线程最长等待；超时返空态 + 后台继续拉
CLEANUP_INTERVAL_SEC = 60.0  # 过期条目回收节流窗口

# 落缓存决策回调：(value) -> (是否落缓存, 有效 TTL)。get_or_set 的 store 形参。
Policy = Callable[[Any], tuple[bool, int]]


class _RefreshJob:
    """一次后台刷新的句柄：线程 + 起飞时刻 + 完成信号（供无旧值时等待）。"""

    __slots__ = ("thread", "started", "done")

    def __init__(self) -> None:
        self.thread: threading.Thread | None = None
        self.started = time.monotonic()
        self.done = threading.Event()


_lock = threading.Lock()
_inflight: dict[str, _RefreshJob] = {}
_last_cleanup = 0.0


# ── 读路径 ────────────────────────────────────────────────────────

def get_or_refresh(
    key: str,
    factory: Callable[[], Any],
    empty: dict,
    *,
    policy: Policy,
    wait_sec: float = FIRST_WAIT_SEC,
) -> dict:
    """三段式读取：命中返命中 / 过期返旧值 / 无旧值限时等。

    Args:
        key: 缓存键
        factory: 取数回调（无参）；异常向上抛，由后台线程记日志并保留旧值
        empty: 空态骨架（与看板 `empty` 同形；返回副本，不会被调用方改写）
        policy: 三档 TTL 落缓存决策，透传给 `get_or_set` 的 `store`
        wait_sec: 无旧值时请求线程最长等待（默认 `FIRST_WAIT_SEC`）

    Returns:
        结果 dict 的副本，附加缓存状态：
        `cache_hit`（命中未过期缓存）/ `stale`（返回过期旧值）/ `loading`（等超时空态）。
    """
    fresh = cache.get(key)
    if fresh is not None:
        # 失败信封（空态 + error）虽在缓存里，但不算「命中有效数据」——`error`
        # 字段已说明原因，状态位不再谎报命中。
        return mark(fresh, cache_hit="error" not in fresh)

    stale = cache.get_stale(key)
    if stale is not None:
        # 过期先返旧值：刷新交给后台，请求线程一秒都不等
        _start_refresh(key, factory, policy, empty)
        return mark(stale, stale=True)

    job = _start_refresh(key, factory, policy, empty)
    if job.done.wait(wait_sec):
        value = cache.get(key)
        if value is not None:
            return mark(value)
    return mark(empty, loading=True)


def warm(key: str, factory: Callable[[], Any], empty: dict, *, policy: Policy) -> None:
    """预热：只起后台刷新，立即返回（网关启动 / 手工强制刷新用）。"""
    _start_refresh(key, factory, policy, empty)


def invalidate(*keys: str) -> None:
    """清除指定 key 的缓存条目（测试隔离 / 手工强制刷新）。

    只清值，**不打断在飞的刷新线程**：单飞登记保留，避免「清缓存」被误用来
    绕开单飞再造一个并发取数（清完后在飞线程仍会把最新值写回，语义是「重取
    一轮」，不是「并行两轮」）。
    """
    for key in keys:
        cache.invalidate(key)


def wait_idle(timeout: float = 5.0) -> bool:
    """等待全部后台刷新线程结束；返回是否已排空（测试收尾 / 优雅退出用）。"""
    deadline = time.monotonic() + timeout
    while True:
        with _lock:
            jobs = list(_inflight.values())
        if not jobs:
            return True
        if time.monotonic() >= deadline:
            return False
        for job in jobs:
            if job.thread is not None:
                job.thread.join(0.02)


def mark(
    value: dict, *, cache_hit: bool = False, stale: bool = False, loading: bool = False
) -> dict:
    """给返回信封加缓存状态；**返回副本**，绝不改写缓存里的条目。"""
    out = dict(value)
    out["cache_hit"] = cache_hit
    if stale:
        out["stale"] = True
    if loading:
        out["loading"] = True
    return out


# ── 写路径（后台线程）──────────────────────────────────────────────

def _start_refresh(key: str, factory: Callable[[], Any], policy: Policy, empty: dict) -> _RefreshJob:
    """单飞：同一 key 同时只允许一个刷新线程；卡死超过 REFRESH_STALE_SEC 允许再起一个。

    线程在持锁区里 start（临界区仅几微秒）——避免「登记了但还没 start」的空窗
    被并发调用者判成「无刷新在飞」而重复起飞。
    """
    now = time.monotonic()
    with _lock:
        current = _inflight.get(key)
        if (
            current is not None
            and current.thread is not None
            and current.thread.is_alive()
            and now - current.started < REFRESH_STALE_SEC
        ):
            return current
        job = _RefreshJob()
        job.started = now
        job.thread = threading.Thread(
            target=_refresh_worker,
            args=(key, job, factory, policy, empty),
            name=f"cache-refresh-{key}",
            daemon=True,
        )
        _inflight[key] = job
        job.thread.start()
    return job


def _refresh_worker(
    key: str, job: _RefreshJob, factory: Callable[[], Any], policy: Policy, empty: dict
) -> None:
    """后台取数 → 落缓存（TTL 由 policy 决定）。失败保留旧值，无旧值才落错误信封。"""
    try:
        # 写路径唯一入口：三档 TTL 由 store 回调承载（硬约定 7）
        cache.get_or_set(key, factory, store=policy)
    except Exception as exc:  # noqa: BLE001 - 后台线程不可抛；失败语义见模块 docstring
        logger.warning("缓存后台刷新失败 %s: %s", key, exc)
        _store_error_if_empty(key, empty, exc)
    finally:
        with _lock:
            if _inflight.get(key) is job:
                _inflight.pop(key, None)
        job.done.set()
        _maybe_cleanup()


def _store_error_if_empty(key: str, empty: dict, exc: Exception) -> None:
    """无旧值时落「空态 + error」短缓存；有旧值则一字不改（失败不覆盖）。"""
    if cache.get_stale(key) is not None:
        return
    error_envelope = {**empty, "error": str(exc)[:160]}
    try:
        cache.get_or_set(key, lambda: dict(error_envelope), ttl=TTL_EMPTY_SEC)
    except Exception as store_exc:  # noqa: BLE001 - 错误信封本身落不下也不能炸线程
        logger.debug("缓存错误信封写入失败 %s: %s", key, store_exc)


def _maybe_cleanup(now: float | None = None) -> int:
    """节流回收过期条目（FUTB-00 遗留：生产代码此前无 cleanup 调度）。

    调的是缓存层全局 `cache.cleanup()`——只删**已过期**条目（含文件层），
    对仍在有效期内的数据零影响，故顺带回收其他工具的过期条目是安全的；
    触发者是本模块的后台刷新线程（看板同款「刷新线程顺带维护」思路）。

    Args:
        now: 单调时钟读数（测试注入用；None 取当前）

    Returns:
        本次实际清理的条目数（节流窗口内返回 0）
    """
    global _last_cleanup
    current = time.monotonic() if now is None else now
    with _lock:
        if current - _last_cleanup < CLEANUP_INTERVAL_SEC:
            return 0
        _last_cleanup = current
    try:
        removed = cache.cleanup()
    except Exception as exc:  # noqa: BLE001 - 回收失败不影响刷新结果
        logger.debug("缓存过期条目回收失败: %s", exc)
        return 0
    if removed:
        logger.debug("缓存过期条目回收 %d 条", removed)
    return removed
