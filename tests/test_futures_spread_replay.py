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
