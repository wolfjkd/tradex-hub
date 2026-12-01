"""价差统计层完整化测试（SPREAD-05）：直方图动态分箱 + 换月跳空/涨跌停封板标记。

口径真源（工单 05 + SPEC 拍板②③）：
  - 直方图：全历史 min~max 均匀 20 箱，箱宽 ≥ 品种最小变动单位（股指 0.2）；
  - 跳空：月份 ∈ {3,6,9,12} 且 |单日价差变动| ≥ 3 × 滚动 244 日价差日变动 stdev；
  - 封板：任一腿收盘=当日最高且涨幅 ≥9% 涨停 / 收盘=当日最低且跌幅 ≤−9% 跌停
    （便携版 build_data.py 逐字移植，任一腿封板 → 当日价差不可交易）。
表驱动为主，只测外部行为（输入日 K/腿数据 → 输出标记集合）。

时间敏感口径（AGENTS.md §4）：手工用例全部使用已过去的历史日期。
"""

from __future__ import annotations

import statistics

from tradex.service import futures_spread_service as svc

# ── 直方图动态分箱（拍板③）───────────────────────────────────────


class TestComputeHistogram:
    def test_uniform_20_bins_counts_sum_to_n(self):
        closes = [float(i) for i in range(0, 200, 2)]  # 0~198，100 个样本
        h = svc.compute_histogram(closes)
        assert len(h["bins"]) == 20
        assert h["width"] == (198.0 - 0.0) / 20
        assert sum(b["count"] for b in h["bins"]) == 100
        assert h["total"] == 100

    def test_bin_membership_right_closed(self):
        """每箱计数 = [x0, x1) 内样本数，最右箱右端闭合（max 归末箱）。"""
        closes = [-100.0, -50.0, 0.0, 50.0, 99.9, 100.0]
        h = svc.compute_histogram(closes)
        lo, w = h["bins"][0]["x0"], h["width"]
        for i, b in enumerate(h["bins"]):
            x0, x1 = b["x0"], b["x1"]
            assert x0 == lo + i * w and x1 == lo + (i + 1) * w
            if i < len(h["bins"]) - 1:
                exp = sum(1 for c in closes if x0 <= c < x1)
            else:
                exp = sum(1 for c in closes if c >= x0)  # 末箱含 max
            assert b["count"] == exp

    def test_cur_index_is_last_close_bin(self):
        closes = [float(i) for i in range(40)]
        h = svc.compute_histogram(closes)
        last = closes[-1]
        assert h["cur_index"] == min(int((last - min(closes)) // h["width"]), 19)

    def test_min_tick_width_floor(self):
        """箱宽不低于股指最小变动单位 0.2（窄幅组合按 0.2 兜底再均分）。"""
        closes = [0.0, 0.1, 0.2, 0.3, 1.0]  # 极差 1.0，1.0/20=0.05 → 抬到 0.2
        h = svc.compute_histogram(closes)
        assert h["width"] == 0.2
        assert sum(b["count"] for b in h["bins"]) == 5

    def test_degenerate_constant_series_single_bin(self):
        """水平价差（max == min）→ 单值箱，箱宽 = 最小变动单位。"""
        h = svc.compute_histogram([50.0, 50.0, 50.0])
        assert len(h["bins"]) == 1
        assert h["bins"][0]["count"] == 3
        assert h["width"] == 0.2
        assert h["cur_index"] == 0

    def test_empty_and_single_sample(self):
        assert svc.compute_histogram([]) == {
            "bins": [], "width": 0.0, "total": 0, "cur_index": -1}
        h = svc.compute_histogram([42.0])
        assert h["bins"] == [] and h["total"] == 1 and h["cur_index"] == -1

    def test_stats_embeds_hist(self):
        """compute_spread_stats 透出 hist（端点直方图计数单一口径真源）。"""
        bars = [{"date": 20240101 + i, "close": c} for i, c in enumerate(range(60))]
        s = svc.compute_spread_stats(bars)
        assert s["hist"]["total"] == 60
        assert sum(b["count"] for b in s["hist"]["bins"]) == 60


# ── 换月跳空标记（拍板②）────────────────────────────────────────


def _seq_bars(dates, closes):
    return [{"date": d, "close": c} for d, c in zip(dates, closes)]


def _dates_from(start, n):
    """从 start 起连续 n 个自然日 → YYYYMMDD int（手工用例全部历史日期）。"""
    from datetime import date, timedelta
    d0 = date(start[0], start[1], start[2])
    return [int((d0 + timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)]


class TestDetectJumpMarkers:
    @staticmethod
    def _alt_series(n_diffs, jump_chg, start=(2024, 7, 20)):
        """n_diffs 个 ±1 交替日变动 + 末日 jump_chg 跳变；末日落在换月季
        （2024-07-20 + 61 日 = 2024-09-19，9 月 ∈ {3,6,9,12}）。"""
        closes = [100.0]
        for i in range(1, n_diffs + 1):
            closes.append(closes[-1] + (1.0 if i % 2 else -1.0))
        closes.append(closes[-1] + jump_chg)
        return _seq_bars(_dates_from(start, len(closes)), closes)

    def test_month_filter(self):
        """月份 ∉ {3,6,9,12} 不标，即使变动巨大。"""
        closes = [100.0]
        for i in range(1, 40):
            closes.append(closes[-1] + (1.0 if i % 2 else -1.0))
        closes.append(closes[-1] + 500.0)
        marks = svc.detect_jump_markers(
            _seq_bars(_dates_from((2024, 4, 20), 40) + [20240615], closes))
        assert [m["date"] for m in marks] == [20240615]
        # 同样数据把末日挪到 2 月（非换月季）→ 不标
        assert svc.detect_jump_markers(
            _seq_bars(_dates_from((2024, 4, 20), 40) + [20240215], closes)) == []

    def test_threshold_three_sigma(self):
        """|chg| ≥ 3×窗口σ 才标；阈值 = 3 × 跳变日前序日变动样本 stdev。"""
        bars = self._alt_series(60, 4.0)
        marks = svc.detect_jump_markers(bars)
        assert len(marks) == 1
        m = marks[0]
        win = [round(bars[i]["close"] - bars[i - 1]["close"], 1)
               for i in range(1, len(bars) - 1)]  # 跳变日前序变动（不含跳变日本身）
        assert m["threshold"] == round(3 * statistics.stdev(win), 1)
        assert m["type"] == "jump" and m["chg"] == 4.0
        assert m["date"] == bars[-1]["date"]

    def test_sub_threshold_not_marked(self):
        assert svc.detect_jump_markers(self._alt_series(60, 2.0)) == []

    def test_window_insufficient_honest_skip(self):
        """窗口样本 < 30 → 统计语境不足，诚实不标（宁缺勿错）。"""
        bars = _seq_bars([20240304, 20240305, 20240306, 20240307],
                         [100.0, 110.0, 90.0, 200.0])
        assert svc.detect_jump_markers(bars) == []

    def test_zero_sigma_window_not_marked(self):
        """窗口零波动（σ=0）无统计语境 → 不标（避免 0 阈值全员中招）。"""
        closes = [100.0] * 40 + [150.0]
        dates = _dates_from((2024, 4, 20), 40) + [20240615]  # 末日 6 月换月季
        assert svc.detect_jump_markers(_seq_bars(dates, closes)) == []

    def test_first_bar_never_marked(self):
        assert svc.detect_jump_markers(
            _seq_bars([20240603, 20240604], [100.0, 500.0])) == []

    def test_empty_bars(self):
        assert svc.detect_jump_markers([]) == []


# ── 涨跌停封板标记（直接移植）────────────────────────────────────


def _leg(a_h, a_l, a_c, b_h, b_l, b_c):
    return {"a_high": a_h, "a_low": a_l, "a_close": a_c,
            "b_high": b_h, "b_low": b_l, "b_close": b_c}


class TestDetectLimitMarkers:
    @staticmethod
    def _bars(dates, closes):
        return [{"date": d, "close": c} for d, c in zip(dates, closes)]

    def test_leg_a_limit_up(self):
        """A 腿收盘=当日最高且涨幅 ≥9% → 涨停封板。"""
        bars = self._bars([20240304, 20240305], [40.0, 50.0])
        legs = {20240304: _leg(100.0, 95.0, 100.0, 60.0, 58.0, 60.0),
                20240305: _leg(110.0, 105.0, 110.0, 60.0, 58.0, 60.0)}  # 收=高，+10%
        marks = svc.detect_limit_markers(bars, legs)
        assert len(marks) == 1
        assert marks[0]["type"] == "limit" and marks[0]["side"] == "up"
        assert marks[0]["date"] == 20240305

    def test_nine_pct_boundary_inclusive(self):
        """涨幅恰为 9% 即判涨停（≥ 语义）。"""
        bars = self._bars([20240603, 20240604], [40.0, 40.5])
        legs = {20240603: _leg(100.0, 95.0, 100.0, 60.0, 58.0, 60.0),
                20240604: _leg(109.0, 105.0, 109.0, 60.0, 58.0, 60.0)}  # 恰 +9%
        assert svc.detect_limit_markers(bars, legs)

    def test_close_not_high_no_mark(self):
        """收盘 ≠ 当日最高 → 不判涨停（封板定义要求收盘=最高）。"""
        bars = self._bars([20240902, 20240903], [40.0, 50.0])
        legs = {20240902: _leg(100.0, 95.0, 100.0, 60.0, 58.0, 60.0),
                20240903: _leg(112.0, 105.0, 110.0, 60.0, 58.0, 60.0)}  # 高≠收
        assert svc.detect_limit_markers(bars, legs) == []

    def test_leg_b_limit_down(self):
        """B 腿收盘=当日最低且跌幅 ≤−9% → 跌停封板。"""
        bars = self._bars([20241202, 20241203], [40.0, 30.0])
        legs = {20241202: _leg(100.0, 95.0, 100.0, 60.0, 60.0, 60.0),
                20241203: _leg(100.0, 95.0, 100.0, 58.0, 54.0, 54.0)}  # 收=低，−10%
        marks = svc.detect_limit_markers(bars, legs)
        assert marks[0]["side"] == "down" and marks[0]["date"] == 20241203

    def test_missing_leg_data_honest_skip(self):
        """腿级数据缺当日或缺前日 → 诚实跳过，不伪造标记。"""
        bars = self._bars([20240304, 20240305, 20240306], [40.0, 50.0, 50.0])
        legs = {20240304: _leg(100.0, 95.0, 100.0, 60.0, 58.0, 60.0),
                20240306: _leg(110.0, 105.0, 110.0, 60.0, 58.0, 60.0)}  # 缺 05
        assert svc.detect_limit_markers(bars, legs) == []

    def test_both_directions_up_precedence(self):
        """A 涨停 + B 跌停同日（极端对撞）→ 侧别承便携版 up 优先。"""
        bars = self._bars([20240304, 20240305], [40.0, 20.0])
        legs = {20240304: _leg(100.0, 100.0, 100.0, 100.0, 100.0, 100.0),
                20240305: _leg(110.0, 110.0, 110.0, 100.0, 90.0, 90.0)}
        marks = svc.detect_limit_markers(bars, legs)
        assert marks[0]["side"] == "up"

    def test_first_bar_never_marked(self):
        bars = self._bars([20240305], [40.0])
        legs = {20240305: _leg(110.0, 105.0, 110.0, 60.0, 58.0, 60.0)}
        assert svc.detect_limit_markers(bars, legs) == []

    def test_empty_bars(self):
        assert svc.detect_limit_markers([], {}) == []


# ── markers 组装（跳空 + 封板合并，按日期升序）────────────────────


class TestBuildMarkers:
    def test_merged_sorted_by_date(self):
        closes = [100.0]
        for i in range(1, 39):
            closes.append(closes[-1] + (1.0 if i % 2 else -1.0))
        closes.append(closes[-1] + 500.0)  # 末日大跳（6 月）
        bars = _seq_bars(_dates_from((2024, 4, 20), 39) + [20240615], closes)
        legs = {b["date"]: _leg(float(c), c - 5.0, float(c), 60.0, 58.0, 60.0)
                for b, c in zip(bars, closes)}
        legs[20240615] = _leg(1000.0, 1000.0, 1000.0, 960.0, 960.0, 960.0)
        # 末日 A 腿巨涨且收=高 → 涨停；同日价差大跳 → 跳空
        marks = svc.build_markers(bars, legs)
        types = [m["type"] for m in marks]
        assert "jump" in types and "limit" in types
        assert marks == sorted(marks, key=lambda m: m["date"])
