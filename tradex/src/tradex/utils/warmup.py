"""网关启动预热（FUTB-03，2026-11-30）。

工单约束（三条硬性）：
- **非阻塞**：`_server_lifespan` 里只起 daemon 线程并立即返回，网关启动不等上游；
- **可跳过**：pytest 环境自动跳过；运维可用 `TRADEX_WARMUP=0` 显式关闭；
- **测试环境零取数**：`tests/test_http_server.py` 的 `TestClient(app)` 会真进
  lifespan，若预热同步触网，全量门会被 7727/7709 拖慢甚至挂住。

预热目标：期指升贴水快照（复盘最常调 `view=snapshot`）。刷新走
`stale_cache` 的单飞后台线程，与首次线上调用共用同一条路径、同一个缓存键——
因此预热完成后首次调用直接命中（`cache_hit=True`），不会重复取数。
"""

from __future__ import annotations

import logging
import os
import sys
import threading

logger = logging.getLogger(__name__)

# 运维开关：TRADEX_WARMUP=0/false/no/off 关闭启动预热（默认为开）
WARMUP_ENV = "TRADEX_WARMUP"
_DISABLED_VALUES = frozenset({"0", "false", "no", "off"})


def in_test_env() -> bool:
    """当前进程是否跑在 pytest 里（runner 已导入 pytest，或用例正在执行）。"""
    return "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ


def should_skip() -> bool:
    """是否需要跳过预热：pytest 环境或运维显式关闭。"""
    raw = (os.environ.get(WARMUP_ENV) or "").strip().lower()
    if raw in _DISABLED_VALUES:
        return True
    return in_test_env()


def start_background_warmup() -> bool:
    """起预热线程并立即返回；返回是否真的发起（被跳过时为 False）。"""
    if should_skip():
        logger.debug("启动预热跳过（pytest 环境或 %s 关闭）", WARMUP_ENV)
        return False
    threading.Thread(
        target=_warm_snapshot, name="index-futures-warmup", daemon=True
    ).start()
    return True


def _warm_snapshot() -> None:
    """预热期指升贴水快照缓存（后台线程；任何失败都不得影响网关存活）。"""
    try:
        from ..service import index_futures_service

        index_futures_service.warm_snapshot()
        logger.info("期指升贴水快照预热已发起")
    except Exception as exc:  # noqa: BLE001 - 预热失败只降级为「首调慢一点」
        logger.warning("期指升贴水快照预热失败: %s", exc)
