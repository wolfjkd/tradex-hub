"""DEP-AKSHARE-121 T3 语义 / 口径回归锁（akshare 1.21.6）。

锁定两处腾讯日 K 备源的成交量口径归一（统一为「手」）：
  - fetch_index_daily_amount：index_zh_daily_tx 1.21.6 起 8 列
    （volume=股 / turnover=小数 / amount=元），volume 必须 /100 → 手，
    amount 保留元并标 _amount_source="tx"；DataParsingError 不吞、直接抛出。
  - astock_signals.indicators._load_ohlcv_akshare：stock_zh_a_hist_tx 的 Volume
    必须 /100 → 手（东财主源「成交量」即手；科创板 sh688/sh689 同一公式）。

另锁两处 T3 行为修复：
  - bond_china_yield 不传空串（吃上游默认窗口）；
  - stock_notice_report 不传 date（跟随上游默认窗口）。
"""

from unittest.mock import patch

import pandas as pd
import pytest

from astock_signals.indicators import _load_ohlcv_akshare
from tradex.data_sources.akshare_fetchers import (
    fetch_index_daily_amount,
    fetch_macro_data,
    fetch_news_data,
)


class DataParsingError(Exception):
    """与 akshare 1.21.6 新增 DataParsingError 同名的假异常（实现按类名判定）。"""


def _tx_index_df() -> pd.DataFrame:
    """腾讯 index_zh_daily_tx 1.21.6 的 8 列结构（volume=股、turnover=小数、amount=元）。"""
    return pd.DataFrame({
        "date": ["2026-12-29", "2026-12-30", "2026-12-31"],
        "open": [3960.0, 3962.0, 3965.0],
        "close": [3965.0, 3970.0, 3975.0],
        "high": [3970.0, 3975.0, 3980.0],
        "low": [3955.0, 3958.0, 3960.0],
        "volume": [400000000.0, 420000000.0, 440000000.0],   # 股
        "turnover": [0.012, 0.013, 0.014],                  # 小数
        "amount": [5.0e11, 5.2e11, 5.4e11],                 # 元
    })


def _tx_stock_df() -> pd.DataFrame:
    """腾讯 stock_zh_a_hist_tx 1.21.6 的 8 列结构（volume=股）。"""
    return pd.DataFrame({
        "date": ["2026-12-30", "2026-12-31"],
        "open": [12.20, 12.30],
        "close": [12.25, 12.14],
        "high": [12.35, 12.33],
        "low": [12.10, 12.10],
        "volume": [140657700.0, 250000000.0],   # 股
        "turnover": [0.0072, 0.0128],
        "amount": [1.71e9, 3.02e9],
    })


# ============================================================
# S1 · fetch_index_daily_amount 归一为「手」
# ============================================================

class TestFetchIndexDailyAmountNorm:
    """腾讯备源 volume 股→手 归一 + amount 元 + DataParsingError 不吞。"""

    def test_tx_volume_div_100_to_hand_and_amount_yuan(self):
        with (
            patch(
                "tradex.data_sources.akshare_fetchers._fetch_index_daily_from_push2his",
                side_effect=RuntimeError("push2his down"),
            ),
            patch("akshare.index_zh_daily_tx", return_value=_tx_index_df()),
            patch(
                "tradex.data_sources.akshare_fetchers._fetch_sina_index_amount_today",
                side_effect=AssertionError("tx 有 amount 列时不应触发新浪回填"),
            ),
        ):
            out = fetch_index_daily_amount(symbol="sh000001", days=2)

        assert [r["date"] for r in out] == ["2026-12-30", "2026-12-31"]
        # 1.21.6 上游 volume=股，本仓统一为手 → /100
        assert [r["volume"] for r in out] == [4200000.0, 4400000.0]
        assert [r["amount"] for r in out] == [5.2e11, 5.4e11]
        assert all(r["_amount_source"] == "tx" for r in out)

    def test_data_parsing_error_propagates_not_swallowed(self):
        with (
            patch(
                "tradex.data_sources.akshare_fetchers._fetch_index_daily_from_push2his",
                side_effect=RuntimeError("push2his down"),
            ),
            patch(
                "akshare.index_zh_daily_tx",
                side_effect=DataParsingError("字段不足"),
            ),
            patch("akshare.index_zh_daily_em") as mock_em,
        ):
            with pytest.raises(DataParsingError):
                fetch_index_daily_amount(symbol="sh000001", days=2)

        # 不吞、也不静默改走 em 兜底——交 SmartRouter 记失败降级
        mock_em.assert_not_called()

    def test_em_backup_volume_stays_hand(self):
        em_df = pd.DataFrame({
            "date": ["2026-12-30", "2026-12-31"],
            "open": [3962.0, 3965.0],
            "close": [3970.0, 3975.0],
            "high": [3975.0, 3980.0],
            "low": [3958.0, 3960.0],
            "volume": [4200000.0, 4400000.0],   # index_zh_daily_em 已是手
            "amount": [5.2e11, 5.4e11],
        })
        with (
            patch(
                "tradex.data_sources.akshare_fetchers._fetch_index_daily_from_push2his",
                side_effect=RuntimeError("push2his down"),
            ),
            patch("akshare.index_zh_daily_tx", side_effect=RuntimeError("tx down")),
            patch("akshare.index_zh_daily_em", return_value=em_df),
        ):
            out = fetch_index_daily_amount(symbol="sh000001", days=2)

        # em 源本身就是手，不再 /100
        assert [r["volume"] for r in out] == [4200000.0, 4400000.0]
        assert [r["amount"] for r in out] == [5.2e11, 5.4e11]
        assert all("_amount_source" not in r for r in out)


