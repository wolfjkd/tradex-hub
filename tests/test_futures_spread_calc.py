"""价差口径纯函数测试（SPREAD-02）：合成公式 / pair 归一化 / 统计口径。

口径真源：便携版 `F:\\IC-IM价差监控-便携版\\spread_ic_im\\build_data.py` 逐字移植
（防倒挂公式、round(…, 1)、样本 stdev、p20/p80 取法、pct_now 分母含当日）。
表驱动为主，只测外部行为（输入日 K → 输出合成价差 / 统计值），不测内部调用图。

时间敏感口径（AGENTS.md §4）：手工用例全部使用已过去的历史日期。
"""

from __future__ import annotations

import math

import pytest
from tradex.service import futures_spread_service as svc


def _bar(date, o, h, l, c):
    return {"date": date, "open": o, "high": h, "low": l, "close": c}


# ── normalize_pair：固定序归一化（IF<IH<IC<IM）─────────────────────

class TestNormalizePair:
    @pytest.mark.parametrize("raw, expected", [
        ("IC-IM", "IC-IM"),
        ("IM-IC", "IC-IM"),       # 乱序 → 固定序
        ("ic-im", "IC-IM"),       # 小写
        ("if-ih", "IF-IH"),
        ("im-if", "IF-IM"),
        (" IC - IM ", "IC-IM"),   # 空白容忍
        ("IH_IC", "IH-IC"),       # 下划线容忍
    ])
    def test_valid(self, raw, expected):
        assert svc.normalize_pair(raw) == expected

    @pytest.mark.parametrize("raw", ["", "IC", "IC-IM-IF", "IC-RB", "RB-AU", "IC-IC", "XX-YY"])
    def test_invalid_raises(self, raw):
        with pytest.raises(ValueError, match="组合"):
            svc.normalize_pair(raw)


# ── synthesize_spread_bar：防倒挂公式逐字移植 ─────────────────────

class TestSynthesizeSpreadBar:
    def test_plain_case(self):
        a = _bar(20240315, 100.0, 110.0, 90.0, 105.0)
        b = _bar(20240315, 60.0, 70.0, 50.0, 65.0)
        # 开 40 / 收 40 / 高 max(40,40,40)=40 / 低 min(40,40,40)=40
        assert svc.synthesize_spread_bar(a, b) == {
            "date": 20240315, "open": 40.0, "high": 40.0, "low": 40.0, "close": 40.0,
            "a_close": 105.0, "b_close": 65.0,
        }

    def test_inverted_high_low_clamped(self):
        """A高−B高 与 A低−B低 均被开/收钳位（防高低价倒挂）。"""
        a = _bar(20240318, 100.0, 105.0, 95.0, 102.0)
        b = _bar(20240318, 60.0, 68.0, 52.0, 64.0)
        # 开 40 / 收 38 / A高−B高=37 <开 → 高=40；A低−B低=43 >收 → 低=38
        bar = svc.synthesize_spread_bar(a, b)
        assert bar["open"] == 40.0 and bar["close"] == 38.0
        assert bar["high"] == 40.0 and bar["low"] == 38.0

    def test_negative_spread(self):
        """价差为负（A 弱于 B）同样成立。"""
        a = _bar(20240319, 100.0, 104.0, 98.0, 98.0)
        b = _bar(20240319, 130.0, 140.0, 125.0, 140.0)
        # 开 -30 / 收 -42 / 高 max(104-140=-36, -30, -42)=-30 / 低 min(98-125=-27,…)=-42
        bar = svc.synthesize_spread_bar(a, b)
        assert bar == {"date": 20240319, "open": -30.0, "high": -30.0,
                       "low": -42.0, "close": -42.0, "a_close": 98.0, "b_close": 140.0}

    def test_rounding_one_decimal(self):
        """round(…, 1) 与便携版一致（便携版逐字段 round 1 位）。"""
        a = _bar(20240320, 4050.15, 4060.25, 4040.35, 4055.45)
        b = _bar(20240320, 605.02, 608.08, 602.01, 606.06)
        bar = svc.synthesize_spread_bar(a, b)
        assert bar["open"] == 3445.1
        assert bar["close"] == round(4055.45 - 606.06, 1)


