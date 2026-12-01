"""价差日 K 数据通道测试（SPREAD-01 循迹弹）。

覆盖三层：
  1. 主源 `cffex_fetchers.fetch_futures_daily_bars`（mock 7727 客户端）
  2. 备用源 `futures_daily_backup`（mock HTTP 文本，不打真实网络）
  3. service 层双源容灾链 `futures_spread_service.daily_bars`（mock 三个取数函数）

时间敏感口径（AGENTS.md §4）：mock 数据全部使用已过去的历史日期，不写死未来日期。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tradex.data_sources import cffex_fetchers, futures_daily_backup
from tradex.service import futures_spread_service as svc


# ── 主源 7727：fetch_futures_daily_bars ─────────────────────────

def _bar(y, mo, d, o, h, l, c, trade=100):
    return SimpleNamespace(year=y, month=mo, day=d, open=o, high=h, low=l,
                           close=c, trade=trade, position=1, amount=1e-40)


@pytest.fixture(autouse=True)
def _reset_ex_state():
    """每条用例前后清空 7727 单例与判死窗口（状态是进程级的，先例同款）。"""
    cffex_fetchers.reset_client()
    cffex_fetchers._dead_until = 0.0
    yield
    cffex_fetchers.reset_client()
    cffex_fetchers._dead_until = 0.0


class TestCffexDailyBars:
    def test_parses_full_ohlc(self, monkeypatch):
        """平铺字段 → date/open/high/low/close/volume 六键齐全，升序。"""
        monkeypatch.setattr(cffex_fetchers, "_fetch_daily_bars_raw", lambda *a: [
            _bar(2026, 11, 27, 3862.0, 4084.8, 3848.6, 4075.0, trade=159665),
            _bar(2026, 11, 30, 4050.0, 4099.4, 4012.8, 4082.6, trade=112315),
        ])
        bars = cffex_fetchers.fetch_futures_daily_bars("IFL0", 5)
        assert [b["date"] for b in bars] == [20261127, 20261130]
        assert bars[1] == {
            "date": 20261130, "open": 4050.0, "high": 4099.4,
            "low": 4012.8, "close": 4082.6, "volume": 112315.0,
        }
        # 实测 amount 为坏浮点，不出该字段（口径见 docstring）
        assert "amount" not in bars[0]

    def test_drops_incomplete_bar(self, monkeypatch):
        """OHLC 任一价 ≤0（如缺开仓价的坏 bar）整条剔除。"""
        monkeypatch.setattr(cffex_fetchers, "_fetch_daily_bars_raw", lambda *a: [
            _bar(2026, 11, 26, 0.0, 3888.4, 3830.0, 3849.8),   # open 缺
            _bar(2026, 11, 27, 3862.0, 4084.8, 3848.6, 4075.0),
        ])
        bars = cffex_fetchers.fetch_futures_daily_bars("ICL0", 5)
        assert [b["date"] for b in bars] == [20261127]

    def test_upstream_failure_returns_empty(self, monkeypatch):
        """上游失败（call 重试耗尽返回 None）→ []（缺数语义，不抛）。"""
        monkeypatch.setattr(cffex_fetchers, "call", lambda fn: None)
        assert cffex_fetchers.fetch_futures_daily_bars("IML0", 5) == []

    def test_daily_points_behavior_preserved(self, monkeypatch):
        """重构回归：fetch_futures_daily_points 语义不变（仅要求 close>0）。"""
        monkeypatch.setattr(cffex_fetchers, "_fetch_daily_bars_raw", lambda *a: [
            _bar(2026, 11, 26, 0.0, 3888.4, 3830.0, 3849.8),   # open 缺但 close>0 → points 保留
            _bar(2026, 11, 27, 3862.0, 4084.8, 3848.6, 0.0),   # close 缺 → points 剔除
        ])
        assert cffex_fetchers.fetch_futures_daily_points("IFL0", 5) == [(20261126, 3849.8)]


# ── 备用源：futures_daily_backup（mock HTTP，不打真实网络） ────────

SINA_JSONP_DICT = (
    'var _=(['
    '{"d":"2026-11-27","o":"4050.000","h":"4099.400","l":"4012.800","c":"4082.600","v":"112315","p":"167494","s":"0.000"},'
    '{"d":"2026-11-30","o":"4060.0","h":"4077.4","l":"4044.0","c":"4059.8","v":"32661","p":"170000","s":"0.000"}'
    ']);'
)
SINA_JSONP_LIST = (
    'var _=(['
    '["2026-11-27","4050.000","4099.400","4012.800","4082.600","112315","167494","0.000"],'
    '["2026-11-30","4060.0","4077.4","4044.0","4059.8","32661","170000","0.000"]'
    ']);'
)
# 东财 fut 行序：日期,开,收,高,低,量,额（收在高前）
EM_JSON = (
    '{"data":{"klines":['
    '"2026-11-27,4050.0,4082.6,4099.4,4012.8,112315,39821329020.0",'
    '"2026-11-30,4060.0,4059.8,4077.4,4044.0,32661,14322546780.0"'
    ']}}'
)


class TestSinaBackup:
    def test_dict_rows(self, monkeypatch):
        monkeypatch.setattr(futures_daily_backup, "_http_text",
                            lambda url, referer, **kw: SINA_JSONP_DICT)
        bars = futures_daily_backup.fetch_sina_futures_daily("IC0")
        assert [b["date"] for b in bars] == [20261127, 20261130]
        assert bars[0]["close"] == 4082.6 and bars[0]["volume"] == 112315.0

    def test_list_rows(self, monkeypatch):
        """旧形态 list 行按位置解（日期,开,高,低,收,量,…）。"""
        monkeypatch.setattr(futures_daily_backup, "_http_text",
                            lambda url, referer, **kw: SINA_JSONP_LIST)
        bars = futures_daily_backup.fetch_sina_futures_daily("IM")
        assert bars[1] == {"date": 20261130, "open": 4060.0, "high": 4077.4,
                           "low": 4044.0, "close": 4059.8, "volume": 32661.0}

    def test_symbol_norm_and_url(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(futures_daily_backup, "_http_text",
                            lambda url, referer, **kw: seen.update(url=url) or SINA_JSONP_DICT)
        futures_daily_backup.fetch_sina_futures_daily("ic")
        assert "symbol=IC0" in seen["url"]

    def test_empty_raises(self, monkeypatch):
        """空数据抛出（抛出语义——吞成空表 = 降级链失效）。"""
        monkeypatch.setattr(futures_daily_backup, "_http_text",
                            lambda url, referer, **kw: "var _=([]);")
        with pytest.raises(RuntimeError):
            futures_daily_backup.fetch_sina_futures_daily("IC0")

    def test_http_retry_exhausted_raises(self, monkeypatch):
        """HTTP 重试耗尽抛 RuntimeError（退避 2 次后不裸抛底层异常）。"""
        sleeps: list[float] = []
        monkeypatch.setattr(futures_daily_backup.time, "sleep", sleeps.append)
        monkeypatch.setattr(
            futures_daily_backup.urllib.request, "build_opener",
            lambda *_a, **_kw: SimpleNamespace(
                open=lambda req, timeout: (_ for _ in ()).throw(OSError("conn refused"))
            ),
        )
        with pytest.raises(RuntimeError, match="重试 2 次") as exc_info:
            futures_daily_backup._http_text("https://x/", "https://r/", retries=2)
        assert isinstance(exc_info.value.__cause__, OSError)
        assert "conn refused" in str(exc_info.value.__cause__)  # 异常链保留真因（硬约定 6）
        assert sleeps == [2.0]  # 重试 2 次 → 首败后退避 1 次（2s）

    def test_unknown_product_raises(self):
        with pytest.raises(RuntimeError, match="不支持的股指期货品种"):
            futures_daily_backup.fetch_sina_futures_daily("RB0")


class TestEmBackup:
    def test_fut_row_order(self, monkeypatch):
        """fut 行序=日期,开,收,高,低,量,额：收盘取 p[2]、高 p[3]、低 p[4]。"""
        monkeypatch.setattr(futures_daily_backup, "_http_text",
                            lambda url, referer, **kw: EM_JSON)
        bars = futures_daily_backup.fetch_em_futures_daily("IC")
        assert bars[0] == {"date": 20261127, "open": 4050.0, "high": 4099.4,
                           "low": 4012.8, "close": 4082.6, "volume": 112315.0}

    def test_secid_mapping(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(futures_daily_backup, "_http_text",
                            lambda url, referer, **kw: seen.update(url=url) or EM_JSON)
        futures_daily_backup.fetch_em_futures_daily("IM0")
        assert "secid=220.IMM0" in seen["url"]

    def test_empty_raises(self, monkeypatch):
        monkeypatch.setattr(futures_daily_backup, "_http_text",
                            lambda url, referer, **kw: '{"data":null}')
        with pytest.raises(RuntimeError, match="返回空数据"):
            futures_daily_backup.fetch_em_futures_daily("IC")

    def test_unknown_product_raises(self):
        with pytest.raises(RuntimeError, match="不支持的股指期货品种"):
            futures_daily_backup.fetch_em_futures_daily("AU0")


# ── service 层：双源容灾链 ────────────────────────────────────────

def _tq_bars(n=2):
    return [{"date": 20261127 + i, "open": 1.0 + i, "high": 2.0, "low": 0.5,
             "close": 1.5 + i, "volume": 100.0} for i in range(n)]


def _http_bars(n=2):
    return [{"date": 20261127 + i, "open": 3.0, "high": 4.0, "low": 2.5,
             "close": 3.5, "volume": 200.0} for i in range(n)]


class TestDailyBarsFallbackChain:
    def test_primary_success(self, monkeypatch):
        monkeypatch.setattr(cffex_fetchers, "fetch_futures_daily_bars",
                            lambda code, count: _tq_bars())
        r = svc.daily_bars("IC")
        assert r["ok"] and r["source"] == "tq" and r["product"] == "IC"
        assert len(r["bars"]) == 2

    def test_primary_empty_falls_to_sina(self, monkeypatch):
        """主源空 → 自动降级新浪。"""
        monkeypatch.setattr(cffex_fetchers, "fetch_futures_daily_bars",
                            lambda code, count: [])
        monkeypatch.setattr(futures_daily_backup, "fetch_sina_futures_daily",
                            lambda sym: _http_bars())
        r = svc.daily_bars("IM")
        assert r["ok"] and r["source"] == "sina"

    def test_primary_and_sina_fail_falls_to_em(self, monkeypatch):
        """主源+新浪失败 → 降级东财。"""
        monkeypatch.setattr(cffex_fetchers, "fetch_futures_daily_bars",
                            lambda code, count: [])
        def _sina_fail(sym):
            raise RuntimeError("sina down")
        monkeypatch.setattr(futures_daily_backup, "fetch_sina_futures_daily", _sina_fail)
        monkeypatch.setattr(futures_daily_backup, "fetch_em_futures_daily",
                            lambda sym: _http_bars(1))
        r = svc.daily_bars("IH")
        assert r["ok"] and r["source"] == "eastmoney" and len(r["bars"]) == 1

    def test_all_sources_fail_returns_error_object(self, monkeypatch):
        """三源全失败 → 明确错误对象（不抛裸异常，含各源失败原因）。"""
        monkeypatch.setattr(cffex_fetchers, "fetch_futures_daily_bars",
                            lambda code, count: (_ for _ in ()).throw(RuntimeError("tq down")))
        def _fail(sym):
            raise RuntimeError("http down")
        monkeypatch.setattr(futures_daily_backup, "fetch_sina_futures_daily", _fail)
        monkeypatch.setattr(futures_daily_backup, "fetch_em_futures_daily", _fail)
        r = svc.daily_bars("IF")
        assert r["ok"] is False
        assert "tq(tq down)" in r["reason"] and "http down" in r["reason"]

    def test_backup_truncated_to_count(self, monkeypatch):
        """备用源回全史 → 截尾到 count（与主源 count 语义对齐）。"""
        monkeypatch.setattr(cffex_fetchers, "fetch_futures_daily_bars", lambda code, count: [])
        monkeypatch.setattr(futures_daily_backup, "fetch_sina_futures_daily",
                            lambda sym: _http_bars(10))
        r = svc.daily_bars("IC", count=3)
        assert r["ok"] and len(r["bars"]) == 3

    def test_unknown_product(self):
        r = svc.daily_bars("XX")
        assert r["ok"] is False and "未知品种" in r["reason"]

    def test_four_products_known(self):
        """工单验收：IF/IH/IC/IM 四品种均在通道覆盖内（品种真源表单一来源）。"""
        ids = {p["id"] for p in svc.PRODUCTS}
        assert ids == {"IF", "IH", "IC", "IM"}
