"""FUTBASIS · FUTB-07：双端一致性回归（键集合 / 类型 / 数值 三类判）。

两层：

1. **离线**：比对器自身的单测——只比数值会漏掉「字段改名」「int 变 float」
   这类直接破前端契约的错，所以三类差异各有一条用例钉着；`intraday` 的
   「重合分钟」规则也在这里锁死（点数差异不判失败）。
2. **真连（network）**：hub 侧进程内走 `build_view`（MCP / REST 共用的派发
   单点，**不经看板 shim**），看板侧 HTTP 打自身四端点（走 shim 的完整链路），
   两个独立进程逐字段比对，容差 0.01。

**怎么跑真连那一条**（收盘后；盘中两侧上游时差会产生合法差异）::

    # 终端 1：起看板冒烟口（跑完停）
    cd ../tradex && .venv/Scripts/python.exe -m uvicorn tradex_app.api.main:app --port 8021
    # 终端 2：
    ./tradex/.venv/Scripts/python.exe -m pytest tests/test_futures_cross_endpoint.py \\
        -m network -s -q

一条命令的等价入口：`python scripts/check_futures_parity.py`（自带起停与证据落盘）。

看板未就绪时真连用例 `skip`（不是 fail）：全量门 `-m "not network"` 也不会收它。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "scripts"))

from check_futures_parity import (  # noqa: E402 - 先注 path 再导入
    DEFAULT_TOL,
    SAMPLES,
    Sample,
    _health_ok,
    board_body,
    compare,
    hub_body,
    render,
    strip_hub_only,
)

BOARD_URL = "http://127.0.0.1:8021"


def _sample(*, view: str = "snapshot", **kw) -> Sample:
    """测试用样本（默认 snapshot 严格档，无豁免键）。"""
    kw.setdefault("numeric", "strict")
    return Sample("basis", "/x", view, **kw)


# ════════════════════════════════════════════════════════════════
# 1. 剥离规则：hub 独有键不进比对
# ════════════════════════════════════════════════════════════════

class TestStripHubOnly:
    def test_snapshot_drops_cache_hit_only(self):
        body = {"items": [], "count": 0, "cached_at": "15:00:05", "cache_hit": True}
        assert strip_hub_only(body, "snapshot") == {
            "items": [], "count": 0, "cached_at": "15:00:05"}

    def test_trend_also_drops_products(self):
        """trend 的 products[] 是 hub 补充段，看板 shim 会剥——不剥必然假红。"""
        body = {"days": 20, "series": [], "products": [{"id": "IF"}],
                "cached_at": "15:00:05", "cache_hit": True}
        assert strip_hub_only(body, "trend") == {
            "days": 20, "series": [], "cached_at": "15:00:05"}


# ════════════════════════════════════════════════════════════════
# 2. 三类判：键集合 / 类型 / 数值
# ════════════════════════════════════════════════════════════════

class TestCompareKeySet:
    def test_board_missing_key_is_reported(self):
        res = compare(_sample(), {"a": 1, "b": 2}, {"a": 1})
        assert not res.ok
        assert res.count("key") == 1
        assert "看板缺键 ['b']" in res.diffs[0]["detail"]

    def test_board_extra_key_is_reported(self):
        """看板多键同样破契约（前端 TS 类型是精确形状）。"""
        res = compare(_sample(), {"a": 1}, {"a": 1, "z": 9})
        assert res.count("key") == 1
        assert "看板多键 ['z']" in res.diffs[0]["detail"]

    def test_nested_key_set_is_checked(self):
        res = compare(_sample(), {"items": [{"id": "IF", "oi": 1}]},
                      {"items": [{"id": "IF", "open_interest": 1}]})
        assert not res.ok
        assert res.count("key") == 2  # 一缺一多

    def test_cached_at_is_time_varying(self):
        """构建时刻跨进程必然不同，比对排除（FUTB-06 同款口径）。"""
        res = compare(_sample(), {"cached_at": "15:00:05", "count": 4},
                      {"cached_at": "23:15:29", "count": 4})
        assert res.ok


class TestCompareType:
    def test_int_vs_float_is_type_diff(self):
        """int → float 不算数值等价：JSON 形态一变，前端 TS 联合类型即失配。"""
        res = compare(_sample(), {"t": 20261130}, {"t": 20261130.0})
        assert res.count("type") == 1
        assert res.count("value") == 0

    def test_none_vs_number_is_type_diff(self):
        res = compare(_sample(), {"oi": None}, {"oi": 88409.0})
        assert res.count("type") == 1

    def test_str_vs_number_is_type_diff(self):
        res = compare(_sample(), {"status": "贴水"}, {"status": 0})
        assert res.count("type") == 1

    def test_bool_vs_int_is_type_diff(self):
        res = compare(_sample(), {"ok": True}, {"ok": 1})
        assert res.count("type") == 1


class TestCompareValue:
    def test_within_tolerance_passes(self):
        res = compare(_sample(), {"basis_pct": -0.8388}, {"basis_pct": -0.8438},
                      tol=DEFAULT_TOL)
        assert res.ok
        assert res.max_delta == pytest.approx(0.005)

    def test_beyond_tolerance_fails(self):
        res = compare(_sample(), {"basis_pct": -0.8388}, {"basis_pct": -0.8500})
        assert res.count("value") == 1
        assert "Δ=" in res.diffs[0]["detail"]

    def test_string_value_diff_fails(self):
        res = compare(_sample(), {"status": "贴水"}, {"status": "深贴水"})
        assert res.count("value") == 1

    def test_list_length_diff_fails(self):
        """非分时序列（trend series）长度不等 = 真差异。"""
        res = compare(_sample(), {"series": [{"t": 1}, {"t": 2}]}, {"series": [{"t": 1}]})
        assert res.count("len") == 1


# ════════════════════════════════════════════════════════════════
# 3. intraday 专用规则：只比重合分钟 + 采样档/严格档分流
# ════════════════════════════════════════════════════════════════

def _intraday_sample(*, numeric: str = "auto") -> Sample:
    return Sample("intraday", "/x", "intraday", series_by_minute=True, numeric=numeric,
                  board_only_keys=frozenset({"source", "stale", "empty"}))


class TestIntradayRule:
    def test_point_count_differs_but_overlap_agrees(self):
        """看板 60s 采样 vs hub 上游分钟交集：点数不同不判失败，只比重合。"""
        hub = {"day": "20261130", "series": [{"t": 930, "IF": -0.1}, {"t": 931, "IF": -0.2},
                                             {"t": 932, "IF": -0.3}]}
        board = {"day": "20261130", "source": "db",
                 "series": [{"t": 931, "IF": -0.2}, {"t": 932, "IF": -0.3}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.ok
        assert (res.points_hub, res.points_board, res.points_overlap) == (3, 2, 2)

    def test_no_overlap_fails(self):
        """无重合分钟 = 无法证明一致性，按失败记（不是「点数不同」的豁免）。"""
        hub = {"day": "20261130", "series": [{"t": 930, "IF": -0.1}]}
        board = {"day": "20261130", "series": [{"t": 1500, "IF": -0.1}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.count("len") == 1
        assert "无重合分钟" in res.diffs[0]["detail"]

    def test_db_only_keys_are_allowed(self):
        """看板 DB 路径多 source / stale / empty（D3：落库留看板）——不算差异。"""
        hub = {"day": "20261130", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261130", "series": [{"t": 931, "IF": -0.2}],
                 "source": "db", "stale": False}
        assert compare(_intraday_sample(), hub, board).ok

    def test_db_only_keys_not_allowed_on_other_views(self):
        """豁免只对 intraday 开口：其余视图多键仍然报错（防豁免泛化）。"""
        res = compare(_sample(), {"count": 4}, {"count": 4, "source": "db"})
        assert res.count("key") == 1


class TestIntradaySampledVsStrict:
    """采样档（看板走 DB）与严格档（看板走实时回退）的分流，实测见模块 docstring。"""

    def test_sampled_mode_records_value_delta_without_failing(self):
        """DB 采样差（实测中位 0.06）不判失败，但差值必须入账（max/分位可查）。"""
        hub = {"day": "20261130", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261130", "source": "db", "series": [{"t": 931, "IF": -0.5}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.ok
        assert res.max_delta == pytest.approx(0.3)
        assert res.count("value") == 0

    def test_sampled_mode_magnitude_guard_fails(self):
        """数量级护栏：差到 1.0 以上必是单位/品种/日期错位，不能当采样差放过。"""
        hub = {"day": "20261130", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261130", "source": "db", "series": [{"t": 931, "IF": 2.8}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.count("magnitude") == 1
        assert "数量级护栏" in res.diffs[0]["detail"]

    def test_sampled_mode_still_checks_key_and_type(self):
        """采样档只放宽数值；键集合与类型仍是硬判（破前端契约的正是这两类）。"""
        hub = {"day": "20261130", "series": [{"t": 931, "IF": -0.2, "IH": -0.3, "IM": -0.4}]}
        board = {"day": "20261130", "source": "db",
                 "series": [{"t": 931, "IF": "-0.2", "IH": -0.3}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.count("key") == 1   # 看板该行缺 IM
        assert res.count("type") == 1  # IF 由 float 变 str
        assert res.count("value") == 0

    def test_neighbor_hit_rate_absorbs_sample_offset(self):
        """采样时刻错位：板值落在 hub 相邻分钟上算命中（同一条曲线的证据）。"""
        hub = {"day": "20261130", "series": [
            {"t": 930, "IF": -0.2}, {"t": 931, "IF": -0.2}, {"t": 932, "IF": -0.9}]}
        board = {"day": "20261130", "source": "db", "series": [{"t": 931, "IF": -0.205}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.ok
        assert (res.neighbor_hit, res.neighbor_total) == (1, 1)
        assert res.neighbor_rate == 1.0

    def test_strict_mode_still_judges_values(self):
        """实时回退链路（看板 DB 空 → shim → hub）：同一计算，必须 0.01 严比。"""
        hub = {"day": "20261130", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261130", "series": [{"t": 931, "IF": -0.5}]}
        res = compare(_intraday_sample(numeric="strict"), hub, board)
        assert res.count("value") == 1
        assert res.diffs[0]["path"] == "series[t=931].IF"


class TestAutoModeRouting:
    """auto 档按看板实际路径分流（跨日 / 空库自动收紧，不靠人工改配置）。"""

    def test_board_without_db_source_gets_strict_001(self):
        hub = {"day": "20261201", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261201", "series": [{"t": 931, "IF": -0.5}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.numeric == "strict"
        assert res.count("value") == 1

    def test_board_with_db_source_gets_sampled(self):
        hub = {"day": "20261130", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261130", "source": "db", "series": [{"t": 931, "IF": -0.5}]}
        res = compare(_intraday_sample(), hub, board)
        assert res.numeric == "sampled"
        assert res.ok

    def test_db_key_leaks_are_not_exempt_in_strict_mode(self):
        """严格档不该有 source 键；冒出来说明走错链路，必须判键差异。"""
        hub = {"day": "20261201", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261201", "source": "db", "series": [{"t": 931, "IF": -0.2}]}
        res = compare(_intraday_sample(numeric="strict"), hub, board)
        assert res.count("key") == 1

    def test_both_empty_series_is_legal(self):
        """盘前 / 收盘后 / 全断源：两侧都空序列是合法答案（FUTB-04 设计内）。"""
        hub = {"day": "20261201", "series": []}
        board = {"day": "20261201", "series": []}
        assert compare(_intraday_sample(), hub, board).ok

    def test_one_side_empty_fails(self):
        """只有一侧有分时点 = 真差异，不能借「点数豁免」蒙混过关。"""
        hub = {"day": "20261201", "series": [{"t": 931, "IF": -0.2}]}
        board = {"day": "20261201", "series": []}
        res = compare(_intraday_sample(), hub, board)
        assert res.count("len") == 1


# ════════════════════════════════════════════════════════════════
# 4. 真连：hub build_view × 看板 REST（8 个样本，容差 0.01）
# ════════════════════════════════════════════════════════════════

@pytest.mark.network
def test_board_and_hub_agree_on_all_samples():
    """同参数下两侧同一个数（容差 0.01）；差异按字段级列出。

    前提：看板已在 :8021（或 `TRADEX_BOARD_URL` 指定的地址）就绪，且**收盘后**。
    """
    base = os.environ.get("TRADEX_BOARD_URL", BOARD_URL)
    if not _health_ok(base):
        pytest.skip(f"看板未就绪：{base}/api/health（收盘后起 :8021 再跑）")

    results = [compare(s, hub_body(s), board_body(base, s), tol=DEFAULT_TOL)
               for s in SAMPLES]
    print("\n" + render(results, tol=DEFAULT_TOL))

    assert len(results) == len(SAMPLES) == 8
    bad = [r for r in results if not r.ok]
    assert not bad, "双端差异：\n" + render(bad, tol=DEFAULT_TOL)
