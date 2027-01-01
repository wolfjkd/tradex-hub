"""
开盘啦（KPL）数据源 fetcher 测试（对应交接文档 07 T1' + 09 T3）。

2026-11-07 实测背景：KPL 免鉴权直连，UA 必须安卓 Dalvik；涨停接口
PidType 只收 1~5（0 报 1020），"全量" 由 fetcher 循环 1~5 拼接。

本测试 mock 隔离网络，验证字段映射 / 板位拼接 / 降级纪律；
真实接口冒烟标注 network，单独跑。
"""

import pytest
from unittest.mock import MagicMock, patch


class TestNormalizeDay:
    def test_compact_format(self):
        from tradex.data_sources.kpl_fetchers import _normalize_day

        assert _normalize_day("20261106") == "2026-11-06"

    def test_dashed_format_passthrough(self):
        from tradex.data_sources.kpl_fetchers import _normalize_day

        assert _normalize_day("2026-11-06") == "2026-11-06"

    def test_empty_returns_empty_for_realtime(self):
        from tradex.data_sources.kpl_fetchers import _normalize_day

        assert _normalize_day("") == ""
        assert _normalize_day(None) == ""

    def test_invalid_raises(self):
        from tradex.data_sources.kpl_fetchers import _normalize_day

        with pytest.raises(ValueError):
            _normalize_day("2026-11")
        with pytest.raises(ValueError):
            _normalize_day("abcdef01")


class TestRowsToDf:
    def test_position_mapping(self):
        from tradex.data_sources.kpl_fetchers import _rows_to_df

        fields = {0: "code", 2: "amount"}
        df = _rows_to_df([["600000", "ignored", 12345]], fields)
        assert list(df.columns) == ["code", "amount"]
        assert df.iloc[0]["code"] == "600000"
        assert df.iloc[0]["amount"] == 12345

    def test_short_row_safe(self):
        """行长度不足映射位置 → 该字段缺失，不炸。"""
        from tradex.data_sources.kpl_fetchers import _rows_to_df

        fields = {0: "code", 5: "reason"}
        df = _rows_to_df([["600000"]], fields)
        assert df.iloc[0]["code"] == "600000"
        assert "reason" not in df.columns

    def test_empty_rows(self):
        from tradex.data_sources.kpl_fetchers import _rows_to_df

        assert _rows_to_df([], {0: "code"}).empty


class TestKplGet:
    def test_errcode_nonzero_raises(self):
        from tradex.data_sources.kpl_fetchers import _kpl_get

        resp = MagicMock()
        resp.json.return_value = {"errcode": "1020", "errmsg": "参数出错"}
        resp.raise_for_status = MagicMock()
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_session"
        ) as m_sess:
            m_sess.return_value.get.return_value = resp
            with pytest.raises(RuntimeError, match="1020"):
                _kpl_get("https://x", {"a": "X"})

    def test_errcode_zero_passthrough(self):
        from tradex.data_sources.kpl_fetchers import _kpl_get

        resp = MagicMock()
        resp.json.return_value = {"errcode": "0", "info": [1]}
        resp.raise_for_status = MagicMock()
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_session"
        ) as m_sess:
            m_sess.return_value.get.return_value = resp
            assert _kpl_get("https://x", {"a": "X"})["info"] == [1]

    def test_errcode_1020_is_business_error(self):
        """#69：1020 = 业务性拒绝（未发布/参数无效），须区别于源故障。"""
        from tradex.data_sources.kpl_fetchers import KplBusinessError, _kpl_get

        resp = MagicMock()
        resp.json.return_value = {"errcode": "1020", "errmsg": "参数出错"}
        resp.raise_for_status = MagicMock()
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_session"
        ) as m_sess:
            m_sess.return_value.get.return_value = resp
            with pytest.raises(KplBusinessError):
                _kpl_get("https://x", {"a": "X"})

    def test_other_errcode_stays_hard_error(self):
        """非 1020 的业务应答仍按硬失败处理，避免掩盖真实接口问题。"""
        from tradex.data_sources.kpl_fetchers import KplBusinessError, _kpl_get

        resp = MagicMock()
        resp.json.return_value = {"errcode": "500", "errmsg": "server error"}
        resp.raise_for_status = MagicMock()
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_session"
        ) as m_sess:
            m_sess.return_value.get.return_value = resp
            with pytest.raises(RuntimeError) as exc_info:
                _kpl_get("https://x", {"a": "X"})
            assert not isinstance(exc_info.value, KplBusinessError)


