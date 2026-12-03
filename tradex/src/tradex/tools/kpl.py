"""开盘啦（KPL）数据源 MCP 工具（交接文档 07 T3 / 09 票5）。

KPL 短线特色口径：涨停复盘（含 KPL 涨停原因 / 封单 / 801xxx 板块码 /
板位梯队）、市场情绪读数、精选板块强度、竞价涨停委买额。
数据层见 data_sources/kpl_fetchers.py（2026-11-07 六接口实测）。
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from ..data_sources import get_router
from ..utils.cache import TTL_DAILY, TTL_REALTIME, cache
from ._mcp_serve import mcp_serve
from ..utils.formatter import dict_to_json, df_to_json

_router = get_router()


# （QI-ARCH-02 全量上提，2026-11-19：4 个工具体模块级化 + mcp_serve 出口
# 收拢（dump=False——df_to_json 自带格式化）；工具级字符串缓存保留。


async def get_kpl_limit_up(date: str = "", pid_type: int = 0) -> str:
    """
    获取开盘啦涨停复盘（KPL 口径：涨停原因/封单/主力/801xxx 板块码/板位）。

    与东财涨停池互补：KPL 自带题材归因（reason）、实际流通/换手、
    概念板块码（801xxx）与该板块涨停家数。免鉴权直连。

    Args:
        date: 交易日 YYYYMMDD 或 YYYY-MM-DD；空 = 实时（最近交易日/盘中）。
        pid_type: 板位 1~5（1 首板 … 5 更高连板）；0 = 全部（循环 1~5 拼接）。

    Returns:
        涨停列表 JSON：code/name/limit_up_time/reason/seal_amount/
        max_seal_amount/main_net_inflow/turnover/board_tags/
        actual_circulation/actual_turnover_rate/amplitude/kpl_board_code/
        board_limit_up_count/ladder（板位）。
    """
    cache_key = f"kpl_limit_up:{date}:{pid_type}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    def _build() -> str:
        df, _src = _router.route("kpl_limit_up", date=date, pid_type=pid_type)
        if df is None or df.empty:
            return df_to_json(df)
        result = df_to_json(df, max_rows=200)
        ttl = TTL_DAILY if date else TTL_REALTIME
        cache.set(cache_key, result, ttl)
        return result

    return mcp_serve("get_kpl_limit_up", _build, "获取KPL涨停复盘失败", dump=False)


async def get_kpl_sentiment() -> str:
    """
    获取开盘啦市场情绪读数（涨停/跌停/炸板率 + KPL 情绪值/连板高度）。

    返回 limit_up / limit_down / zhaban / zhaban_rate（RiseFallAnalysis）
    与 strength（KPL 情绪指标 0-100）/ ladder_height（连板高度）。
    数值与 hub 东财涨停池口径可对账（2026-11-06 双源一致：32 家）。

    Returns:
        情绪读数 JSON dict。
    """
    cache_key = "kpl_sentiment"

    def _factory():
        payload, _src = _router.route("kpl_sentiment")
        return payload  # 对象入缓存（QI-ARCH-10），出口统一 dict_to_json 序列化

    def _build() -> str:
        return dict_to_json(cache.get_or_set(cache_key, _factory, TTL_REALTIME))

    return mcp_serve("get_kpl_sentiment", _build, "获取KPL情绪读数失败", dump=False)


async def get_kpl_boards(date: str = "") -> str:
    """
    获取开盘啦精选板块列表（801xxx 板块码/强度/涨幅/主力净额）。

    KPL 板块强度（strength）是开盘啦特色短线口径；ZSType=7 精选板块
    实测混有少量非 801 代码行（指数类），消费方需按 kpl_board_code 过滤。

    Args:
        date: 交易日 YYYYMMDD；空 = 实时。

    Returns:
        板块列表 JSON：kpl_board_code/name/strength/pct_change/
        main_net_inflow/turnover/vol_ratio/market_cap 等。
    """
    cache_key = f"kpl_boards:{date}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    def _build() -> str:
        df, _src = _router.route("kpl_boards", date=date)
        if df is None or df.empty:
            return df_to_json(df)
        result = df_to_json(df, max_rows=100)
        ttl = TTL_DAILY if date else TTL_REALTIME
        cache.set(cache_key, result, ttl)
        return result

    return mcp_serve("get_kpl_boards", _build, "获取KPL精选板块失败", dump=False)


async def get_kpl_bidding(date: str = "") -> str:
    """
    获取开盘啦竞价涨停委买额榜（9:15-9:25 竞价口径）。

    ⚠️ 本接口上游强制鉴权（KPL_TOKEN/KPL_USER_ID）：缺凭据或 Token 过期时，
    上游回 errcode=0 但返回空列表——看到空榜先查凭据，不要当成"竞价无数据"。
    历史可回溯数个交易日（实测 2026-12-03 可查 12-01、12-02）。
    返回竞价涨幅/委买额/竞价净额/竞价换手/连板标签（如「6天4板」）。

    Args:
        date: 交易日 YYYYMMDD；空 = 实时。

    Returns:
        竞价列表 JSON：code/name/bid_buy_amount/bid_pct_change/
        bid_net_amount/bid_turnover/ladder_tag 等。
    """
    cache_key = f"kpl_bidding:{date}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    def _build() -> str:
        df, _src = _router.route("kpl_bidding", date=date)
        if df is None or df.empty:
            return df_to_json(df)
        result = df_to_json(df, max_rows=100)
        ttl = TTL_DAILY if date else TTL_REALTIME
        cache.set(cache_key, result, ttl)
        return result

    return mcp_serve("get_kpl_bidding", _build, "获取KPL竞价榜失败", dump=False)


async def get_kpl_market_capacity(date: str = "", index_type: int = 4) -> str:
    """
    获取开盘啦「市场量能」面板：实际量能 + 预测量能 + 分时预测曲线。

    KPL 的预测量能比同花顺 predict_turnover（= 昨同刻占比外推）更稳：
    2026-11-18~12-02 共 12 个交易日回测，平均绝对误差 11:30 为 8.04% vs 10.62%、
    10:30 为 12.62% vs 16.06%，每个时刻均更优（胜率 7/12~9/12）。
    早盘（11:30 前）误差仍 8%~16%，13:30 后收敛到 4% 内。
    ⚠️ 收盘后 predict 会退化为实际成交额（ycln == last），尾盘需按 14:57 标记已定盘。

    Args:
        date: 交易日 YYYY-MM-DD/YYYYMMDD；空 = 实时。当日盘中查历史会报
            「数据未发布」（1020），收盘后才可查。
        index_type: 交易所范围 0=沪深 1=上证 2=创业板 3=北证 4=沪深京(默认) 5=科创板。

    Returns:
        JSON：turnover_yi（今日累计成交额，亿）/ yest_total_yi / yest_same_yi /
        prev_total_yi / predict_yi（预测量能，亿）/ predict_change_pct /
        predict_text（上游原文，含缩量措辞）/ trends（分时，每点带当刻预测）。
    """
    cache_key = f"kpl_market_capacity:{date}:{index_type}"

    def _factory():
        payload, _src = _router.route(
            "kpl_market_capacity", date=date, index_type=index_type
        )
        return payload

    def _build() -> str:
        ttl = TTL_DAILY if date else TTL_REALTIME
        return dict_to_json(cache.get_or_set(cache_key, _factory, ttl))

    return mcp_serve("get_kpl_market_capacity", _build, "获取KPL市场量能失败", dump=False)


async def get_kpl_market_breadth(date: str = "") -> str:
    """
    获取开盘啦「涨跌统计」面板：11 档涨跌分布 + 实际涨跌停 + 涨跌家数。

    桶口径：key k 覆盖 (k-1, k]%，已按 App 面板聚合（涨停/>10%/10~7%/7~3%/
    3~0%/平/0~3%/3~7%/7~10%/10%</跌停）。
    与 THS 涨跌分布的区别：KPL 的「实际涨跌停」已过滤 ST（另有 st_limit_up 单列），
    涨跌家数含北交所，是 App「涨4124家/跌1294家」的原始口径。

    Args:
        date: 交易日；空 = 实时。

    Returns:
        JSON：buckets（11 档）/ limit_up / limit_down（含ST 口径 ZT/DT）/
        actual_limit_up / actual_limit_down（过滤ST）/ st_limit_up / st_limit_down /
        up / down / flat / sign（上游人气短语）。
    """
    cache_key = f"kpl_market_breadth:{date}"

    def _factory():
        payload, _src = _router.route("kpl_market_breadth", date=date)
        return payload

    def _build() -> str:
        ttl = TTL_DAILY if date else TTL_REALTIME
        return dict_to_json(cache.get_or_set(cache_key, _factory, ttl))

    return mcp_serve("get_kpl_market_breadth", _build, "获取KPL涨跌统计失败", dump=False)


async def get_kpl_limit_up_perf(date: str = "") -> str:
    """
    获取开盘啦「涨停表现」面板：涨停板/封板率/跌停板（今日·昨日）+ 天梯 + 昨日表现。

    封板率 = 100 − 破板率（与 KPL 面板「封板率」逐值一致，2026-12-02 交叉验证
    74.56% / 63.11% 对得上 HisDaBanHeadInfo 的 tFengBan/lFengBan）。
    ⚠️ 盘中（today 域）天梯/连板率/昨日表现回反爬占位串——App 这两个格子走 socket，
    HTTP 侧取不到，故盘中的 ladder / ladder_rates / yest_* 为 null，
    intraday_missing 给出说明；收盘后用 date 查历史则字段齐全。

    Args:
        date: 交易日；空 = 实时。

    Returns:
        JSON：limit_up_today/prev、seal_rate_today/prev、limit_down_today/prev、
        break_rate_today/prev、broken_count_today、ladder（一~高度板数量）、
        ladder_rates（连板晋级率%）、yest_limit_up_perf/yest_ladder_perf/
        yest_broken_perf、text（上游点评）、prev_day、intraday_missing。
    """
    cache_key = f"kpl_limit_up_perf:{date}"

    def _factory():
        payload, _src = _router.route("kpl_limit_up_perf", date=date)
        return payload

    def _build() -> str:
        ttl = TTL_DAILY if date else TTL_REALTIME
        return dict_to_json(cache.get_or_set(cache_key, _factory, ttl))

    return mcp_serve("get_kpl_limit_up_perf", _build, "获取KPL涨停表现失败", dump=False)


async def get_kpl_sentiment_history(days: int = 10) -> str:
    """
    获取开盘啦情绪指标历史序列（综合强度 / 涨停家数 / 连板高度 / 跌停家数）。

    对应 App「市场情绪」页顶部综合强度条的展开（KPL-post #11 市场情绪更多）。
    strength 是 KPL 自算 0-100 情绪值（>75 提示释放亏钱效应，<25 提示反弹需求）。

    Args:
        days: 最近 N 个交易日（1~100）。

    Returns:
        历史序列 JSON：day / strength / limit_up_cnt / ladder_height / limit_down_cnt。
    """
    cache_key = f"kpl_sentiment_history:{days}"

    def _build() -> str:
        df, _src = _router.route("kpl_sentiment_history", days=days)
        if df is None or df.empty:
            return df_to_json(df)
        result = df_to_json(df, max_rows=int(days))
        cache.set(cache_key, result, TTL_DAILY)
        return result

    return mcp_serve("get_kpl_sentiment_history", _build, "获取KPL情绪指标历史失败", dump=False)


async def get_kpl_break_rate_history(days: int = 10, date: str = "") -> str:
    """
    获取开盘啦涨停破板率历史序列（破板率% + 破板家数）。

    App「涨停表现」面板里「今日涨停破板率 14.77%（低）」的逐日序列版，
    可直接做破板率的近 N 日均值与分位对照。

    Args:
        days: 最近 N 个交易日（App 一次给约 10 日，超出截断）。
        date: 锚定交易日；空 = 最近已收盘交易日。

    Returns:
        历史序列 JSON：day / break_rate（%）/ broken_cnt。
    """
    cache_key = f"kpl_break_rate_history:{days}:{date}"

    def _build() -> str:
        df, _src = _router.route(
            "kpl_break_rate_history", days=days, date=date
        )
        if df is None or df.empty:
            return df_to_json(df)
        result = df_to_json(df, max_rows=int(days))
        cache.set(cache_key, result, TTL_DAILY)
        return result

    return mcp_serve("get_kpl_break_rate_history", _build, "获取KPL破板率历史失败", dump=False)


async def get_kpl_money_effect(days: int = 20) -> str:
    """
    获取开盘啦赚钱效应序列（打板成功率% + 平均盈利率%）。

    对应 App「市场情绪」页右上角「赚钱效应」入口（KPL-post #28）。
    成功率 CGL = 当日打板成功的比例；盈利率 YLL = 打板次日平均收益。

    Args:
        days: 最近 N 个交易日。

    Returns:
        序列 JSON：day / success_rate（%）/ profit_rate（%）。
    """
    cache_key = f"kpl_money_effect:{days}"

    def _build() -> str:
        df, _src = _router.route("kpl_money_effect", days=days)
        if df is None or df.empty:
            return df_to_json(df)
        result = df_to_json(df, max_rows=int(days))
        cache.set(cache_key, result, TTL_DAILY)
        return result

    return mcp_serve("get_kpl_money_effect", _build, "获取KPL赚钱效应失败", dump=False)


async def get_kpl_broken_board(date: str = "") -> str:
    """
    获取开盘啦破板（炸板）个股明细——「涨停表现」面板破板率的逐票下钻。

    对应 App 点「今日涨停破板率 14.77%」进去的那张表，实时与历史都可用。
    ⚠️ 行数会比破板率分母略少：本表只列**当前仍处破板状态**的票，
    破板率的分母（ZhangTingPoBan.PBS）统计的是「当日曾破板」，已回封的不在表内
    （2026-12-02 实测 27 行 vs PBS 29，差 2 为回封票）。

    Args:
        date: 交易日 YYYY-MM-DD/YYYYMMDD；空 = 实时。

    Returns:
        破板列表 JSON：code/name/price/pct_change/board_tags/main_net_inflow/
        turnover/actual_circulation/actual_turnover_rate/amplitude/seal_before_break。
    """
    cache_key = f"kpl_broken_board:{date}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    def _build() -> str:
        df, _src = _router.route("kpl_broken_board", date=date)
        if df is None or df.empty:
            return df_to_json(df)
        result = df_to_json(df, max_rows=200)
        ttl = TTL_DAILY if date else TTL_REALTIME
        cache.set(cache_key, result, ttl)
        return result

    return mcp_serve("get_kpl_broken_board", _build, "获取KPL破板股失败", dump=False)


def register(mcp: FastMCP):
    """注册 KPL 工具。

    QI-ARCH-02 全量上提（2026-11-19）：4 工具体模块级，引用注册。
    2026-12-03 增补 7 个「市场情绪」页面板/序列/下钻工具（共 11）。"""
    for _fn in (
        get_kpl_limit_up,
        get_kpl_sentiment,
        get_kpl_boards,
        get_kpl_bidding,
        get_kpl_market_capacity,
        get_kpl_market_breadth,
        get_kpl_limit_up_perf,
        get_kpl_sentiment_history,
        get_kpl_break_rate_history,
        get_kpl_money_effect,
        get_kpl_broken_board,
    ):
        mcp.tool()(_fn)
