"""期指升贴水 REST 端点（FUTB-05，2026-11-30）。

D2「MCP + REST 双入口同源」：REST **不复制任何组装逻辑**——视图派发复用
`service/index_futures_service.build_view`（与 MCP 工具同一个函数），取数与缓存
也都在该 service，REST 层只做「参数 → 派发 → 信封」三段。

本文件锁四件事：

1. 四个视图经 REST 都取得到，且**恰好**命中一次对应的 service 入口
   （不二次取数、不在路由层组装）；
2. 错误语义只走 `routes/_helpers.serve_envelope`（硬约定 9）：非法 view →
   400 + 40001（ValueError 分支）；service 抛非 ValueError → 502 + 50001；
3. chain 的未知品种是**看板 REST 契约**（200 信封 + `{"ok": False, "reason"}`），
   REST 层不得把它改写成 400；
4. 端点粒度 = **单路径聚合**（D2 只要求 REST 能取到四视图，计数 89→90 只加
   一个路径；看板四路径由 FUTB-06 的 shim 继续持有，hub 不复制其路径形状）。
"""

import ast

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tradex.api import routes as rest_routes  # noqa: E402
from tradex.api.schemas import ERR_BAD_REQUEST, ERR_DATA_SOURCE_UNREACHABLE  # noqa: E402
from tradex.service import index_futures_service as svc  # noqa: E402
from tradex.tools import index_futures as tool_mod  # noqa: E402

PATH = "/api/v1/futures/basis"

# 每视图一份哨兵返回体：只要 REST 原样透出，即证明「不复制组装逻辑」。
SENTINELS = {
    "snapshot": {"items": [{"id": "IF", "basis_pct": -0.771}], "count": 1, "cached_at": "10:00:00"},
    "trend": {
        "days": 60,
        "series": [{"t": 20261128, "IF": -0.5123, "IC": -0.8388}],
        "products": [{"id": "IF", "rank": 18.3}],
        "cached_at": "10:00:00",
    },
    "chain": {
        "ok": True,
        "id": "IC",
        "name": "中证500",
        "idx_price": 6000.0,
        "rows": [{"code": "IC2612", "basis_pct": -0.8388}],
        "percentiles": {"n": 260, "p50": -1.0},
        "cached_at": "10:00:00",
    },
    "intraday": {"day": "20261130", "series": [{"t": 931, "IF": 0.2168}], "cached_at": "10:00:00"},
}

ENTRY_OF = {
    "snapshot": "snapshot",
    "trend": "trend",
    "chain": "chain_detail",
    "intraday": "intraday",
}


def _client() -> TestClient:
    """轻量 app（仅挂 REST 聚合 router）：验证成功路径的返回体同源。"""
    app = FastAPI(routes=[])
    app.include_router(rest_routes.router, prefix="/api/v1")
    return TestClient(app)


def _gateway_client() -> TestClient:
    """真网关 app：错误码映射（400→40001 / 502→50001）在 http_server 的 handler 里。

    不进入 lifespan（不用 `with`）：MCP 子 app 的 task group 只在长连接需要，
    本文件全是短请求；预热在 pytest 环境本就会跳过（`utils/warmup.py`）。
    """
    from tradex.http_server import build_app
    from tradex.server import mcp

    return TestClient(build_app(mcp), base_url="http://localhost:8000")


def _recorder(calls: list, name: str, result: dict):
    def _fn(*args, **kwargs):
        calls.append((name, args, kwargs))
        return result

    return _fn


def _route_tree() -> "ast.Module":
    """路由模块 AST（结构锁用 AST 而非源码子串——不因注释/文档措辞变化误红）。"""
    import inspect

    from tradex.api.routes import futures as futures_routes

    return ast.parse(inspect.getsource(futures_routes))


def _called_names() -> set[str]:
    """路由模块内被调用的函数名（含属性调用取末段）。"""
    return {
        node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        for node in ast.walk(_route_tree())
        if isinstance(node, ast.Call)
    }


def _imported_modules() -> set[str]:
    """路由模块 import 的完整模块名（`from X import Y` 取 X）。"""
    mods: set[str] = set()
    for node in ast.walk(_route_tree()):
        if isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
        elif isinstance(node, ast.Import):
            mods.update(alias.name for alias in node.names)
    return mods