class TestSynthesizeSpreadBars:
    def test_intersection_and_order(self):
        """只取两腿共同交易日，输出按日期升序。"""
        a = [_bar(20240101, 10, 11, 9, 10.5), _bar(20240102, 11, 12, 10, 11.5),
             _bar(20240103, 12, 13, 11, 12.5)]
        b = [_bar(20240102, 1, 2, 0.5, 1.5), _bar(20240103, 2, 3, 1, 2.5),
             _bar(20240104, 3, 4, 2, 3.5)]
        bars = svc.synthesize_spread_bars(a, b)
        assert [x["date"] for x in bars] == [20240102, 20240103]
        assert bars[0]["close"] == 10.0  # 11.5-1.5
        assert bars[1]["close"] == 10.0  # 12.5-2.5

    def test_empty_leg(self):
        assert svc.synthesize_spread_bars([], [_bar(20240101, 1, 2, 0.5, 1.5)]) == []
        assert svc.synthesize_spread_bars([], []) == []


# ── compute_spread_stats：统计口径 ───────────────────────────────

class TestComputeSpreadStatsBasics:
    def _bars_from_closes(self, closes, start=20240101):
        # 开=高=低=收（统计只看收，合成口径另有用例锁）
        return [_bar(start + i, c, c, c, c) for i, c in enumerate(closes)]

    def test_four_bars_hand_computed(self):
        closes = [10.0, 11.0, 13.0, 12.4]
        s = svc.compute_spread_stats(self._bars_from_closes(closes))
        assert s["n"] == 4 and s["last"] == 12.4
        assert s["mean"] == 11.6
        assert s["std"] == 1.4          # 样本 stdev 1.3565 → round 1.4
        assert s["band"]["upper"] == 13.0 and s["band"]["lower"] == 10.2
        # 日变动 [1.0, 2.0, -0.6] 样本 stdev 1.3115 × √244 = 20.49 → 20.5
        assert s["vol"] == 20.5
        assert s["ma20"][3] is None     # 窗口不足 → None（诚实缺省）
        assert s["rolling"]["mean"] == [None, None, None, None]

    def test_ma_series_values(self):
        closes = [float(i) for i in range(1, 51)]  # 1.0 .. 50.0
        s = svc.compute_spread_stats(self._bars_from_closes(closes))
        assert s["ma20"][18] is None
        assert s["ma20"][19] == 10.5    # mean(1..20)
        assert s["ma20"][-1] == 40.5    # mean(31..50)
        assert all(v is None for v in s["ma60"])
        assert all(v is None for v in s["ma250"])

    def test_percentiles_ten_bars(self):
        closes = [float(i) for i in range(1, 11)]
        s = svc.compute_spread_stats(self._bars_from_closes(closes))
        # p20 = sorted[2] = 3.0；p80 = sorted[8] = 9.0（便携版取法逐字移植）
        assert s["p20"] == 3.0 and s["p80"] == 9.0
        assert s["pct_now"] == 100.0    # 收盘=全史最大 → 100%
        assert s["vol"] == 0.0          # 等差序列日变动恒 1.0 → stdev 0

    def test_pct_now_midrank(self):
        closes = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 4.5]
        s = svc.compute_spread_stats(self._bars_from_closes(closes))
        assert s["pct_now"] == 50.0     # ≤4.5 的占 5/10

    def test_rolling_window_override(self):
        closes = [float(i) for i in range(1, 11)]
        s = svc.compute_spread_stats(self._bars_from_closes(closes), rolling_window=5)
        assert s["rolling"]["window"] == 5
        assert s["rolling"]["mean"][3] is None
        assert s["rolling"]["mean"][4] == 3.0           # mean(1..5)
        assert s["rolling"]["mean"][-1] == 8.0          # mean(6..10)
        # 样本 stdev(1..5)=1.5811 → 1.6；上轨 3.0+1.5811=4.6 / 下轨 1.4
        assert s["rolling"]["std"][4] == 1.6
        assert s["rolling"]["upper"][4] == 4.6
        assert s["rolling"]["lower"][4] == 1.4

    def test_empty_bars(self):
        """空输入 → 全 None / 空序列的诚实空态，不抛。"""
        s = svc.compute_spread_stats([])
        assert s["n"] == 0 and s["mean"] is None and s["band"] is None
        assert s["ma20"] == [] and s["rolling"]["mean"] == []

    def test_single_bar(self):
        s = svc.compute_spread_stats(self._bars_from_closes([7.0]))
        assert s["n"] == 1 and s["std"] is None and s["vol"] is None and s["band"] is None
        assert s["mean"] == 7.0 and s["last"] == 7.0

    def test_annualization_factor(self):
        """年化波动 = 日变动样本 stdev × √244（244 系数逐字移植）。"""
        closes = [10.0, 12.0, 10.0, 14.0]  # diffs [2.0, -2.0, 4.0]
        s = svc.compute_spread_stats(self._bars_from_closes(closes))
        # 样本方差 = (0.6667² + 3.3333² + 2.6667²) / 2 = 28/3
        expect = round(math.sqrt(28 / 3) * math.sqrt(244), 1)
        assert s["vol"] == expect