class TestSessionDirectConnect:
    """直连铁律：KPL 会话必须禁读代理环境变量 + Dalvik UA。"""

    def test_trust_env_and_headers(self):
        from tradex.data_sources.kpl_fetchers import _kpl_session

        session = _kpl_session()
        assert session.trust_env is False
        assert "Dalvik" in session.headers["User-Agent"]


class TestFetchKplLimitUp:
    def _payload(self, code="600000", reason="AI应用"):
        return {
            "errcode": "0",
            "info": [[[code, "某股", 0, "", 1793928608, reason,
                       62382832, 248228992, 32498232, 42571898, -10073666,
                       55070285, "AI应用、算力", 2868089937, 20.11,
                       1, 1, 2.04, "", "801511", 3]]],
        }

    def test_realtime_single_ladder(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_limit_up

        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            return_value=self._payload(),
        ) as m_get:
            df = fetch_kpl_limit_up(pid_type=1)  # 空 date → 实时；单板位 1 次请求
        assert m_get.call_count == 1
        assert df.iloc[0]["ladder"] == 1
        assert df.iloc[0]["code"] == "600000"
        assert df.iloc[0]["kpl_board_code"] == "801511"
        assert df.iloc[0]["reason"] == "AI应用"
        args = m_get.call_args
        assert args[0][0].startswith("https://apphwhq")  # 实时走 apphwhq

    def test_realtime_default_all_ladders(self):
        """默认 pid_type=0 = 全量（循环 1~5，5 次请求）。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_limit_up

        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            return_value=self._payload(),
        ) as m_get:
            fetch_kpl_limit_up()
        assert m_get.call_count == 5

    def test_history_uses_apphis_and_day(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_limit_up

        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            return_value=self._payload(),
        ) as m_get:
            fetch_kpl_limit_up(date="20261106", pid_type=2)
        args = m_get.call_args
        assert args[0][0].startswith("https://apphis")  # 历史走 apphis
        assert args[0][1]["Day"] == "2026-11-06"
        assert args[0][1]["PidType"] == "2"
        assert args[0][1]["c"] == "HisHomeDingPan"

    def test_pid_type_zero_loops_five(self):
        """pid_type=0 → 循环 PidType 1~5 拼接（含空板位过滤）。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_limit_up

        payloads = [self._payload(code=f"60000{i}") for i in range(5)]
        payloads[3] = {"errcode": "0", "info": [[]]}  # 4 板无数据
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            side_effect=payloads,
        ) as m_get:
            df = fetch_kpl_limit_up(date="20261106")
        assert m_get.call_count == 5
        assert sorted(df["ladder"].tolist()) == [1, 2, 3, 5]

    def test_all_empty_raises(self):
        """QI-STD-26（工单 17）：全部板位零数据不再折叠空表——独占源无降级目标，
        假「今日无涨停」对情绪看板是危险误读，改抛出（原 test_all_empty_returns_empty_df）。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_limit_up

        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            return_value={"errcode": "0", "info": [[]]},
        ):
            with pytest.raises(RuntimeError, match="零数据"):
                fetch_kpl_limit_up(date="20261106")


class TestFetchKplSentiment:
    def test_full_parse(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_sentiment

        rise = {"errcode": "0",
                "info": [[32, 15, 30, 8, 30.4348, 14, "2026-11-06"]]}
        stat = {"errcode": "0", "info": [
            {"ztjs": "32", "Day": "2026-11-06", "df_num": "6",
             "strong": "34", "lbgd": "5"}]}
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            side_effect=[rise, stat],
        ):
            out = fetch_kpl_sentiment()
        assert out["limit_up"] == 32
        assert out["zhaban_rate"] == 30.4348
        assert out["strength"] == "34"
        assert out["ladder_height"] == "5"

    def test_stat_failure_tolerated(self):
        """ChangeStatistics 失败不拖垮 RiseFallAnalysis 主读数。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_sentiment

        rise = {"errcode": "0",
                "info": [[32, 15, 30, 8, 30.4348, 14, "2026-11-06"]]}
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            side_effect=[rise, RuntimeError("情绪指标挂了")],
        ):
            out = fetch_kpl_sentiment()
        assert out["limit_up"] == 32
        assert "strength_error" in out

    def test_empty_info_raises(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_sentiment

        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            side_effect=[{"errcode": "0", "info": []},
                         {"errcode": "0", "info": []}],
        ):
            with pytest.raises(RuntimeError, match="结构异常"):
                fetch_kpl_sentiment()


