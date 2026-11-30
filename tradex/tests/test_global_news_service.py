"""global_news_service 快讯返回体：翻页游标必须透出（2026-11-30 #68）。"""
from __future__ import annotations

import pandas as pd
from tradex.service import global_news_service as svc


def test_wallstreetcn_lives_exposes_next_cursor(monkeypatch):
    df = pd.DataFrame([{"标题": "t", "内容": "c"}])
    df.attrs["next_cursor"] = "1796005280"
    monkeypatch.setattr(svc._router, "route", lambda *a, **k: (df, "fake"))
    out = svc.get_wallstreetcn_lives(channel="test-next-cursor", limit=1, cursor="")
    assert out["next_cursor"] == "1796005280"
    assert out["count"] == 1


def test_wallstreetcn_lives_next_cursor_defaults_empty(monkeypatch):
    df = pd.DataFrame([{"标题": "t"}])
    monkeypatch.setattr(svc._router, "route", lambda *a, **k: (df, "fake"))
    out = svc.get_wallstreetcn_lives(channel="test-next-cursor-empty", limit=1, cursor="")
    assert out["next_cursor"] == ""
