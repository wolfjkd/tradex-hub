"""akshare 1.21.6 调用面网络探针（仅 CLI，不挂全量门；DEP-AKSHARE-121 T4）。

与静态护栏 `scripts/check_akshare_names.py` 配对：
  - 静态护栏（挂全量门）：旧名零引用 + 动态名字表 hasattr（零网络依赖）；
  - 本脚本（仅 CLI，真连网）：21 个新名 hasattr + 关键接口真实取值抽样。

为何不挂门（AGENTS.md rule 4 / 2026-11-11 裁决）：真连网探针受外部波动影响
（东财 push2 限流 / 乐咕 WAF / 新浪交易日历等），挂全量门会让门不稳定；
全量门跑 `-m "not network"`，本脚本由人手动在升级后 / 排障时运行。

抽样口径：
  1. 21 个新名在当前安装 akshare 上 hasattr 全真；
  2. 乐咕情绪：stock_market_activity_legu() 返回 12 行 item/value（T3 实测本机
     被乐咕 WAF / 登录墙拦截，失败时如实判 FAIL、不伪造）；
  3. 公告窗口：stock_notice_report() 不传 date（1.21.6 新默认）返回近端公告
     （不再固定 2022-05-11）；
  4. 指数成交量口径：index_zh_daily_tx("sh000001") 8 列
     date/open/close/high/low/volume/turnover/amount，volume 为股、amount 为元，
     口 volume/100 为手（本仓统一口径，见 T3 S1）；
  5. 交易日历覆盖：calendar_trade_date_hist_sina() 覆盖到当年年末，且
     fetch_trading_calendar(当年, 1/12) 可判覆盖（不抛「清单仅覆盖到 X」）。

直连纪律：运行前清 HTTP(S)/ALL 代理环境变量（国内源不走代理）。
用法：python scripts/probe_akshare_surface.py  →  退出码 0 全通 / 1 有 FAIL
"""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tradex" / "src"

# 1.21.6 新名（DEP-AKSHARE-121 §1.2，21 个改名面）
NEW_NAMES = [
    "bond_cb_comparison_em",
    "bond_cb_list_em",
    "bond_cb_info_em",
    "bond_cb_value_analysis_em",
    "bond_zh_us_yield_em",
    "macro_china_money_supply_em",
    "alternative_news_cctv",
    "macro_calendar_baidu",
    "stock_calendar_report_baidu",
    "stock_calendar_dividend_baidu",
    "stock_calendar_suspend_baidu",
    "stock_fund_flow_industry_ths",
    "stock_rating_forecast_cninfo",
    "stock_fund_flow_sector_rank_em",
    "stock_zh_a_hist_em",
    "stock_zh_a_spot_sina",
    "index_zh_daily_em",
    "index_zh_daily_tx",
    "index_zh_spot_em",
    "index_zh_spot_sina",
    "calendar_trade_date_hist_sina",
]

INDEX_TX_COLUMNS = ["date", "open", "close", "high", "low", "volume", "turnover", "amount"]

_failures = 0


def _run_section(title: str, fn) -> None:
    """运行单个抽样段：fn 返回 (ok, detail)；任何异常按 FAIL 记（探针不抛）。"""
    global _failures
    print(f"\n== {title} ==")
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 — 网络探针只报状态，不中断后续抽样
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    if not ok:
        _failures += 1
    print(f"[{'PASS' if ok else 'FAIL'}] {detail}")


