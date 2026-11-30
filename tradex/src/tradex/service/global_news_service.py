"""global_news_service：全球新闻业务逻辑层（SP-2026-09-23-001）。

从 tools/global_market_news.py 抽出的 3 个业务函数：
- get_wallstreetcn_lives（华尔街见闻 7×24 快讯）
- get_macro_calendar（全球宏观日历）
- get_cctv_news（央视新闻联播）
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from ..data_sources import get_router
from ..utils.cache import TTL_DAILY, cache
from ..utils.formatter import df_to_records

logger = logging.getLogger(__name__)
_router = get_router()

# 较短 TTL（30 分钟级）
_TTL_FAST = 1800


def _df_to_records(df: pd.DataFrame, max_rows: int | None = None) -> list[dict]:
    if df is None or df.empty:
        return []
    if max_rows is not None:
        df = df.head(max_rows)
    return df_to_records(df, max_rows=max_rows)


def get_wallstreetcn_lives(
    channel: str = "global", limit: int = 30, cursor: str = ""
) -> dict[str, Any]:
    """华尔街见闻 7×24 全球财经快讯。"""
    def _factory() -> dict[str, Any]:
        df, src = _router.route(
            "wallstreetcn_lives", channel=channel, limit=limit, cursor=cursor
        )
        records = _df_to_records(df, max_rows=limit)
        return {
            "channel": channel, "lives": records,
            "next_cursor": str(getattr(df, "attrs", {}).get("next_cursor") or ""),
            "source": src, "count": len(records),
        }

    return cache.get_or_set(
        f"ws_lives:{channel}:{limit}:{cursor}", _factory, _TTL_FAST
    )


def get_macro_calendar(
    start_date: str = "", end_date: str = "",
    country: str = "", min_importance: str = "",
) -> dict[str, Any]:
    """全球宏观日历。"""
    def _factory() -> dict[str, Any]:
        df, src = _router.route(
            "macro_calendar",
            start_date=start_date, end_date=end_date,
            country=country, min_importance=min_importance,
        )
        records = _df_to_records(df)
        return {
            "start_date": start_date, "end_date": end_date,
            "country": country, "events": records,
            "source": src, "count": len(records),
        }

    return cache.get_or_set(
        f"macro_cal:{start_date}:{end_date}:{country}:{min_importance}", _factory, TTL_DAILY
    )


def get_cctv_news(date: str = "", with_content: bool = False) -> dict[str, Any]:
    """央视新闻联播。"""
    def _factory() -> dict[str, Any]:
        df, src = _router.route(
            "cctv_news_main", date=date, with_content=with_content
        )
        records = _df_to_records(df)
        return {"date": date, "news": records, "source": src, "count": len(records)}

    return cache.get_or_set(f"cctv_news:{date}:{with_content}", _factory, TTL_DAILY)