# ============================================================
# S2 · _load_ohlcv_akshare 腾讯 OHLCV 备源归一为「手」
# ============================================================

class TestLoadOhlcvAkshareNorm:
    """腾讯备源 Volume 股→手 /100；东财主源保持手。"""

    @pytest.mark.parametrize(
        "code,tx_symbol",
        [("000001", "sz000001"), ("688981", "sh688981")],
    )
    def test_tx_volume_div_100_to_hand(self, code, tx_symbol):
        # 科创板 sh688981 与深市主板 000001 同一公式（1.21.6 腾讯已统一为股）
        with (
            patch("akshare.stock_zh_a_hist_em", return_value=pd.DataFrame()),
            patch("akshare.stock_zh_a_hist_tx", return_value=_tx_stock_df()) as mock_tx,
        ):
            df = _load_ohlcv_akshare(code, "2027-01-01")

        assert list(df["Volume"]) == [1406577.0, 2500000.0]
        assert mock_tx.call_args.kwargs["symbol"] == tx_symbol

    def test_em_primary_volume_stays_hand(self):
        em_df = pd.DataFrame({
            "日期": ["2026-12-31"],
            "开盘": [12.30],
            "收盘": [12.14],
            "最高": [12.33],
            "最低": [12.10],
            "成交量": [1406577.0],   # 东财「成交量」单位=手
        })
        with (
            patch("akshare.stock_zh_a_hist_em", return_value=em_df),
            patch("akshare.stock_zh_a_hist_tx") as mock_tx,
        ):
            df = _load_ohlcv_akshare("000001", "2027-01-01")

        assert list(df["Volume"]) == [1406577.0]
        mock_tx.assert_not_called()


# ============================================================
# S3a / S3b · 默认日期窗口口径
# ============================================================

class TestDefaultDateWindows:
    def test_bond_china_yield_called_without_empty_strings(self):
        """修复既存隐患：不得再显式传 start_date=""/end_date=""（会被切成 "--"）。"""
        fake_df = pd.DataFrame({"日期": ["2026-11-13"]})
        with patch("akshare.bond_china_yield", return_value=fake_df) as mock_fn:
            out = fetch_macro_data(endpoint="bond_yield")

        assert out is fake_df
        mock_fn.assert_called_once_with()

    def test_stock_notice_report_does_not_pass_date(self):
        """公告接口不传 date（跟随上游默认窗口）；symbol 按报告类型透传。"""
        fake_df = pd.DataFrame({"公告日期": ["2026-11-13"]})
        with patch("akshare.stock_notice_report", return_value=fake_df) as mock_fn:
            out = fetch_news_data(endpoint="stock_notice_report", symbol="全部")

        assert out is fake_df
        mock_fn.assert_called_once_with(symbol="全部")
