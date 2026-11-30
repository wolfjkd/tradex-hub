"""wsc 7×24 快讯 fetcher 测试（任务池 #58 遗留工单：死域名迁移）。

覆盖：
  - `_parse_wsc_lives` 纯函数字段映射（不联网）：正文优先级 / 标题兜底 /
    HTML 去标签 / 时间戳格式化与容错 / 非 dict 跳过 / 内容截断
  - `fetch_wallstreetcn_lives` 网络层（monkeypatch curl_cffi，不联网）：
    频道名映射 / 游标透传 / limit 钳制 / 空载荷抛错 / DataFrame 列契约

背景：旧端点 api-ddc-wallstreetcn.com 已 NXDOMAIN（2026-11-30 实测 DNSError），
迁移到 api-one-wscn.awtmt.com/apiv1/content/lives。字段与旧接口不同：
content_text 纯文本、title 多为空、游标走响应 data.next_cursor。
"""

from __future__ import annotations

import pandas as pd
import pytest

from tradex.data_sources.wallstreetcn_fetchers import (
    _WSC_LIVES_URL,
    _parse_wsc_lives,
    fetch_wallstreetcn_lives,
)

EXPECTED_COLUMNS = ["标题", "内容", "发布时间", "频道", "原文链接"]


# ============================================================
# 纯函数：字段映射
# ============================================================

def test_parse_prefers_content_text():
    rows = _parse_wsc_lives(
        [{"content_text": " 纯文本正文 ", "content": "<p>HTML 版</p>", "title": "显式标题",
          "display_time": 1796005939, "uri": "https://x/1"}],
        "global",
    )
    assert len(rows) == 1
    assert rows[0]["内容"] == "纯文本正文"
    assert rows[0]["标题"] == "显式标题"
    assert rows[0]["频道"] == "global"
    assert rows[0]["原文链接"] == "https://x/1"


def test_parse_falls_back_to_html_when_content_text_missing():
    rows = _parse_wsc_lives(
        [{"content": "<p>只有 <b>HTML</b> 正文</p>", "title": ""}], "global"
    )
    assert rows[0]["内容"] == "只有 HTML 正文"


def test_parse_title_falls_back_to_content_head():
    body = "截至早盘收盘，日经225指数、东证指数均涨1.3%。"
    rows = _parse_wsc_lives([{"content_text": body, "title": ""}], "global")
    assert rows[0]["标题"] == body[:60]


def test_parse_title_truncated_to_60_chars():
    body = "字" * 200
    rows = _parse_wsc_lives([{"content_text": body, "title": ""}], "global")
    assert len(rows[0]["标题"]) == 60


def test_parse_content_truncated_to_500_chars():
    rows = _parse_wsc_lives([{"content_text": "字" * 900, "title": "t"}], "global")
    assert len(rows[0]["内容"]) == 500


def test_parse_timestamp_is_local_formatted():
    # 1796005939 UTC = 2026-11-30（上海 +8）；只断言格式与可解析性，不锁死时区实现
    rows = _parse_wsc_lives(
        [{"content_text": "x", "display_time": 1796005939}], "global"
    )
    assert len(rows[0]["发布时间"]) == 19
    assert rows[0]["发布时间"].startswith("2026-11-30")


@pytest.mark.parametrize("bad", [None, "", "abc", 0, -1, 10**20])
def test_parse_bad_timestamp_yields_empty_string(bad):
    rows = _parse_wsc_lives([{"content_text": "x", "display_time": bad}], "global")
    assert rows[0]["发布时间"] == ""


def test_parse_skips_non_dict_items():
    rows = _parse_wsc_lives(["noise", None, 42, {"content_text": "ok"}], "global")
    assert len(rows) == 1
    assert rows[0]["内容"] == "ok"


def test_parse_empty_list():
    assert _parse_wsc_lives([], "global") == []


# ============================================================
# 网络层：monkeypatch curl_cffi（零真实请求）
# ============================================================

class _FakeResp:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


@pytest.fixture()
def captured(monkeypatch):
    """拦截 curl_cffi.get，返回 (调用参数容器, 可注入响应)。"""
    state = {"calls": [], "payload": {"data": {"items": [{"content_text": "样例"}]}}}

    def _fake_get(url, params=None, headers=None, timeout=None, impersonate=None):
        state["calls"].append({"url": url, "params": dict(params or {})})
        return _FakeResp(state["payload"])

    monkeypatch.setattr(
        "tradex.data_sources.wallstreetcn_fetchers.curl_requests.get", _fake_get
    )
    return state


@pytest.mark.parametrize(
    "channel,expected",
    [
        ("global", "global-channel"),
        ("important", "global-channel"),
        ("a-stock", "a-stock-channel"),
        ("us-stock", "us-stock-channel"),
        ("forex", "forex-channel"),
        ("commodity", "commodity-channel"),
        ("unknown-channel", "global-channel"),
    ],
)
def test_channel_mapping(captured, channel, expected):
    fetch_wallstreetcn_lives(channel=channel, limit=1)
    assert captured["calls"][0]["params"]["channel"] == expected


def test_uses_migrated_endpoint(captured):
    fetch_wallstreetcn_lives(limit=1)
    assert captured["calls"][0]["url"] == _WSC_LIVES_URL
    assert "api-ddc-wallstreetcn.com" not in captured["calls"][0]["url"]


def test_cursor_passthrough(captured):
    fetch_wallstreetcn_lives(cursor="1796005280")
    assert captured["calls"][0]["params"]["cursor"] == "1796005280"


def test_cursor_omitted_when_empty(captured):
    fetch_wallstreetcn_lives()
    assert "cursor" not in captured["calls"][0]["params"]


def test_next_cursor_exposed_in_attrs(captured):
    captured["payload"] = {
        "data": {"items": [{"content_text": "x"}], "next_cursor": "1796005280"}
    }
    df = fetch_wallstreetcn_lives()
    assert df.attrs["next_cursor"] == "1796005280"


def test_next_cursor_empty_when_absent(captured):
    df = fetch_wallstreetcn_lives()
    assert df.attrs["next_cursor"] == ""


@pytest.mark.parametrize("limit,expected", [(0, "1"), (-5, "1"), (500, "100"), (30, "30")])
def test_limit_clamped(captured, limit, expected):
    fetch_wallstreetcn_lives(limit=limit)
    assert captured["calls"][0]["params"]["limit"] == expected


def test_empty_payload_raises(captured):
    captured["payload"] = {"data": {"items": []}}
    with pytest.raises(RuntimeError, match="空载荷"):
        fetch_wallstreetcn_lives()


def test_missing_data_key_raises(captured):
    captured["payload"] = {"code": 20000}
    with pytest.raises(RuntimeError, match="空载荷"):
        fetch_wallstreetcn_lives()


def test_dataframe_columns_contract(captured):
    captured["payload"] = {
        "data": {"items": [
            {"content_text": "正文一", "display_time": 1796005939, "uri": "u1"},
            {"content_text": "正文二", "display_time": 1796005860, "uri": "u2"},
        ]}
    }
    df = fetch_wallstreetcn_lives(limit=2)
    assert isinstance(df, pd.DataFrame)
    assert list(df.columns) == EXPECTED_COLUMNS
    assert len(df) == 2
    assert df.iloc[0]["内容"] == "正文一"


def test_network_error_propagates(monkeypatch):
    def _boom(*args, **kwargs):
        raise ConnectionError("DNS 死了")

    monkeypatch.setattr(
        "tradex.data_sources.wallstreetcn_fetchers.curl_requests.get", _boom
    )
    with pytest.raises(ConnectionError):
        fetch_wallstreetcn_lives()
