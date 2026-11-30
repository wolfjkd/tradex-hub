"""
智能路由引擎 — 基于健康评分/响应时间/数据质量的自动路由选择。

核心逻辑：
1. 每个数据源有健康评分（0-100），基于最近N次调用的成功率/响应时间/数据质量
2. 请求时自动选评分最高的源，失败自动降级到次优源
3. 评分动态更新，自动隔离故障源
4. 独占源（exclusive=True）失败不降级，直接返回错误

设计原则：
- 一主一备：每个数据类型至少 2 个源（独占源除外）
- 自动降级：主力失败不阻断，静默切备用
- 独占源保护：独占源失败不降级，避免无意义的重试
- 健康感知：连续失败的源评分归零，不再选中
"""

from __future__ import annotations

import asyncio
import time
import logging
import threading
import concurrent.futures
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)

# 路由单次尝试默认超时（秒）。防止慢源（如 akshare 无内部 timeout 的 HTTP 调用）
# 无限挂起、卡死 MCP 单线程事件循环。超时后该源记为失败并自动降级到下一源。
_DEFAULT_ROUTE_TIMEOUT = 12.0

# 故障源冷却期（秒）：连败≥5 被拉黑后，冷却期满才允许"半开探测"（重新参与路由）。
# 修复 v3.3.9 缺陷：此前连败 5 次的源在本进程生命周期内永久拉黑，无法自愈。
_RECOVER_COOLDOWN = 120.0

# 共享线程池：在独立线程中执行 fetch_fn，使超时可被 future.result(timeout) 捕获。
# 注意：超时后底层线程不可被强杀，可能短暂泄漏，但调用方（事件循环）不会被阻塞。
_ROUTE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=8, thread_name_prefix="smartrouter"
)

# 失败分级（工单 04，2026-11-01；#69 2026-11-30 增 business）：
#   rate_limit — 上游限流（如 akshare 1.20.7+ RateLimitError 立即抛不重试）。
#                源本身没坏，属临时性失败，轻罚且不触发拉黑，避免东财限流
#                把好源打进黑名单长期降权。
#   timeout    — 请求超时（路由层掐断或上游抛 Timeout 家族异常）。
#   business   — 上游业务性拒绝（如 KPL errcode=1020「参数出错/当日未发布」）。
#                语义是「这个请求现在没有数据」，不是源故障：不计连败、不扣分。
#   hard       — 其余失败（接口失效/异常等），按原逻辑重罚。
_FAILURE_KINDS = ("rate_limit", "timeout", "business", "hard")


def _classify_failure(exc: BaseException) -> str:
    """把源失败归入 rate_limit / timeout / business / hard 四类。

    用异常类名判定而非 import 上游包：SmartRouter 是通用路由器，
    不依赖 akshare/requests 等具体数据源库的异常类型树。
    requests 的 ReadTimeout/ConnectTimeout、内置 TimeoutError（3.10+ 即
    socket.timeout）、akshare RateLimitError 的类名均命中下述模式。
    业务性拒绝由数据源层抛类名含 Business 的异常（如 KplBusinessError）。
    """
    name = type(exc).__name__
    if "RateLimit" in name:
        return "rate_limit"
    if "Timeout" in name:
        return "timeout"
    if "Business" in name:
        return "business"
    return "hard"


