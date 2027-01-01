"""v3.3.14 修复回归测试。

覆盖 4 处修复：
  P1-a  akshare 备源 period 归一化（消除与 eltdx 主源的值域分裂）
  P1-b  NO_PROXY 绕开 Windows 注册表系统代理
  P2    4 个单源类型（company_info/financial_stmt/valuation/industry_data）的独立备源
  P3    _bar_sort_key 异常处理不再静默降级
"""

import datetime
import os
from unittest.mock import MagicMock, patch

import pytest

from tradex.data_sources.akshare_fetchers import (
    _normalize_ak_period,
    fetch_company_info_cninfo,
    fetch_financial_stmt_sina,
    fetch_historical_kline,
    fetch_industry_data_ths,
)
from tradex.data_sources.eltdx_fetchers import (
    _bar_sort_key,
    _normalize_period,
    fetch_valuation_eltdx,
)


# ============================================================
# P1-a: period 归一化
# ============================================================

class TestAksharePeriodNormalization:
    """akshare 备源必须接受 eltdx 风格周期名。"""

    def test_eltdx_style_to_akshare_style(self):
        assert _normalize_ak_period("day") == "daily"
        assert _normalize_ak_period("week") == "weekly"
        assert _normalize_ak_period("month") == "monthly"

    def test_akshare_style_passthrough(self):
        for v in ("daily", "weekly", "monthly"):
            assert _normalize_ak_period(v) == v

    def test_short_aliases(self):
        assert _normalize_ak_period("d") == "daily"
        assert _normalize_ak_period("w") == "weekly"
        assert _normalize_ak_period("1m") == "monthly"

    def test_case_insensitive_and_strip(self):
        assert _normalize_ak_period("  DAY ") == "daily"

    def test_unknown_value_passthrough(self):
        assert _normalize_ak_period("weird") == "weird"
        assert _normalize_ak_period("") == ""

    def test_fetch_historical_kline_applies_normalization(self):
        """核心回归：fetch_historical_kline 必须把 day 归一成 daily 再传给 akshare。

        修复前直接透传 period='day' → akshare period_dict['day'] KeyError，
        导致 eltdx 主源失败时降级链断裂。
        """
        captured = {}

        def fake_hist(**kwargs):
            captured.update(kwargs)
            return MagicMock()

        with patch("akshare.stock_zh_a_hist_em", side_effect=fake_hist):
            fetch_historical_kline(code="600000", period="day")
        assert captured["period"] == "daily"

        with patch("akshare.stock_zh_a_hist_em", side_effect=fake_hist):
            fetch_historical_kline(code="600000", period="weekly")
        assert captured["period"] == "weekly"


# ============================================================
# QI-ARCH-15: period 双向翻译镜像契约（成对断言钉版，2026-11-22）
# ============================================================

# 期望值独立事实源 = 书面契约原文，非实现字典（禁同义反复）：
#   - akshare_fetchers.py「K 线周期归一化（v3.3.14 新增）」契约块：
#     SmartRouter 把同一 period 参数**原样转发**给主源(eltdx)与备源(akshare)，
#     两源值域不同——eltdx 认 day/week/month，akshare 认 daily/weekly/monthly，
#     各源内部归一化使 period 语义对齐；
#   - eltdx_fetchers._normalize_period docstring + ValueError 文案：
#     supported 别名清单 day/daily/d/1d, week/weekly/w/1w, month/monthly/m/1m，
#     非法周期直接抛错（上层可见，防静默降级绕过主源）；
#   - akshare_common._normalize_ak_period docstring：eltdx 风格 → akshare 风格，
#     已是 akshare 风格保持不变，未识别原样透传（报错交 akshare 自行）。
# 注：票面/台账所引「registry.py:71-74 契约注释」为漂移锚点——registry.py 从无
# period 注释（git log -S 零命中），契约唯一书面记载实为上述三处。
_MIRROR_PERIOD_CASES = [
    # (输入, eltdx 侧归一值, akshare 侧归一值)——值域字面量取自契约块原文
    ("day", "day", "daily"),
    ("daily", "day", "daily"),
    ("d", "day", "daily"),
    ("1d", "day", "daily"),
    ("week", "week", "weekly"),
    ("weekly", "week", "weekly"),
    ("w", "week", "weekly"),
    ("1w", "week", "weekly"),
    ("month", "month", "monthly"),
    ("monthly", "month", "monthly"),
    ("m", "month", "monthly"),
    ("1m", "month", "monthly"),
]