def main() -> int:
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(var, None)
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))

    import pandas as pd

    import akshare as ak

    print(f"akshare {ak.__version__}（{ak.__file__}）")
    today = date.today()

    def check_new_names():
        missing = [name for name in NEW_NAMES if not hasattr(ak, name)]
        return not missing, (
            f"21 个新名 hasattr：{len(NEW_NAMES) - len(missing)}/{len(NEW_NAMES)} 存在"
            + (f"，缺失 {missing}" if missing else "")
        )

    def check_legu():
        try:
            df = ak.stock_market_activity_legu()
        except Exception as exc:  # noqa: BLE001 — 上游页面/WAF 失败如实记录
            return False, (
                f"stock_market_activity_legu 调用失败：{type(exc).__name__}: {exc}"
                "（乐咕 WAF/登录墙属外部阻塞，见 DEP-AKSHARE-121 T3 记录）"
            )
        rows = len(df) if df is not None else 0
        if df is not None and rows:
            print(df.to_string(index=False))
        return rows == 12, f"stock_market_activity_legu 返回 {rows} 行（期望 12 行 item/value）"

    def check_notice_window():
        df = ak.stock_notice_report()
        rows = len(df) if df is not None else 0
        if not rows or "公告日期" not in df.columns:
            return False, f"stock_notice_report 返回空或缺少「公告日期」列（rows={rows}）"
        dates = pd.to_datetime(df["公告日期"], errors="coerce").dropna()
        if dates.empty:
            return False, "stock_notice_report 公告日期全部无法解析"
        min_d, max_d = dates.min().date(), dates.max().date()
        print(df.head(3).to_string(index=False))
        stale_default = date(2022, 5, 11)
        near = abs((today - max_d).days) <= 366
        ok = rows > 0 and min_d > stale_default and near
        return ok, (
            f"stock_notice_report 不传 date：{rows} 行，公告日期 {min_d} ~ {max_d}"
            f"（旧默认窗口 {stale_default} 已切换：{min_d > stale_default}；近端：{near}）"
        )

    def check_index_tx_volume():
        df = ak.index_zh_daily_tx(symbol="sh000001")
        cols = list(df.columns)
        if cols != INDEX_TX_COLUMNS:
            return False, f"index_zh_daily_tx 列结构异常：{cols}（期望 {INDEX_TX_COLUMNS}）"
        if df.empty:
            return False, "index_zh_daily_tx 返回空表"
        tail = df.tail(3).copy()
        tail["volume(手)=volume/100"] = tail["volume"].astype(float) / 100.0
        print(tail.to_string(index=False))
        last = df.iloc[-1]
        volume_ok = float(last["volume"]) > 0
        amount_ok = float(last["amount"]) > 0
        return volume_ok and amount_ok, (
            f"index_zh_daily_tx 8 列；最新 {last['date']} volume={last['volume']} 股"
            f" → /100={float(last['volume']) / 100.0:.0f} 手；amount={last['amount']} 元"
        )

    def check_calendar():
        df = ak.calendar_trade_date_hist_sina()
        if df is None or df.empty or "trade_date" not in df.columns:
            return False, "calendar_trade_date_hist_sina 返回空或缺少 trade_date 列"
        dates = pd.to_datetime(df["trade_date"], errors="coerce").dropna()
        min_d, max_d = dates.min().date(), dates.max().date()
        year = today.year
        year_days = int((dates.dt.year == year).sum())
        from tradex.data_sources.akshare_fetchers import fetch_trading_calendar

        jan = fetch_trading_calendar(year, 1)
        dec = fetch_trading_calendar(year, 12)
        covered = max_d >= date(year, 12, 31)
        ok = covered and year_days > 0 and len(jan) > 0 and len(dec) > 0
        return ok, (
            f"清单 {len(df)} 行，{min_d} ~ {max_d}；{year} 年 {year_days} 个交易日；"
            f"fetch_trading_calendar({year},1)={len(jan)} 行 / ({year},12)={len(dec)} 行"
            f"（覆盖到年末：{covered}）"
        )

    _run_section("21 个新名 hasattr", check_new_names)
    _run_section("legu 情绪 12 行", check_legu)
    _run_section("公告默认窗口（stock_notice_report）", check_notice_window)
    _run_section("指数成交量口径（index_zh_daily_tx）", check_index_tx_volume)
    _run_section("交易日历覆盖（V7）", check_calendar)

    print()
    if _failures:
        print(f"结论：FAIL（{_failures} 项未过）——按上方明细排查；外部阻塞（WAF/限流）与代码缺陷须区分记录")
        return 1
    print("结论：PASS（21 个新名 + 5 项抽样全通）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
