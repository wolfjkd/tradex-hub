"""新闻/公告类 REST 端点（工单 06）。

路径前缀：/api/v1（由 http_server.py 挂载时加上）。

端点：
- GET /news/stock?symbol=600519               个股新闻
- GET /news/announcements?symbol=600519       公司公告（symbol 空则全市场）
- GET /news/search?keyword=业绩预增           关键词搜索（可选 symbol 限定）
- GET /news/macro-calendar                    全球宏观日历（任务池 #58 M1，2026-11-30）
- GET /news/financial-calendar                财报披露+百度经济日历（同上）
"""

from __future__ import annotations

from fastapi import APIRouter, Query
from ._helpers import serve_envelope, validate_symbol

from ...api.schemas import (
    ERR_DATA_SOURCE_UNREACHABLE,
    Envelope,
    envelope_ok,
)
from ...service import global_news_service, news_service
from ...utils.formatter import df_to_records

router = APIRouter(prefix="/news", tags=["news"])


@router.get("/stock", response_model=Envelope[dict])
def stock(
    symbol: str = Query(..., min_length=6, max_length=6, description="6 位 A 股代码"),
) -> Envelope[dict]:
    """个股新闻列表。"""
    validate_symbol(symbol)
    return serve_envelope(lambda: news_service.get_stock_news(symbol=symbol))

@router.get("/announcements", response_model=Envelope[dict])
def announcements(
    symbol: str = Query("", description="6 位 A 股代码；为空返回全市场最新"),
    num_results: int = Query(30, ge=1, le=100, description="最大返回条数"),
) -> Envelope[dict]:
    """上市公司公告。"""
    if symbol:
        validate_symbol(symbol)
    return serve_envelope(lambda: news_service.get_company_announcements(symbol=symbol, num_results=num_results))

@router.get("/search", response_model=Envelope[dict])
def search(
    keyword: str = Query(..., min_length=1, description="搜索关键词"),
    symbol: str = Query("", description="可选 6 位股票代码，限定范围"),
    num_results: int = Query(20, ge=1, le=100),
) -> Envelope[dict]:
    """关键词搜索财经新闻。"""
    if symbol:
        validate_symbol(symbol)
    return serve_envelope(lambda: news_service.search_news(keyword=keyword, symbol=symbol, num_results=num_results))


@router.get("/macro-calendar", response_model=Envelope[dict])
def macro_calendar(
    start_date: str = Query("", description="起始日 YYYY-MM-DD，留空默认今日"),
    end_date: str = Query("", description="截止日 YYYY-MM-DD，留空默认 +7 天"),
    country: str = Query("", description="国家/地区：中国/美国/欧元区/日本，留空全部"),
    min_importance: str = Query("", description="重要性下限：高/中/低，留空全部"),
) -> Envelope[dict]:
    """全球宏观日历（华尔街见闻：重要性/公布值/预期值/前值；任务池 #58 M1）。"""
    return serve_envelope(
        lambda: global_news_service.get_macro_calendar(
            start_date=start_date, end_date=end_date,
            country=country, min_importance=min_importance,
        )
    )


@router.get("/financial-calendar", response_model=Envelope[dict])
def financial_calendar(
    date: str = Query("", description="查询日期 YYYYMMDD，留空最新一期"),
) -> Envelope[dict]:
    """财报披露时间表 + 百度经济数据日历（双源聚合；任务池 #58 M1）。"""
    def _build() -> dict:
        df = news_service.get_financial_calendar(date=date)
        records: list[dict] = []
        if df is not None and not df.empty:
            records = df_to_records(df, max_rows=100)
        return {"date": date, "events": records, "count": len(records)}

    return serve_envelope(_build)