@dataclass
class SourceHealth:
    """单个数据源的健康状态。"""
    name: str
    score: float = 100.0       # 0-100 健康评分
    total_calls: int = 0
    success_count: int = 0
    fail_count: int = 0
    avg_latency_ms: float = 0.0
    last_success_ts: float = 0.0
    last_fail_ts: float = 0.0
    consecutive_fails: int = 0
    _latency_window: list[float] = field(default_factory=list)
    # 2026-09-28 审计修复：record_success/record_failure 对 score 做读-改-写，
    # 此前在 route() 的 router 锁外执行，8 线程并发时惩罚/恢复加分互相覆盖。
    _mutex: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def success_rate(self) -> float:
        if self.total_calls == 0:
            return 1.0
        return self.success_count / self.total_calls

    @property
    def is_healthy(self) -> bool:
        # v3.3.9+：score 掉到阈值以下视为故障源，冷却期后自动进入"半开探测"重新参与路由，
        # 避免永久拉黑（此前 score=0 且连败不足 5 次的源永远不会再被选中，形成僵死）。
        if self.score >= 20.0:
            return True
        return time.time() - self.last_fail_ts >= _RECOVER_COOLDOWN

    @property
    def is_blacklisted(self) -> bool:
        """是否处于故障冷却期（score<20 且冷却未过，暂不参与路由）。"""
        return self.score < 20.0 and (
            time.time() - self.last_fail_ts < _RECOVER_COOLDOWN
        )

    def record_success(self, latency_ms: float):
        with self._mutex:
            self.total_calls += 1
            self.success_count += 1
            self.consecutive_fails = 0
            self.last_success_ts = time.time()
            # 滑动窗口记录延迟（最近50次）
            self._latency_window.append(latency_ms)
            if len(self._latency_window) > 50:
                self._latency_window = self._latency_window[-50:]
            self.avg_latency_ms = sum(self._latency_window) / len(self._latency_window)
            # 成功恢复评分（拉黑源半开探测成功：score 曾归 0 → 直接满血复活）
            if self.score == 0.0:
                self.score = 100.0
            else:
                self.score = min(100.0, self.score + 5.0)
            # 延迟惩罚：>5s扣分，>10s重罚
            if latency_ms > 10000:
                self.score = max(0, self.score - 10)
            elif latency_ms > 5000:
                self.score = max(0, self.score - 5)

    def record_failure(self, kind: str = "hard"):
        """记录一次失败，按 kind 分级惩罚（工单 04，2026-11-01）。

        - "rate_limit"：上游限流（临时性失败）。不计入 consecutive_fails、
          不触发连败拉黑，仅轻罚 2 分 —— 限流恢复后源无需走冷却半开探测。
        - "timeout"：请求超时。计入连败（源可能真的慢/挂），单次轻罚 5 分；
          连吃 5 次超时仍按原逻辑归零拉黑。
        - "hard"（默认）：接口失效等硬失败，按原逻辑重罚（-20×连败系数，
          5 次归零拉黑）。
        - "business"（#69，2026-11-30）：业务性拒绝（如 errcode=1020 当日未发布）。
          不计连败、不扣健康分、不触发拉黑 —— 源本身没坏。
        """
        with self._mutex:
            self.total_calls += 1
            self.fail_count += 1
            self.last_fail_ts = time.time()
            if kind == "business":
                # 业务性拒绝：只记账，不惩罚（评分与连败均不动）
                return
            if kind == "rate_limit":
                # 限流轻罚：不推进连败计数，源不进黑名单
                self.score = max(0, self.score - 2)
                return
            self.consecutive_fails += 1
            if kind == "timeout":
                # 超时轻罚：计入连败但不乘连败系数
                self.score = max(0, self.score - 5)
            else:
                # 失败惩罚：连续失败加重
                penalty = 20 * min(self.consecutive_fails, 5)
                self.score = max(0, self.score - penalty)
            # 连续5次失败直接归零并拉黑(冷却期后自动半开探测)
            if self.consecutive_fails >= 5:
                self.score = 0.0

    def recover(self, amount: float = 10.0):
        """冷却期后恢复评分（半开探测用）。

        仅当冷却期已过才允许恢复；否则拉黑源不会进入路由候选。
        """
        with self._mutex:
            if self.is_blacklisted:
                return
            if self.score < 100:
                self.score = min(100.0, self.score + amount)

    def to_dict(self) -> dict:
        """转换为字典（供看板使用）。"""
        return {
            "name": self.name,
            "score": round(self.score, 1),
            "success_rate": round(self.success_rate * 100, 1),
            "avg_latency_ms": round(self.avg_latency_ms, 0),
            "total_calls": self.total_calls,
            "fail_count": self.fail_count,
            "consecutive_fails": self.consecutive_fails,
            "last_success_ts": self.last_success_ts,
            "last_fail_ts": self.last_fail_ts,
            "is_healthy": self.is_healthy,
        }


