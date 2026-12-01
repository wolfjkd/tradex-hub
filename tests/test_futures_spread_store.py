"""价差日 K 落库测试（SPREAD-02）：SQLite append-only + .bak + 幂等。

落库口径承自便携版 `update.py` 的 `merge_new_rows`（append-only + .bak + 幂等），
落点为 hub `data/futures_spread/spread_daily.db`（SPEC 拍板④）。
测试经 `FUTURES_SPREAD_DATA_DIR` 环境变量指向 tmp 目录，绝不触碰真实 data/。
"""

from __future__ import annotations

import pytest
from tradex.service import futures_spread_store as store


def _bar(date, c, o=None, h=None, l=None):
    o = c if o is None else o
    h = c + 1 if h is None else h
    l = c - 1 if l is None else l
    return {"date": date, "open": o, "high": h, "low": l, "close": c,
            "a_close": c + 100, "b_close": c - 100}


@pytest.fixture()
def tmp_store(monkeypatch, tmp_path):
    monkeypatch.setenv(store.ENV_DATA_DIR, str(tmp_path))
    return tmp_path


class TestAppendBars:
    def test_first_append_creates_db(self, tmp_store):
        r = store.append_bars("IC-IM", [_bar(20240102, 10.0), _bar(20240103, 11.0)])
        assert r["ok"] is True and r["added"] == [20240102, 20240103]
        assert r["backed_up"] is False          # 首建无历史可备份
        db = tmp_store / "spread_daily.db"
        assert db.is_file()
        with store._connect(db) as conn:
            rows = conn.execute(
                "SELECT pair, trade_date, close FROM spread_daily ORDER BY trade_date"
            ).fetchall()
        assert rows == [("IC-IM", 20240102, 10.0), ("IC-IM", 20240103, 11.0)]

    def test_idempotent_reappend(self, tmp_store):
        bars = [_bar(20240102, 10.0), _bar(20240103, 11.0)]
        store.append_bars("IC-IM", bars)
        r = store.append_bars("IC-IM", bars)
        assert r["added"] == [] and r["skipped"] == 2 and r["backed_up"] is False
        assert store.load_bars("IC-IM") == [{**b, "source": ""} for b in bars]  # 行未被改写

    def test_backup_only_when_new_rows(self, tmp_store):
        bak = tmp_store / "spread_daily.db.bak"
        store.append_bars("IC-IM", [_bar(20240102, 10.0)])
        assert not bak.exists()
        r = store.append_bars("IC-IM", [_bar(20240102, 10.0)])  # 全部已存在 → 不备份
        assert r["backed_up"] is False and not bak.exists()
        r = store.append_bars("IC-IM", [_bar(20240104, 12.0)])  # 有新行 → 先 .bak
        assert r["backed_up"] is True and bak.is_file()
        with store._connect(bak) as conn:
            dates = [d for (d,) in conn.execute(
                "SELECT trade_date FROM spread_daily WHERE pair='IC-IM'")]
        assert dates == [20240102]               # .bak 是追加前的快照

    def test_append_only_never_rewrites(self, tmp_store):
        """同日期再给不同价格：INSERT OR IGNORE，历史行绝不被改写。"""
        store.append_bars("IC-IM", [_bar(20240102, 10.0)])
        store.append_bars("IC-IM", [_bar(20240102, 999.0)])
        assert store.load_bars("IC-IM")[0]["close"] == 10.0

    def test_pairs_isolated(self, tmp_store):
        store.append_bars("IC-IM", [_bar(20240102, 10.0)])
        store.append_bars("IF-IH", [_bar(20240102, 3.0)])
        assert store.load_bars("IC-IM")[0]["close"] == 10.0
        assert store.load_bars("IF-IH")[0]["close"] == 3.0

    def test_partial_new_dates(self, tmp_store):
        """新旧混合：只追加缺失日期（幂等 + 增量并存）。"""
        store.append_bars("IC-IM", [_bar(20240102, 10.0)])
        r = store.append_bars("IC-IM", [_bar(20240102, 10.0), _bar(20240103, 11.0)])
        assert r["added"] == [20240103] and r["skipped"] == 1

    def test_source_recorded(self, tmp_store):
        store.append_bars("IC-IM", [_bar(20240102, 10.0)], source="tq+tq")
        assert store.load_bars("IC-IM")[0]["source"] == "tq+tq"

    def test_unsorted_input_normalized(self, tmp_store):
        r = store.append_bars("IC-IM", [_bar(20240105, 3.0), _bar(20240104, 2.0)])
        assert r["added"] == [20240104, 20240105]
        assert [b["date"] for b in store.load_bars("IC-IM")] == [20240104, 20240105]


class TestLoadBars:
    def test_missing_db_empty(self, tmp_store):
        assert store.load_bars("IC-IM") == []

    def test_unknown_pair_empty(self, tmp_store):
        store.append_bars("IC-IM", [_bar(20240102, 10.0)])
        assert store.load_bars("IF-IM") == []