class TestPeriodMirrorContract:
    """period 双向翻译镜像契约成对断言（QI-ARCH-15）。

    同一输入在两侧各自的归一值成对钉住：任一侧值域/别名口径单独漂移
    （只改 eltdx 字典或只改 akshare 字典）都会被另一侧的成对断言抓住。
    此前覆盖：eltdx 侧仅 v3.3.11 B16（tests/test_p2_cleanup_regression.py），
    akshare 侧仅上方 P1-a——两侧互为镜像的成对性质与双向互逆组合此前无断言，
    本类补齐，不与既有单侧测试重复造。
    """

    @pytest.mark.parametrize("raw, eltdx_expected, ak_expected", _MIRROR_PERIOD_CASES)
    def test_mirror_pair(self, raw, eltdx_expected, ak_expected):
        """同一输入两侧成对归一：值域各自（day|week|month ↔ daily|weekly|monthly），语义对齐。"""
        assert _normalize_period(raw) == eltdx_expected
        assert _normalize_ak_period(raw) == ak_expected

    @pytest.mark.parametrize("raw, eltdx_expected, ak_expected", _MIRROR_PERIOD_CASES)
    def test_composition_ak_after_eltdx(self, raw, eltdx_expected, ak_expected):
        """正向组合互逆：eltdx 归一产物（eltdx 风格名）再进 akshare 侧 = akshare 规范值。"""
        assert _normalize_ak_period(_normalize_period(raw)) == ak_expected

    @pytest.mark.parametrize("raw, eltdx_expected, ak_expected", _MIRROR_PERIOD_CASES)
    def test_composition_eltdx_after_ak(self, raw, eltdx_expected, ak_expected):
        """反向组合互逆：akshare 归一产物（akshare 风格名）再进 eltdx 侧 = eltdx 规范值。"""
        assert _normalize_period(_normalize_ak_period(raw)) == eltdx_expected

    def test_undocumented_value_asymmetric_by_design(self):
        """契约外值的不对称语义按两侧 docstring 各自成文，成对钉住：
        eltdx 侧快速抛错（上层可见）；akshare 侧原样透传（报错交 akshare 自行）。"""
        with pytest.raises(ValueError):
            _normalize_period("year")
        assert _normalize_ak_period("year") == "year"

    def test_case_and_whitespace_mirror(self):
        """大小写/首尾空白两侧同口径（B16「 Daily 」与 P1-a「  DAY 」单侧行为的成对钉版）。"""
        assert _normalize_period("  Weekly ") == "week"
        assert _normalize_ak_period("  Weekly ") == "weekly"


# ============================================================
# P1-b: 代理绕开
# ============================================================

class TestProxyBypass:
    """import tradex 后必须彻底绕开系统代理（含注册表代理）。"""

    def test_no_proxy_env_is_set(self):
        import tradex  # noqa: F401  ← 触发 __init__.py
        assert os.environ.get("NO_PROXY") == "*"
        assert os.environ.get("no_proxy") == "*"

    def test_requests_getproxies_bypassed(self):
        """getproxies() 不应再返回注册表里的 http/https 代理。"""
        import tradex  # noqa: F401
        import requests.utils

        proxies = requests.utils.getproxies()
        # 设 NO_PROXY=* 后 getproxies_environment() 非空短路，返回 {'no': '*'}
        assert "http" not in proxies or proxies.get("no") == "*"


# ============================================================
# P2: 独立备源
# ============================================================

@pytest.fixture(scope="class")
def router():
    from tradex.data_sources.registry import register_all_sources
    from astock_signals.smart_router import get_router

    register_all_sources()
    return get_router()