class TestFetchKplBoards:
    def test_boards_parse(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_boards

        payload = {"errcode": "0", "list": [
            ["801070", "光伏", 3680, -1.626, 1.329, 275769881690,
             -857440117, 19458115865, -20315555982, 1.056,
             946019453484, 0, -123, 800000000000, -100],
        ]}
        with patch(
            "tradex.data_sources.kpl_fetchers._kpl_get",
            return_value=payload,
        ) as m_get:
            df = fetch_kpl_boards()
        assert df.iloc[0]["kpl_board_code"] == "801070"
        assert df.iloc[0]["strength"] == 3680
        args = m_get.call_args
        assert args[0][1]["c"] == "ZhiShuRanking"  # 07 交接踩坑：不是 HomeDingPan


class TestFetchKplBidding:
    # 竞价榜强制鉴权（2026-12-03 实测：缺 Token 上游静默返回 info=[]），
    # 单测统一打桩，避免依赖本机 .env / 真实账号凭据。
    _AUTH = {"Token": "test-token", "UserID": "1"}

    def test_empty_history_returns_empty(self):
        """历史 info=[] 返回空表不抛错（非交易日/超保留期属正常）。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_bidding

        with (
            patch("tradex.data_sources.kpl_fetchers._bidding_auth", return_value=self._AUTH),
            patch(
                "tradex.data_sources.kpl_fetchers._kpl_get",
                return_value={"errcode": "0", "info": [], "day": "2026-11-06"},
            ),
        ):
            assert fetch_kpl_bidding(date="20261106").empty

    def test_missing_auth_raises_business_error(self):
        """未配置 KPL_TOKEN/KPL_USER_ID → 抛业务异常，而不是静默空表。"""
        from tradex.data_sources.kpl_fetchers import KplBusinessError, fetch_kpl_bidding

        with patch(
            "tradex.data_sources.kpl_fetchers._bidding_auth",
            side_effect=KplBusinessError("KPL 竞价榜需要鉴权"),
        ):
            with pytest.raises(KplBusinessError):
                fetch_kpl_bidding()

    def test_auth_params_passed_to_upstream(self):
        """鉴权参数必须真的进 query（缺了就是空榜）。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_bidding

        with (
            patch("tradex.data_sources.kpl_fetchers._bidding_auth", return_value=self._AUTH),
            patch(
                "tradex.data_sources.kpl_fetchers._kpl_get",
                return_value={"errcode": "0", "info": []},
            ) as m_get,
        ):
            fetch_kpl_bidding()
        params = m_get.call_args[0][1]
        assert params["Token"] == "test-token"
        assert params["UserID"] == "1"
        assert params["a"] == "MorningBiddingList"

    def test_auth_override_preferred(self):
        """配置了 KPL_BIDDING_* 覆盖对时，竞价榜只认这对（不动主账号）。"""
        from tradex.config import config
        from tradex.data_sources.kpl_fetchers import _bidding_auth

        with (
            patch.object(config, "KPL_BIDDING_TOKEN", "override-tok"),
            patch.object(config, "KPL_BIDDING_USER_ID", "999"),
        ):
            assert _bidding_auth() == {"Token": "override-tok", "UserID": "999"}

    def test_auth_override_absent_falls_back(self):
        """未配置覆盖对时回落到主账号凭据。"""
        from tradex.config import config
        from tradex.data_sources.kpl_fetchers import _bidding_auth

        with (
            patch.object(config, "KPL_BIDDING_TOKEN", ""),
            patch.object(config, "KPL_BIDDING_USER_ID", ""),
            patch("tradex.data_sources.kpl_fetchers._auth_params",
                  return_value={"Token": "main-tok", "UserID": "241029"}),
        ):
            assert _bidding_auth() == {"Token": "main-tok", "UserID": "241029"}

    def test_bidding_parse(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_bidding

        payload = {"errcode": "0", "info": [
            ["002969", "嘉美包装", 6.07, 9.96, 1381972304, 9.96,
             2222228, 0.16, 4058402, 37199550, 4058402,
             "实控人变更、酿酒", 2547574181, 12878114, 17454281,
             -4576167, "6天4板"],
        ]}
        with (
            patch("tradex.data_sources.kpl_fetchers._bidding_auth", return_value=self._AUTH),
            patch(
                "tradex.data_sources.kpl_fetchers._kpl_get",
                return_value=payload,
            ),
        ):
            df = fetch_kpl_bidding()
        assert df.iloc[0]["code"] == "002969"
        assert df.iloc[0]["bid_buy_amount"] == 1381972304
        assert df.iloc[0]["ladder_tag"] == "6天4板"

    def test_payload_keeps_status_bit(self):
        """原始应答必须保留 status 权限位（DataFrame 会把它丢掉）。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_bidding_payload

        payload = {"errcode": "0", "status": 1, "day": "2026-12-02", "info": [["002969"]]}
        with (
            patch("tradex.data_sources.kpl_fetchers._bidding_auth", return_value=self._AUTH),
            patch("tradex.data_sources.kpl_fetchers._kpl_get", return_value=payload),
        ):
            got = fetch_kpl_bidding_payload(date="20261202")
        assert got["status"] == 1
        assert len(got["info"]) == 1

    def test_payload_explicit_creds_bypass_override(self):
        """显式传入凭据时不读 _bidding_auth（自检要能逐账号探测）。"""
        from tradex.data_sources.kpl_fetchers import fetch_kpl_bidding_payload

        with (
            patch(
                "tradex.data_sources.kpl_fetchers._bidding_auth",
                side_effect=AssertionError("不应读取覆盖项"),
            ),
            patch(
                "tradex.data_sources.kpl_fetchers._kpl_get",
                return_value={"errcode": "0", "status": 0, "info": []},
            ) as m_get,
        ):
            fetch_kpl_bidding_payload(user_id="777", token="tok-777")
        params = m_get.call_args[0][1]
        assert params["UserID"] == "777"
        assert params["Token"] == "tok-777"


@pytest.mark.network
class TestKplNetworkSmoke:
    """真实联网冒烟（pytest -m network 单独跑）。"""

    def test_real_limit_up_history(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_limit_up

        df = fetch_kpl_limit_up(date="20261106")
        assert not df.empty
        assert "code" in df.columns and "reason" in df.columns
        # 与 hub 东财口径对账：2026-11-06 涨停 32 家
        assert len(df) >= 25

    def test_real_sentiment(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_sentiment

        out = fetch_kpl_sentiment()
        # HomeDingPan 是实时读数（无日期参数）：只断言结构与数量合法，
        # 不钉某日固定值（原 ==32 是 2026-11-06 快照，交易日漂移后必红）
        assert isinstance(out.get("limit_up"), int)
        assert out["limit_up"] >= 0

    def test_real_boards(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_boards

        df = fetch_kpl_boards()
        assert not df.empty
        codes = df["kpl_board_code"].astype(str)
        # 2026-11-07 实测口径：ZSType=7 精选板块混有非 801 代码行（指数类），
        # 断言「存在 801 概念板块」而非「全部为 801」
        assert codes.str.startswith("801").any()

    def test_real_bidding(self):
        """竞价榜必须真出数——本测试的价值就是钉死"静默空表"这个坑。

        2026-12-03：缺 Token 时上游回 errcode=0 + info=[]，全部单测照样绿，
        只有真实联网才能发现整张卡长期空白。
        """
        import pytest as _pytest

        from tradex.data_sources.kpl_fetchers import KplBusinessError, fetch_kpl_bidding

        try:
            df = fetch_kpl_bidding()
        except KplBusinessError as e:
            _pytest.skip(f"未配置 KPL_TOKEN/KPL_USER_ID：{e}")
        assert not df.empty, "竞价榜返回空：检查 KPL_TOKEN 是否过期（过期同样静默空）"
        assert "bid_buy_amount" in df.columns
        assert df["code"].notna().all()


# ============================================================
# 市场情绪页面板（2026-12-03）：纯函数口径 + fetcher 结构（mock 隔离网络）
# ============================================================


class TestMoodUnitConversions:
    """单位与口径纯函数——贴错一个数量级就是一整块面板失真，必须逐值钉死。"""

    def test_wan_to_yi_matches_app_panel(self):
        """实测锚点：last=104557071（万元）→ App 面板 10455.71 亿。"""
        from tradex.data_sources.kpl_fetchers import wan_to_yi

        assert wan_to_yi(104557071) == 10455.71
        assert wan_to_yi("183501093") == 18350.11
        assert wan_to_yi(None) is None
        assert wan_to_yi("abc") is None

    def test_parse_yi_str(self):
        from tradex.data_sources.kpl_fetchers import parse_yi_str

        assert parse_yi_str("16575亿(-9.67%,缩量1774亿)") == 16575.0
        assert parse_yi_str("18350亿(-4.31%,缩量826亿)") == 18350.0
        assert parse_yi_str("") is None
        assert parse_yi_str(None) is None

    def test_seal_rate_is_complement_of_break_rate(self):
        """封板率 = 100 − 破板率；与 App 面板 74.56% / 63.11% 交叉验证。"""
        from tradex.data_sources.kpl_fetchers import seal_rate

        assert seal_rate(25.4386) == 74.56
        assert seal_rate("36.8932") == 63.11
        assert seal_rate(None) is None

    def test_breadth_buckets_matches_app(self):
        """实测锚点：2026-12-03 盘中 78/19/40/552/3435/158/1130/148/15/1/0。"""
        from tradex.data_sources.kpl_fetchers import breadth_buckets

        info = {
            "ZT": "78", "DT": "0",
            "11": "19", "10": "6", "9": "15", "8": "19",
            "7": "41", "6": "61", "5": "121", "4": "329",
            "3": "683", "2": "1299", "1": "1453",
            "0": "158",
            "-1": "671", "-2": "332", "-3": "127",
            "-4": "74", "-5": "37", "-6": "23", "-7": "14",
            "-8": "8", "-9": "2", "-10": "5", "-11": "1",
        }
        b = breadth_buckets(info)
        assert list(b.values()) == [78, 19, 40, 552, 3435, 158, 1130, 148, 15, 1, 0]

    def test_breadth_buckets_missing_keys_are_zero(self):
        """上游缺键（无 <-11% 个股时无 -11）不得 KeyError。"""
        from tradex.data_sources.kpl_fetchers import breadth_buckets

        b = breadth_buckets({"ZT": "3", "DT": "1", "0": "10"})
        assert b["涨停"] == 3 and b["跌停"] == 1 and b["平"] == 10
        assert b["10%<"] == 0 and b[">10%"] == 0


class TestMoodGuards:
    def test_anti_bot_placeholder_detected(self):
        """盘中打 today 域的情绪面板会回 list 全 longhuvip.com 的占位串。"""
        from tradex.data_sources.kpl_fetchers import _is_anti_bot_placeholder

        assert _is_anti_bot_placeholder({"list": [["longhuvip.com"] * 14]}) is True
        assert _is_anti_bot_placeholder({"info": {"ZT": "78"}}) is False
        assert _is_anti_bot_placeholder({"list": []}) is False
        assert _is_anti_bot_placeholder({}) is False

    def test_invalid_index_type_raises(self):
        from tradex.data_sources.kpl_fetchers import fetch_kpl_market_capacity

        with pytest.raises(ValueError, match="index_type"):
            fetch_kpl_market_capacity(index_type=9)

    def test_norm_day_str(self):
        from tradex.data_sources.kpl_fetchers import _norm_day_str

        assert _norm_day_str("20261202") == "2026-12-02"
        assert _norm_day_str("2026-12-02") == "2026-12-02"
        assert _norm_day_str(None) == ""


class TestMoodFetchersStructure:
    """结构契约：字段名与层级是下游消费事实，用录制应答锁死。"""

    def _cap_payload(self):
        return {"info": {
            "last": "104557071", "s_zrcs": "110982465", "s_zrtj": "183501093",
            "s3_zrtj": "203334125", "yclnstr": "16575亿(-9.67%,缩量1774亿)",
            "ycln": "16575亿", "csbl": "-9.67", "color": 2, "date": "2026-12-03",
            "trends": [["09:30", "1707078", "1624010", "2253954", "-16.08",
                        "15399亿(-16.08%,缩量2950亿)", "2", "1", "-0.27"]],
        }}

    def test_market_capacity_shape(self, monkeypatch):
        from tradex.data_sources import kpl_fetchers as k

        monkeypatch.setattr(k, "_kpl_get", lambda *a, **kw: self._cap_payload())
        out = k.fetch_kpl_market_capacity()
        assert out["turnover_yi"] == 10455.71
        assert out["predict_yi"] == 16575.0
        assert out["yest_total_yi"] == 18350.11
        assert out["index_name"] == "沪深京"
        assert out["trends"][0]["predict_yi"] == 15399.0
        assert out["trends"][0]["today_yi"] == 170.71

    def test_market_breadth_shape(self, monkeypatch):
        from tradex.data_sources import kpl_fetchers as k

        monkeypatch.setattr(k, "_kpl_get", lambda *a, **kw: {"info": {
            "ZT": "78", "DT": "0", "SJZT": "75", "SJDT": "0",
            "STZT": "3", "STDT": "0", "SZJS": "4124", "XDJS": "1294",
            "0": "158", "sign": "市场人气高涨",
        }, "date": "2026-12-03"})
        out = k.fetch_kpl_market_breadth()
        assert out["limit_up"] == 78
        assert out["actual_limit_up"] == 75
        assert out["st_limit_up"] == 3
        assert out["up"] == 4124 and out["down"] == 1294
        assert out["buckets"]["平"] == 158

    def test_limit_up_perf_history_fills_ladder(self, monkeypatch):
        """历史模式：天梯 14 位数组 → 结构化字段（12-02 实值）。"""
        from tradex.data_sources import kpl_fetchers as k

        def fake_get(base, params):
            a = params.get("a")
            if a == "ChangeStatistics":
                return {"info": [{"Day": "2026-12-01"}]}
            if a == "HisZhangFuDetail":
                return {"info": {"SJZT": "85", "SJDT": "0"}, "date": "2026-12-02"}
            if a == "ZhangTingExpression":
                return {"info": [73, 6, 1, 2, 3, 13.6364, 14.2857, 18.1818, 75,
                                 25.4386, 2.72, 4.975, 2.517, "题材存在炒作机会"]}
            if a == "ZhangTingPoBan":
                return {"info": [{"Day": "2026-12-02", "PBS": "29", "TZB": "25.4386"},
                                 {"Day": "2026-12-01", "PBS": "38", "TZB": "36.8932"}]}
            return {}

        monkeypatch.setattr(k, "_kpl_get", fake_get)
        out = k.fetch_kpl_limit_up_perf(date="2026-12-02")
        assert out["limit_up_today"] == 85
        assert out["seal_rate_today"] == 74.56
        assert out["ladder"] == {"first": 73, "second": 6, "third": 1,
                                 "fourth": 2, "high": 3}
        assert out["ladder_rates"]["high"] == 75.0
        assert out["yest_limit_up_perf"] == 2.72
        assert out["break_rate_today"] == 25.4386
        assert out["seal_rate_prev"] == 63.11
        assert out["prev_day"] == "2026-12-01"

    def test_limit_up_perf_realtime_marks_intraday_gap(self, monkeypatch):
        """盘中天梯缺失必须显式标注，不能静默 null。"""
        from tradex.data_sources import kpl_fetchers as k

        def fake_get(base, params):
            a = params.get("a")
            if a == "ChangeStatistics":
                return {"info": [{"Day": "2026-12-02"}]}
            if a == "MarketStockZDNum":
                return {"info": {"SJZT": "75", "SJDT": "0"}}
            if a == "ZhangTingPoBan":
                return {"info": {"Day": "2026-12-03", "PBS": "13", "TZB": "14.7727"}}
            if a == "HisZhangFuDetail":
                return {"info": {"SJZT": "85", "SJDT": "0"}, "date": "2026-12-02"}
            return {}

        monkeypatch.setattr(k, "_kpl_get", fake_get)
        out = k.fetch_kpl_limit_up_perf()
        assert out["limit_up_today"] == 75
        assert out["seal_rate_today"] == 85.23
        assert out["ladder"] is None
        assert out["intraday_missing"]


class TestMoodToolsRegistered:
    def test_tools_visible_in_catalog(self):
        from tradex.tools.visibility_catalog import GROUPS

        names = {n for _g, _d, items in GROUPS for n in items}
        for t in ("get_kpl_market_capacity", "get_kpl_market_breadth",
                  "get_kpl_limit_up_perf", "get_kpl_sentiment_history",
                  "get_kpl_break_rate_history", "get_kpl_money_effect"):
            assert t in names, f"{t} 未归入 visibility_catalog"

    def test_router_has_new_types(self):
        # 根 tests/ 树不触发 conftest 的自动注册（守卫见 conftest.py），须显式注册
        from tradex.data_sources import get_router, register_all_sources

        register_all_sources()
        r = get_router()
        for t in ("kpl_market_capacity", "kpl_market_breadth", "kpl_limit_up_perf",
                  "kpl_sentiment_history", "kpl_break_rate_history", "kpl_money_effect"):
            assert t in r._sources, f"{t} 未注册进 SmartRouter"


class TestBrokenBoardAndLadder:
    """破板股下钻 + 天梯独立接口（2026-12-03 修正：天梯盘中亦可取）。"""

    def test_ladder_from_daily_limit_index_realtime(self, monkeypatch):
        """DailyLimitIndex 实时返回 [62,10,1,0,2]，须落进 ladder 且不依赖收盘。"""
        from tradex.data_sources import kpl_fetchers as k

        def fake_get(base, params):
            a = params.get("a")
            if a == "DailyLimitIndex":
                return {"info": [62, 10, 1, 0, 2]}
            if a == "ChangeStatistics":
                return {"info": [{"Day": "2026-12-02"}]}
            if a == "MarketStockZDNum":
                return {"info": {"SJZT": "75", "SJDT": "0"}}
            if a == "ZhangTingPoBan":
                return {"info": {"Day": "2026-12-03", "PBS": "13", "TZB": "14.7727"}}
            if a == "HisZhangFuDetail":
                return {"info": {"SJZT": "85", "SJDT": "0"}, "date": "2026-12-02"}
            return {}

        monkeypatch.setattr(k, "_kpl_get", fake_get)
        out = k.fetch_kpl_limit_up_perf()
        assert out["ladder"] == {"first": 62, "second": 10, "third": 1,
                                 "fourth": 0, "high": 2}
        # 连板率仍只有收盘后可得，必须如实标注而不是静默
        assert out["ladder_rates"] is None
        assert "DailyLimitIndex" in out["intraday_missing"]

    def test_ladder_index_matches_expression_first_five(self, monkeypatch):
        """两源同值交叉校验：DailyLimitIndex 与 ZhangTingExpression 前 5 位一致。"""
        from tradex.data_sources import kpl_fetchers as k

        def fake_get(base, params):
            a = params.get("a")
            if a == "DailyLimitIndex":
                return {"info": [73, 6, 1, 2, 3]}
            if a == "ChangeStatistics":
                return {"info": [{"Day": "2026-12-01"}]}
            if a == "HisZhangFuDetail":
                return {"info": {"SJZT": "85", "SJDT": "0"}, "date": "2026-12-02"}
            if a == "ZhangTingExpression":
                return {"info": [73, 6, 1, 2, 3, 13.63, 14.28, 18.18, 75,
                                 25.43, 2.72, 4.97, 2.51, "题材存在炒作机会"]}
            if a == "ZhangTingPoBan":
                return {"info": [{"Day": "2026-12-02", "PBS": "29", "TZB": "25.4386"}]}
            return {}

        monkeypatch.setattr(k, "_kpl_get", fake_get)
        out = k.fetch_kpl_limit_up_perf(date="2026-12-02")
        expr = [73, 6, 1, 2, 3]
        assert [out["ladder"][x] for x in ("first", "second", "third", "fourth", "high")] == expr

    def test_broken_board_field_mapping(self, monkeypatch):
        """破板行 18 位 → 命名列（2026-12-03 实测样本：安车检测）。"""
        from tradex.data_sources import kpl_fetchers as k

        row = ["300572", "安车检测", 0, "", 25.92, 18.79, "汽车检测、实控人变更",
               36429475, 239854910, -203425435, 479214655, 4324133045, 11.34,
               1796267412, 20.76, "", 1, 137401024]
        monkeypatch.setattr(k, "_kpl_get", lambda *a, **kw: {"info": [[row]]})
        df = k.fetch_kpl_broken_board()
        assert len(df) == 1
        r = df.iloc[0]
        assert r["code"] == "300572"
        assert r["price"] == 25.92
        assert r["pct_change"] == 18.79
        assert r["board_tags"] == "汽车检测、实控人变更"
        assert r["seal_before_break"] == 137401024
        assert r["amplitude"] == 20.76

    def test_broken_board_empty_is_empty_df_not_error(self, monkeypatch):
        """无破板的交易日应返回空表（列齐全），不是异常。"""
        from tradex.data_sources import kpl_fetchers as k

        monkeypatch.setattr(k, "_kpl_get", lambda *a, **kw: {"info": []})
        df = k.fetch_kpl_broken_board()
        assert df.empty
        assert "seal_before_break" in df.columns
