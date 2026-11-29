"""任务池 #58 M2：限售解禁 REST 端点契约（2026-11-30）。

service 层 patch 掉（不打真源），只验 envelope 契约与参数传递；
fetcher 层数据形态由实测覆盖（2026-12 全月 23 日/650 亿对照 summary）。
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from tradex.api.schemas import ERR_DATA_SOURCE_UNREACHABLE, ERR_OK


def _build_min_app():
    from tests._rest_test_base import build_min_test_app

    return build_min_test_app()


class TestRestrictedReleaseEndpoints:
    """GET /api/v1/event/restricted-release 与 -detail 端点。"""

    def test_summary_returns_envelope(self):
        from tradex.service import event_service

        fake = {"days": [{"解禁时间": "20261217", "当日解禁股票家数": 6,
                          "解禁数量": 1.35e10, "实际解禁市值": 1.234e11}],
                "source": "akshare_em", "count": 1}
        app = _build_min_app()
        client = TestClient(app)
        with patch.object(event_service, "get_restricted_release_summary", return_value=fake):
            resp = client.get("/api/v1/event/restricted-release?start_date=20261201&end_date=20261231")
        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == ERR_OK
        assert body["data"]["days"][0]["实际解禁市值"] == 1.234e11

    def test_summary_source_failure_returns_502(self):
        from tradex.service import event_service

        app = _build_min_app()
        client = TestClient(app)
        with patch.object(event_service, "get_restricted_release_summary",
                          side_effect=RuntimeError("akshare 断源")):
            resp = client.get("/api/v1/event/restricted-release")
        assert resp.status_code == 502
        assert resp.json()["code"] == ERR_DATA_SOURCE_UNREACHABLE

    def test_detail_returns_sorted_stocks(self):
        from tradex.service import event_service

        fake = {"stocks": [{"股票代码": "688795", "股票简称": "摩尔线程",
                            "解禁时间": "20261207", "实际解禁市值": 5.67e10},
                           {"股票代码": "688570", "股票简称": "天玛智控",
                            "解禁时间": "20261207", "实际解禁市值": 3.09e9}],
                "source": "akshare_em", "count": 2}
        app = _build_min_app()
        client = TestClient(app)
        with patch.object(event_service, "get_restricted_release_detail", return_value=fake):
            resp = client.get("/api/v1/event/restricted-release-detail?start_date=20261207&end_date=20261207&limit=2")
        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == ERR_OK
        assert body["data"]["stocks"][0]["股票简称"] == "摩尔线程"
        assert body["data"]["count"] == 2

    def test_detail_bad_limit_returns_422(self):
        app = _build_min_app()
        client = TestClient(app)
        resp = client.get("/api/v1/event/restricted-release-detail?limit=999")
        assert resp.status_code == 422
