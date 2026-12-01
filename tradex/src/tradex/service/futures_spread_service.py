"""跨品种价差日 K 数据通道（SPREAD-01 循迹弹，2026-12-01）。

本模块是整条价差链的第一发循迹弹：**只做数据通道层**——四品种（IF/IH/IC/IM）
主连日 K 的「主源 + 双备用源」降级取数，让后续工单（口径合成 / 统计 / 落库 /
REST / 前端）能拿到可靠输入。不做口径、不做落库、不做端点缓存（端点缓存随
REST 工单按拍板⑥三档 TTL 落地，硬约定 7 届时统一走 `stale_cache`）。

双源容灾口径（SPEC 拍板 14，降级与重试承自便携版 `update.py`）：
  主源 TdxQuant 7727（`cffex_fetchers.fetch_futures_daily_bars`）
    → 失败/空 降级新浪财经期货日 K（`futures_daily_backup.fetch_sina_futures_daily`）
    → 再失败 降级东方财富 kline（`fetch_em_futures_daily`）
    → 三源全失败 返回**明确错误对象** `{ok: False, reason}`——不抛裸异常、
      不 500（错误对象语义对齐 `chain_detail` 未知品种先例）。

分层硬约定：本模块不直接碰网络（HTTP 细节止于两个 fetcher 模块）；品种主连
代码复用 `index_futures_service.PRODUCTS` 单一真源（IFL0/IHL0/ICL0/IML0），
不另起第二份映射。依赖方向只能 `tradex → tradex-hub`，不 import `tradex_app`。
"""

from __future__ import annotations

import logging
from typing import Any

from ..data_sources import cffex_fetchers, futures_daily_backup
from .index_futures_service import PRODUCTS

logger = logging.getLogger("tradex.futures_spread")

# 品种单一真源沿用期指升贴水服务（id / name / 主连代码同表，不复制映射）

_DEFAULT_COUNT = 250


def daily_bars(product_id: str, count: int = _DEFAULT_COUNT) -> dict[str, Any]:
    """单品种主连日 K（双源容灾入口）：`{ok, product, name, source, bars[]}`。

    bars 与三源同形：`[{"date": YYYYMMDD int, "open", "high", "low", "close",
    "volume"}, ...]`，升序，最多 `count` 根（备用源回全史，此处截尾）。
    未知品种是参数错误、直接返回 `{"ok": False, "reason"}`（对齐 `chain_detail`
    先例，不进任何缓存）。
    """
    prod = next((p for p in PRODUCTS if p["id"] == str(product_id).strip().upper()), None)
    if prod is None:
        return {"ok": False, "product": product_id,
                "reason": f"未知品种 {product_id}（仅 IF/IH/IC/IM）"}

    failures: list[str] = []

    try:
        bars = cffex_fetchers.fetch_futures_daily_bars(prod["fut"], count)
        if bars:
            return _ok(prod, "tq", bars)
        failures.append("tq(空)")
    except Exception as e:  # noqa: BLE001 - 主源失败属常态，降级链记因后继续
        failures.append(f"tq({e})")
        logger.warning("价差日K主源失败 %s: %s", prod["id"], e)

    for source, fetch in (
        ("sina", futures_daily_backup.fetch_sina_futures_daily),
        ("eastmoney", futures_daily_backup.fetch_em_futures_daily),
    ):
        try:
            bars = fetch(prod["id"])[-count:]
            if bars:
                return _ok(prod, source, bars)
            failures.append(f"{source}(空)")
        except Exception as e:  # noqa: BLE001 - 备用源失败记因后切下一源
            failures.append(f"{source}({e})")
            logger.warning("价差日K备用源失败 %s/%s: %s", prod["id"], source, e)

    reason = "三源均失败：" + "；".join(failures)
    logger.warning("价差日K全源失败 %s: %s", prod["id"], reason)
    return {"ok": False, "product": prod["id"], "name": prod["name"], "reason": reason}


def _ok(prod: dict[str, str], source: str, bars: list[dict]) -> dict[str, Any]:
    """成功信封（bars 升序由各 fetcher 保证；此处不做二次排序）。"""
    return {
        "ok": True,
        "product": prod["id"],
        "name": prod["name"],
        "source": source,
        "bars": bars,
    }