class SmartRouter:
    """智能路由引擎。

    Usage:
        router = SmartRouter()
        router.register("quote", "akshare", akshare_fetch_fn, priority=1)
        router.register("quote", "tencent", tencent_fetch_fn, priority=2)
        result = router.route("quote", code="600519")

        # 独占源（失败不降级）
        router.register("auction", "eltdx", eltdx_fetch_fn, priority=1, exclusive=True)
        result = router.route("auction", code="600519")
    """

    def __init__(self):
        # _sources: data_type -> list of (source_name, fetch_fn, priority, exclusive)
        self._sources: dict[str, list[tuple[str, Callable, int, bool]]] = defaultdict(list)
        self._health: dict[str, SourceHealth] = {}
        self._lock = threading.Lock()

    def register(
        self,
        data_type: str,
        source_name: str,
        fetch_fn: Callable,
        priority: int = 100,
        exclusive: bool = False,
    ):
        """注册数据源。

        Args:
            data_type: 数据类型（如 "quote", "kline", "auction"）
            source_name: 数据源名称（如 "akshare", "eltdx", "tencent"）
            fetch_fn: 获取数据的可调用对象，接受 **kwargs，返回数据
            priority: 优先级（越小越高，1=主源, 100=备源, 200=兜底）
            exclusive: 是否独占源（True=失败不降级，直接返回错误）
        """
        key = f"{data_type}:{source_name}"
        with self._lock:
            if key not in self._health:
                self._health[key] = SourceHealth(name=source_name)
            # v3.3.9+：同 key 重复注册时替换旧 fetch_fn（幂等），而非追加重复项，
            # 避免 register_all_sources 中途异常重试后出现重复源。
            sources = self._sources[data_type]
            for i, (name, _, _, _) in enumerate(sources):
                if name == source_name:
                    sources[i] = (source_name, fetch_fn, priority, exclusive)
                    break
            else:
                sources.append((source_name, fetch_fn, priority, exclusive))
            # 按优先级排序
            self._sources[data_type].sort(key=lambda x: x[2])

    def route(
        self,
        data_type: str,
        timeout: float | None = None,
        source_name: str | None = None,
        **kwargs,
    ) -> tuple[Any, str]:
        """智能路由：按健康评分选择数据源，失败自动降级。

        独占源（exclusive=True）失败后不降级，直接 raise。

        固定源（v3.3.16 审计修复）：
            source_name 指定时只路由到该源、失败不降级（独占语义），
            且该参数不会透传给 fetch_fn。此前它落入 **kwargs 原样转发，
            选源仍按健康分排序——「上交所龙虎榜」工具可能拿到深交所/东财数据。

        超时保护（v3.3.2 新增）：
            每个源的 fetch_fn 在独立线程中执行，超过 timeout 秒未返回即判为失败，
            触发降级到下一源（独占源超时则直接 raise）。避免慢源无限挂起卡死 MCP。

        Args:
            data_type: 数据类型
            timeout: 单次尝试超时秒数；None 使用 _DEFAULT_ROUTE_TIMEOUT；
                     传 0 或负数则关闭超时（同步直调）。
            source_name: 指定源名（如 "sse_official"），仅路由该源、不降级。
            **kwargs: 透传给 fetch_fn 的参数

        Returns:
            (data, source_name) — 数据内容和来源名称
        Raises:
            RuntimeError: 所有数据源都失败（或独占源失败/超时）
        """
        if timeout is None:
            timeout = _DEFAULT_ROUTE_TIMEOUT
        candidates = self._sources.get(data_type, [])
        if source_name is not None:
            candidates = [c for c in candidates if c[0] == source_name]
            if not candidates:
                raise RuntimeError(
                    f"Source '{source_name}' not registered for '{data_type}'"
                )
        if not candidates:
            raise RuntimeError(f"No data source registered for '{data_type}'")

        # 按健康评分排序（评分高的优先）。
        # 固定源请求不做健康过滤：调用方明确点名该源，黑名单只影响自动选源。
        with self._lock:
            scored = []
            for name, fn, priority, exclusive in candidates:
                key = f"{data_type}:{name}"
                health = self._health.get(key)
                if health is None:
                    # 新源：注册时已创建 SourceHealth，这里兜底
                    health = SourceHealth(name=name)
                    self._health[key] = health
                if source_name is not None or health.is_healthy:
                    # 综合评分 = 健康分 * 0.7 + 优先级分 * 0.3
                    priority_score = max(0, 100 - priority)
                    combined = health.score * 0.7 + priority_score * 0.3
                    scored.append((combined, name, fn, health, exclusive))

        scored.sort(key=lambda x: x[0], reverse=True)

        errors = []
        for _, source_name, fetch_fn, health, exclusive in scored:
            t0 = time.time()
            try:
                if timeout and timeout > 0:
                    # 在独立线程中执行，超时即判失败并降级
                    fut = _ROUTE_EXECUTOR.submit(fetch_fn, **kwargs)
                    try:
                        result = fut.result(timeout=timeout)
                    except concurrent.futures.TimeoutError:
                        latency_ms = (time.time() - t0) * 1000
                        # 路由层掐断的超时：计入连败但单次轻罚（工单 04）
                        health.record_failure("timeout")
                        _record_data_source_metric(source_name, latency_ms / 1000.0, healthy=False)
                        errors.append(f"{source_name}: timeout({timeout}s)")
                        logger.warning(
                            "SmartRouter: %s via %s TIMEOUT after %.1fs",
                            data_type, source_name, timeout,
                        )
                        # 独占源超时也不降级，直接 raise
                        if exclusive:
                            raise RuntimeError(
                                f"Exclusive source '{source_name}' for '{data_type}' "
                                f"timed out after {timeout}s"
                            )
                        continue
                else:
                    result = fetch_fn(**kwargs)
                latency_ms = (time.time() - t0) * 1000
                health.record_success(latency_ms)
                # 工单 14：把状态推送到 Prometheus 指标
                _record_data_source_metric(
                    source_name,
                    latency_ms / 1000.0,
                    healthy=bool(result is not None),
                )
                logger.debug(
                    "SmartRouter: %s via %s OK (%.0fms)", data_type, source_name, latency_ms
                )
                return result, source_name
            except BaseException as e:
                # 统一兜底（含 2026-09-18 根因修复：MCP 频繁断连）：
                # 必须捕获 BaseException 而非 Exception —— pyo3 native 扩展
                # （eltdx 3.x Rust 内核）panic 时抛出 PanicException，它继承
                # BaseException。若只捕 Exception，异常穿透 anyio 事件循环
                # 导致 MCP server 进程整体退出（客户端 -32000 Connection
                # closed 且 WorkBuddy 不重连）。此处一律按源失败处理：
                # 记录失败、走降级；独占源转为 RuntimeError。
                # KeyboardInterrupt / SystemExit 必须放行（进程语义不可吞）；
                # asyncio.CancelledError（3.8+ 属 BaseException）同样放行，
                # 避免吞掉协程取消语义（客户端断开/超时取消场景）。
                if isinstance(e, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                    raise
                latency_ms = (time.time() - t0) * 1000
                failure_kind = _classify_failure(e)
                health.record_failure(failure_kind)
                _record_data_source_metric(source_name, latency_ms / 1000.0, healthy=False)
                errors.append(f"{source_name}: {type(e).__name__}: {e}")
                # 日志措辞区分限流/超时/硬失败（工单 04）：运维可一眼分辨
                # 「临时限流等会就好」与「接口真坏了」。
                if failure_kind == "rate_limit":
                    logger.warning(
                        "SmartRouter: %s via %s RATE-LIMITED (transient, light penalty): %s: %s",
                        data_type, source_name, type(e).__name__, e,
                    )
                elif failure_kind == "timeout":
                    logger.warning(
                        "SmartRouter: %s via %s UPSTREAM TIMEOUT (%.0fms): %s: %s",
                        data_type, source_name, latency_ms, type(e).__name__, e,
                    )
                elif failure_kind == "business":
                    logger.warning(
                        "SmartRouter: %s via %s BUSINESS-REJECTED (no penalty): %s: %s",
                        data_type, source_name, type(e).__name__, e,
                    )
                else:
                    logger.warning(
                        "SmartRouter: %s via %s FAILED: %s: %s",
                        data_type, source_name, type(e).__name__, e,
                    )
                # 独占源失败不降级，直接 raise
                if exclusive:
                    raise RuntimeError(
                        f"Exclusive source '{source_name}' for '{data_type}' "
                        f"failed with {type(e).__name__}: {e}"
                    ) from e

        raise RuntimeError(
            f"All sources for '{data_type}' failed: {'; '.join(errors)}"
        )

    def get_health_report(self) -> list[dict]:
        """获取所有数据源的健康报告。"""
        report = []
        with self._lock:
            for key, health in self._health.items():
                report.append({
                    "source": key,
                    "score": round(health.score, 1),
                    "success_rate": round(health.success_rate * 100, 1),
                    "avg_latency_ms": round(health.avg_latency_ms, 0),
                    "total_calls": health.total_calls,
                    "fail_count": health.fail_count,
                    "consecutive_fails": health.consecutive_fails,
                    "last_success_ts": health.last_success_ts,
                    "last_fail_ts": health.last_fail_ts,
                    "is_healthy": health.is_healthy,
                })
        return sorted(report, key=lambda x: x["score"], reverse=True)

    def get_registry_report(self) -> list[dict]:
        """获取全量注册表（供看板使用）。

        返回每个注册的数据源及其优先级/独占标记/健康状态。
        """
        report = []
        with self._lock:
            for data_type, sources in self._sources.items():
                for source_name, _, priority, exclusive in sources:
                    key = f"{data_type}:{source_name}"
                    health = self._health.get(key)
                    report.append({
                        "data_type": data_type,
                        "source_name": source_name,
                        "priority": priority,
                        "exclusive": exclusive,
                        "health": health.to_dict() if health else None,
                    })
        # 按 data_type + priority 排序
        report.sort(key=lambda x: (x["data_type"], x["priority"]))
        return report

    def recover_all(self, amount: float = 10.0):
        """定时调用：为所有健康的源恢复评分。"""
        with self._lock:
            for health in self._health.values():
                health.recover(amount)


# 全局单例
_global_router: SmartRouter | None = None

def get_router() -> SmartRouter:
    global _global_router
    if _global_router is None:
        _global_router = SmartRouter()
    return _global_router


# ───────────────────────── 工单 14：数据源指标埋点 ─────────────────────────

def _record_data_source_metric(source: str, latency_s: float, healthy: bool) -> None:
    """把单次数据源调用的健康/延迟推送到 tradex.metrics 指标。

    工单 14 新增：smart_router 已自带 SourceHealth 记账，本函数仅做指标外推，
    供 /metrics 和 /api/v1/metrics/json 暴露。失败安全：metrics 模块不可用时静默忽略，
    绝不影响路由主流程（阶段二红线：smart_router 改动零回归）。
    """
    try:
        from tradex.metrics import record_data_source
        record_data_source(source=source, latency_s=latency_s, healthy=healthy)
    except Exception as _e:
        logger.debug("metrics 埋点失败（不影响路由）: %s", _e)
