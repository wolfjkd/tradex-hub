"""SPREAD-02 便携版同源对拍回归（工单验收：IC-IM 段数值一致）。

两层：
  1. fixture 层（永久回归）：`tests/fixtures/spread_icim_portable_sample.json`
     携带便携版 IC0/IM0 同源段最近 300 个交易日的腿数据 + 便携版公式预计算的
     期望值（合成价差逐根 + 统计标量），不依赖 F 盘、跨机可跑；
  2. 全历史对拍（本机实跑）：便携版全量 data.json 在场时对拍 1056 根逐根
     + 13 项统计标量；不在场则 skip（fixture 层已锁口径）。
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

import pytest
from tradex.service import futures_spread_service as svc

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "spread_icim_portable_sample.json"
PORTABLE_DATA = Path(r"F:\IC-IM价差监控-便携版\spread_ic_im\data")


def _legs(fixture):
    def rows(code):
        return [{"date": r[0], "open": r[1], "high": r[2], "low": r[3], "close": r[4]}
                for r in fixture["legs"][code]]
    return rows("IC"), rows("IM")


class TestPortableFixtureReplay:
    @pytest.fixture()
    def fixture(self):
        return json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_synthesized_bars_match_portable(self, fixture):
        """300 根合成价差与便携版公式逐根逐字段一致。"""
        ic, im = _legs(fixture)
        bars = svc.synthesize_spread_bars(ic, im)
        assert len(bars) == len(fixture["spread"]) == 300
        for got, exp in zip(bars, fixture["spread"]):
            assert [got["date"], got["open"], got["high"], got["low"], got["close"],
                    got["a_close"], got["b_close"]] == exp

    def test_stats_scalars_match_portable(self, fixture):
        """统计标量（mean/std/vol/MA/分位/当前分位/滚动端点）与便携版一致。"""
        ic, im = _legs(fixture)
        bars = svc.synthesize_spread_bars(ic, im)
        s = svc.compute_spread_stats(bars)
        e = fixture["stats"]
        assert s["n"] == e["n"]
        assert s["start"] == e["start"] and s["end"] == e["end"]
        assert s["last"] == e["last"]
        assert s["mean"] == e["mean"] and s["std"] == e["std"]
        assert s["vol"] == e["vol"]
        assert s["ma20"][-1] == e["ma20"]
        assert s["ma60"][-1] == e["ma60"]
        assert s["ma250"][-1] == e["ma250"]
        assert s["p20"] == e["p20"] and s["p80"] == e["p80"]
        assert s["pct_now"] == e["pct_now"]
        # 滚动 244 双轨（便携版无此轨，按预计算端点自锁）
        r = s["rolling"]
        assert r["mean"][e["rolling_first_idx"]] == e["rolling_first_mean"]
        assert r["std"][e["rolling_first_idx"]] == e["rolling_first_std"]
        assert r["mean"][e["rolling_first_idx"] - 1] is None
        assert r["mean"][-1] == e["rolling_last_mean"]
        assert r["std"][-1] == e["rolling_last_std"]


@pytest.fixture(scope="module")
def portable_data():
    data = json.loads((PORTABLE_DATA / "data.json").read_text(encoding="utf-8"))
    ic = {int(r["d"].replace("-", "")): r for r in
          json.loads((PORTABLE_DATA / "IC0.json").read_text(encoding="utf-8"))}
    im = {int(r["d"].replace("-", "")): r for r in
          json.loads((PORTABLE_DATA / "IM0.json").read_text(encoding="utf-8"))}
    return data, ic, im


@pytest.mark.skipif(not PORTABLE_DATA.is_dir(), reason="便携版数据仅本机在场")
class TestPortableFullHistoryReplay:
    """全历史对拍：便携版 build_data.py 同源段（1056 交易日）逐项对拍。"""

    def test_full_history_bars_and_stats(self, portable_data):
        data, ic, im = portable_data
        ic_bars = [{"date": d, "open": float(r["o"]), "high": float(r["h"]),
                    "low": float(r["l"]), "close": float(r["c"])} for d, r in sorted(ic.items())]
        im_bars = [{"date": d, "open": float(r["o"]), "high": float(r["h"]),
                    "low": float(r["l"]), "close": float(r["c"])} for d, r in sorted(im.items())]
        bars = svc.synthesize_spread_bars(ic_bars, im_bars)
        pbars = data["bars"]
        assert len(bars) == len(pbars) == data["stats"]["n"]
        for got, exp in zip(bars, pbars):
            # 便携版 bars 行 = [日期串, 开, 高, 低, 收, IC收, IM收]，取前 5 列对拍
            assert [got["date"], got["open"], got["high"], got["low"],
                    got["close"]] == [int(exp[0].replace("-", "")), *exp[1:5]]

        s = svc.compute_spread_stats(bars)
        p = data["stats"]
        assert s["mean"] == p["mean"]
        assert s["std"] == p["std"]
        assert s["vol"] == p["vol"]
        assert s["ma20"][-1] == p["ma20"]
        assert s["ma60"][-1] == p["ma60"]
        assert s["ma250"][-1] == p["ma250"]
        assert s["p20"] == p["p20"] and s["p80"] == p["p80"]
        assert s["pct_now"] == p["pctNow"]


# ── SPREAD-05：直方图 / 换月跳空 / 涨跌停封板 全链对拍 ─────────────────────────


def _legs_map(fixture):
    """fixture 腿数据 → 封板标记纯函数的腿级原料面（date → 腿 OHLC）。"""
    out = {}
    ic = {r[0]: r for r in fixture["legs"]["IC"]}
    im = {r[0]: r for r in fixture["legs"]["IM"]}
    for d in sorted(set(ic) & set(im)):
        a, b = ic[d], im[d]
        out[d] = {"a_high": round(float(a[2]), 1), "a_low": round(float(a[3]), 1),
                  "a_close": round(float(a[4]), 1),
                  "b_high": round(float(b[2]), 1), "b_low": round(float(b[3]), 1),
                  "b_close": round(float(b[4]), 1)}
    return out


def _portable_fixed_bins(closes, lo=-950.0, step=50.0):
    """便携版 build_data.py 固定分箱参照（-950~650 步长 50，仅对拍参照不通用化）。"""
    bins = []
    x = lo
    while x < 650:
        bins.append(0)
        x += step
    for v in closes:
        k = min(int((v - lo) // step), len(bins) - 1)
        if k >= 0:
            bins[k] += 1
    return bins


class TestPortableFixtureHistogramAndMarkers:
    """fixture 层（300 根采样）：直方图计数 + 封板标记全链。"""

    @pytest.fixture()
    def fixture(self):
        return json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_histogram_counts_sum_and_membership(self, fixture):
        """动态 20 箱：计数总和 = n，逐箱计数与独立重算一致。"""
        ic, im = _legs(fixture)
        bars = svc.synthesize_spread_bars(ic, im)
        closes = [b["close"] for b in bars]
        h = svc.compute_spread_stats(bars)["hist"]
        assert h["total"] == len(closes)
        assert sum(b["count"] for b in h["bins"]) == len(closes)
        n_bins = len(h["bins"])
        for i, b in enumerate(h["bins"]):
            if i < n_bins - 1:
                exp = sum(1 for c in closes if b["x0"] <= c < b["x1"])
            else:
                exp = sum(1 for c in closes if c >= b["x0"])  # 末箱右端闭合
            assert b["count"] == exp
        assert h["cur_index"] == min(
            int((closes[-1] - h["bins"][0]["x0"]) // h["width"]), n_bins - 1)

    def test_limit_markers_match_portable(self, fixture):
        """封板规则 = 便携版逐字移植：采样段内封板日与便携版判定一致。"""
        ic, im = _legs(fixture)
        bars = svc.synthesize_spread_bars(ic, im)
        marks = svc.detect_limit_markers(bars, _legs_map(fixture))
        assert len(marks) == 1  # 采样段（2025-09~2026-11）内便携版判定的唯一封板日
        assert marks[0]["type"] == "limit" and marks[0]["side"] == "up"

    def test_jump_threshold_differs_from_portable_150(self, fixture):
        """拍板②阈值（3×滚动σ）与便携版 150 点量级不同属预期——hub 标记逐个
        满足自身规则；便携版 150 点规则只作参照注记，不作一致性断言。"""
        bars = svc.synthesize_spread_bars(*_legs(fixture))
        marks = svc.detect_jump_markers(bars)
        closes = [b["close"] for b in bars]
        diffs = [round(closes[i] - closes[i - 1], 1) for i in range(1, len(closes))]
        for m in marks:
            i = next(k for k, b in enumerate(bars) if b["date"] == m["date"])
            assert (int(m["date"]) // 100) % 100 in svc._JUMP_MONTHS
            win = diffs[max(0, i - 1 - 244):i - 1]
            assert len(win) >= svc._JUMP_MIN_WINDOW
            assert abs(m["chg"]) >= 3 * statistics.stdev(win)
        # 便携版 150 点规则复算（参照面）
        portable = [i for i in range(1, len(bars))
                    if (int(bars[i]["date"]) // 100) % 100 in (3, 6, 9, 12)
                    and abs(diffs[i - 1]) >= 150]
        assert isinstance(portable, list)


@pytest.mark.skipif(not PORTABLE_DATA.is_dir(), reason="便携版数据仅本机在场")
class TestPortableFullHistoryHistogramAndMarkers:
    """全历史对拍（F 盘在场时）：直方图 + 封板 + 便携版跳空规则复算。"""

    def test_histogram_and_limit_markers_full_history(self, portable_data):
        data, ic, im = portable_data
        ic_bars = [{"date": d, "open": float(r["o"]), "high": float(r["h"]),
                    "low": float(r["l"]), "close": float(r["c"])} for d, r in sorted(ic.items())]
        im_bars = [{"date": d, "open": float(r["o"]), "high": float(r["h"]),
                    "low": float(r["l"]), "close": float(r["c"])} for d, r in sorted(im.items())]
        bars = svc.synthesize_spread_bars(ic_bars, im_bars)
        closes = [b["close"] for b in bars]
        h = svc.compute_spread_stats(bars)["hist"]
        assert sum(b["count"] for b in h["bins"]) == data["stats"]["n"] == 1056
        # 封板（规则与便携版逐字一致）：与便携版 data.json limits 逐项对拍
        legs = {}
        for d, r in sorted(ic.items()):
            if d not in im:
                continue  # 只取共同交易日（IM 2022-07 上市）
            b = im[d]
            legs[d] = {"a_high": round(float(r["h"]), 1), "a_low": round(float(r["l"]), 1),
                       "a_close": round(float(r["c"]), 1),
                       "b_high": round(float(b["h"]), 1), "b_low": round(float(b["l"]), 1),
                       "b_close": round(float(b["c"]), 1)}
        marks = svc.detect_limit_markers(bars, legs)
        portable_limits = data["limits"]
        assert len(marks) == len(portable_limits) == data["stats"]["nLimit"]
        for m, p in zip(marks, portable_limits):
            assert m["date"] == int(p["d"].replace("-", ""))
            assert m["side"] == ("up" if p["type"] == "涨停" else "down")
        # 便携版 150 点跳空规则复算（对拍参照，非 hub 拍板②口径）
        diffs = [round(closes[i] - closes[i - 1], 1) for i in range(1, len(closes))]
        portable_jumps = [i for i in range(1, len(bars))
                          if (int(bars[i]["date"]) // 100) % 100 in (3, 6, 9, 12)
                          and abs(diffs[i - 1]) >= 150]
        assert len(portable_jumps) == data["stats"]["jumps"] == 10

    def test_fixed_bins_reference(self, portable_data):
        """便携版固定分箱参照（-950~650 步长 50）：本机复算与 data.json hist 一致。"""
        data, _ic, _im = portable_data
        closes = [b[4] for b in data["bars"]]
        mine = _portable_fixed_bins(closes)
        theirs = [b["n"] for b in data["stats"]["hist"]]
        assert mine == theirs
