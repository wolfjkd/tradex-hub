"""股指期货升贴水 REST 端点（FUTB-05，2026-11-30）。

路径前缀：/api/v1（由 http_server.py 挂载时加上）。

端点：
- GET /futures/basis?view=&days=&product=   四品种升贴水四视图
  （snapshot 快照 / trend 多日趋势 / chain 合约链 / intraday 当日分时）

**双入口同源（D2）**：本文件不组装、不取数、不另加缓存层——视图归一与派发
复用 `service/index_futures_service.build_view`（MCP 工具 `get_index_futures_basis`
调的是同一个函数），取数与缓存也全在该 service，因此 REST 的 `data` 段与 MCP
的返回体逐字段一致，不存在第二份口径。

分层：routes 只依赖 service（**不 import tools**——tools 会把
`mcp.server.fastmcp` 拖进 API 层，且违背「routes 只调 service + 包信封」的
既有惯例）。

**端点粒度**：单路径 + `view` 参数聚合，而非照抄看板 `/api/futures/{basis,
trend,chain,intraday}` 四路径。理由：D2 的验收是「REST 89→90」，只加一个路径；
看板四路径是前端契约，由 FUTB-06 的 re-export shim 继续持有，hub 侧再拆一套
等价路径等于凭空多出第二处契约漂移面。

**错误语义**：只走 `routes/_helpers.serve_envelope`（硬约定 9 唯一口径）——
HTTPException 原样穿透 / ValueError → 400 + 40001 / 其余 → 502 + 50001。
本文件不自带错误转换、不做 try/except 包裹（不要新增本地 error helper）。
"""

from __future__ import annotations

from fastapi import APIRouter, Query
from ._helpers import serve_envelope

from ...api.schemas import Envelope
from ...service import index_futures_service

router = APIRouter(prefix="/futures", tags=["futures"])


@router.get("/basis", response_model=Envelope[dict])
def get_futures_basis(
    view: str = Query(
        "snapshot",
        description="视图：snapshot 当前快照 / trend 多日日终基差率 / chain 单品种合约链 / intraday 当日分时",
    ),
    days: int = Query(20, description="仅 trend：窗口 20 或 60（其余按 20）"),
    product: str = Query("IC", description="仅 chain：品种 id（IF/IH/IC/IM）"),
) -> Envelope[dict]:
    """股指期货升贴水四视图（与 MCP 工具 `get_index_futures_basis` 同源同参）。"""
    return serve_envelope(
        lambda: index_futures_service.build_view(view, days, product)
    )