class TestFourViewsSameSource:
    @pytest.mark.parametrize("view", ["snapshot", "trend", "chain", "intraday"])
    def test_each_view_hits_its_service_entry_once(self, monkeypatch, view):
        """四视图可取 + 每请求只触一次对应 service 入口（不二次取数）。"""
        calls: list = []
        entry = ENTRY_OF[view]
        monkeypatch.setattr(svc, entry, _recorder(calls, entry, SENTINELS[view]))

        r = _client().get(PATH, params={"view": view})

        assert r.status_code == 200
        assert r.json() == {"code": 0, "data": SENTINELS[view], "msg": "ok"}
        assert [c[0] for c in calls] == [entry], f"视图 {view} 派发不应触达其他入口"

    def test_default_view_is_snapshot(self, monkeypatch):
        calls: list = []
        monkeypatch.setattr(svc, "snapshot", _recorder(calls, "snapshot", SENTINELS["snapshot"]))

        r = _client().get(PATH)

        assert r.json()["data"] == SENTINELS["snapshot"]
        assert len(calls) == 1

    def test_view_is_case_and_space_insensitive(self, monkeypatch):
        calls: list = []
        monkeypatch.setattr(svc, "trend", _recorder(calls, "trend", SENTINELS["trend"]))

        r = _client().get(PATH, params={"view": "  TREND "})

        assert r.status_code == 200 and len(calls) == 1

    def test_trend_passes_days_through(self, monkeypatch):
        seen: dict = {}

        def _trend(days):
            seen["days"] = days
            return SENTINELS["trend"]

        monkeypatch.setattr(svc, "trend", _trend)

        assert _client().get(PATH, params={"view": "trend", "days": 60}).status_code == 200
        assert seen == {"days": 60}

    def test_chain_normalizes_product(self, monkeypatch):
        seen: dict = {}

        def _chain(product):
            seen["product"] = product
            return SENTINELS["chain"]

        monkeypatch.setattr(svc, "chain_detail", _chain)

        assert _client().get(PATH, params={"view": "chain", "product": "ic"}).status_code == 200
        assert seen == {"product": "IC"}

    def test_mcp_and_rest_share_one_dispatcher(self, monkeypatch):
        """D2 同源的行为锚：两条入口调同一个 `build_view`（同函数、同参数、同返回）。"""
        import asyncio

        calls: list = []

        def _dispatch(view, days, product):
            calls.append((view, days, product))
            return {"ok": True}

        monkeypatch.setattr(svc, "build_view", _dispatch)

        r = _client().get(PATH, params={"view": "trend", "days": 60})
        asyncio.run(tool_mod.get_index_futures_basis(view="trend", days=60))

        assert r.status_code == 200
        assert calls == [("trend", 60, "IC"), ("trend", 60, "IC")]


class TestErrorSemantics:
    """rule 9 唯一语义：HTTPException 穿透 / ValueError→400 / 其余→502。"""

    def test_invalid_view_is_400_with_bad_request_code(self):
        r = _gateway_client().get(PATH, params={"view": "bogus"})

        assert r.status_code == 400
        body = r.json()
        assert body["code"] == ERR_BAD_REQUEST
        assert "bogus" in body["msg"]
        assert "intraday" in body["msg"], "错误文案应列出全部支持视图"

    def test_service_failure_is_502_with_data_source_code(self, monkeypatch):
        def _boom():
            raise RuntimeError("7727 断源")

        monkeypatch.setattr(svc, "snapshot", _boom)

        r = _gateway_client().get(PATH)

        assert r.status_code == 502
        body = r.json()
        assert body["code"] == ERR_DATA_SOURCE_UNREACHABLE
        assert "7727 断源" in body["msg"]

    def test_no_local_error_helper_in_route_module(self):
        """错误语义只走 serve_envelope：路由层无 try/except、无本地 HTTPException。"""
        names = _called_names()
        assert "serve_envelope" in names
        assert "HTTPException" not in names
        assert not [n for n in ast.walk(_route_tree()) if isinstance(n, ast.Try)]


class TestChainContract:
    def test_unknown_product_stays_200_envelope(self, monkeypatch):
        """chain 未知品种是看板 REST 契约（200 + ok=False），不是 400。"""
        monkeypatch.setattr(
            svc, "chain_detail", lambda product: {"ok": False, "reason": f"未知品种 {product}"}
        )

        r = _client().get(PATH, params={"view": "chain", "product": "ZZ"})

        assert r.status_code == 200
        assert r.json()["data"] == {"ok": False, "reason": "未知品种 ZZ"}


class TestRouteShape:
    def test_single_path_registered(self):
        """端点粒度定死：单路径聚合（计数 89→90 只加一个路径）。"""
        app = FastAPI(routes=[])
        app.include_router(rest_routes.router, prefix="/api/v1")
        schema = app.openapi()

        assert PATH in schema["paths"]
        assert set(schema["paths"][PATH]) == {"get"}
        futures_paths = [p for p in schema["paths"] if p.startswith("/api/v1/futures")]
        assert futures_paths == [PATH]

    def test_route_depends_on_service_not_tools(self):
        """分层：routes 只调 service，不 import tools（tools 会把 FastMCP 拖进 API 层）。"""
        mods = _imported_modules()
        assert [m for m in mods if "tools" in m] == []
        assert "service" in mods  # `from ...service import index_futures_service`（相对导入，level=3）

    def test_no_extra_cache_layer_in_route(self):
        """不另加缓存层：路由模块不 import 任何 cache 相关模块。"""
        mods = _imported_modules()
        assert [m for m in mods if "cache" in m.lower()] == []