class TestIndependentBackupSources:
    """4 个原单源类型必须有非东财的独立备源。"""

    EXPECTED = [
        ("company_info", "cninfo"),
        ("financial_stmt", "sina"),
        ("valuation", "eltdx"),
        ("industry_data", "ths"),
    ]

    def test_backup_sources_registered(self, router):
        for data_type, source in self.EXPECTED:
            names = {n for (n, _fn, _p, _e) in router._sources.get(data_type, [])}
            assert source in names, f"{data_type} 缺少备源 {source}"
            assert "akshare" in names, f"{data_type} 主源丢失"

    def test_backup_priority_is_lower_than_primary(self, router):
        for data_type, source in self.EXPECTED:
            prios = {n: p for (n, _fn, p, _e) in router._sources.get(data_type, [])}
            assert prios[source] > prios["akshare"], f"{data_type} 备源优先级未低于主源"

    def test_registry_total_source_count(self, router):
        """数据源总数快照：v3.3.14 补 4 备源后为 94，v3.3.15 再补 7 备源后为 101，
        其后 fund_hold 由单源升为双源（em_zlsj_direct + akshare）→ 102；
        v0.1.0-DEV tdx_mcp 新增 5 源（realtime/kline/screener/research/macro）→ 107。
        2026-09-23 东财 push2 族退役（删 8 个：em_push2/em_push2delay/em_push2ex/
        em_push2_clist/em_slist），剩余东财源降到 P999 → 100。"""
        # 基线演进：90（v3.3.13） → 94（v3.3.14 新增 4 备源）
        #           → 101（v3.3.15 新增 7 备源：industry_comparison/ths_flow、
        #             baidu_economic_calendar、baidu_trade_notify、
        #             hot_rank/hot_search/xueqiu_hot 共用 ths_hot、index_news_sentiment）
        #           → 102（fund_hold 补直取主源 em_zlsj_direct，修复 akshare 列错位）
        #           → 107（v0.1.0-DEV tdx_mcp：realtime_quote + historical_kline 各一，
        #                  screener/research_report/macro_data 各一）
        #           → 100（2026-09-23 东财 push2 族退役：删 fund_flow:em_push2、
        #                  industry_comparison:em_push2、industry_quotes:em_push2、
        #                  concept_attribution:em_push2delay、market_breadth:em_push2ex、
        #                  limit_up_board:em_push2_clist、stock_boards:em_slist、
        #                  news_data:em_news_direct 由 P1 降级保留但类型计数不变）
        #           → 157（SP-2026-09-23/25 数据源大扩充 + v3.3.15 备源补齐）
        #           → 145（2026-09-28 死源剥离：新浪期权 2 + 中证/国证 5 +
        #                  货币网 2 + 人行 1 + 互动 2，共 12 个注册点移除）
        #           → 148（SP-2026-10-13-001 tq 源 +3：realtime_quote/l2_stats/tdx_formula）
        #           → 149（2026-10-30 KNOWN-ISSUES #1：trading_calendar 补 sina 备源）
        #           → 153（2026-11-06 shortline 批次：bigcaps 2 + tdx_daily_package 1
        #                  + industry_comparison sina_industry 1）
        #           → 157（2026-11-07 KPL 批次：kpl_* 4 类型各 1 独占注册）
        #           → 159（2026-11-08 接手清偿：+index_valuation 类型 +em_bond_backup 备源）
        #           → 160（2026-11-11 批次B②：+index_constituents csindex_official 主源）
        #           → 161（2026-11-27 OFFSRC-00 P01：+official_disclosure/official_direct）
        #           → 163（2026-11-30 月度金融日历批次：+restricted_release_summary/detail 各 1 注册）
        #           → 170（2026-12-03 KPL 市场情绪页批次：7 类型各 1 独占注册，含破板股）
        assert len(router.get_registry_report()) == 170

    def test_unsupported_endpoint_raises(self):
        """备源只覆盖部分 endpoint，其余必须显式报错而非静默返回空。"""
        with pytest.raises(ValueError):
            fetch_company_info_cninfo(endpoint="code_name", symbol="600000")
        with pytest.raises(ValueError):
            fetch_financial_stmt_sina(endpoint="indicator", symbol="600000")
        with pytest.raises(ValueError):
            fetch_industry_data_ths(endpoint="sector_fund_flow_rank")
        with pytest.raises(ValueError):
            fetch_valuation_eltdx(endpoint="dividend_detail", code="600000")

    @pytest.mark.parametrize("code,expected", [
        ("600000", "600000"),
        ("sh600000", "600000"),
        ("SZ000001", "000001"),
    ])
    def test_code_normalization_helpers(self, code, expected):
        from tradex.utils.symbol import normalize_code_bare

        assert normalize_code_bare(code) == expected

    @pytest.mark.parametrize("code,expected", [
        # QI-ARCH-22（2026-11-30）：原 akshare_backup._prefixed_code 语义锁定，
        # 收拢到 utils.symbol.normalize_code_with_prefix 后必须逐条等价
        ("600000", "sh600000"), ("688981", "sh688981"), ("900901", "sh900901"),
        ("110038", "sh110038"), ("113050", "sh113050"),
        ("000001", "sz000001"), ("300750", "sz300750"), ("200002", "sz200002"),
        ("830799", "bj830799"), ("430047", "bj430047"), ("920001", "bj920001"),
        ("sh600000", "sh600000"),   # 已带前缀原样保留
        ("SZ000001", "sz000001"),   # 大小写归一
        ("123456", "123456"),       # 12x 不在补前缀规则，原样返回（保原语义）
    ])
    def test_normalize_code_with_prefix_parity(self, code, expected):
        from tradex.utils.symbol import normalize_code_with_prefix

        assert normalize_code_with_prefix(code) == expected


# ============================================================
# P3: _bar_sort_key 异常处理
# ============================================================

class TestBarSortKey:
    """取不到时间的 bar 必须排到末尾并告警，不能静默排到最前污染首行。"""

    class _Bar:
        def __init__(self, t):
            self.time = t

    def test_normal_datetime(self):
        dt = datetime.datetime(2026, 9, 14, 15, 0, 0)
        assert _bar_sort_key(self._Bar(dt)) == dt.timestamp()

    def test_none_time_goes_last(self):
        assert _bar_sort_key(self._Bar(None)) == float("inf")

    def test_invalid_time_goes_last(self):
        assert _bar_sort_key(self._Bar("not-a-datetime")) == float("inf")

    def test_logs_warning_instead_of_silent(self, caplog):
        import logging

        with caplog.at_level(logging.WARNING, logger="tradex.eltdx"):
            _bar_sort_key(self._Bar(None))
        assert any("时间字段无法解析" in r.message for r in caplog.records)

    def test_sorting_keeps_valid_bars_first(self):
        """回归：修复前异常 bar 会被排到最前（0.0），现在必须排到最后。"""
        bars = [
            self._Bar(None),
            self._Bar(datetime.datetime(2026, 1, 1)),
            self._Bar(datetime.datetime(2026, 2, 1)),
        ]
        ordered = sorted(bars, key=_bar_sort_key)
        assert ordered[0].time == datetime.datetime(2026, 1, 1)
        assert ordered[-1].time is None
