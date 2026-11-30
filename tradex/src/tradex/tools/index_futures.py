"""股指期货升贴水工具（FUTBASIS 下沉，2026-11-30）。

单工具聚合四品种（IF/IH/IC/IM）主力连续的基差、升贴水率、年化与剩余天数，
让盘后复盘经 MCP 一次取到「期指升贴水」（此前 hub 只有 `get_futures_news`
新闻工具，该口径长期标暂缺）。

数据链路：期货走 7727 扩展行情（`data_sources/cffex_fetchers`，独立单例），
现货走 7709 标准协议（`eltdx_fetchers`），口径纯函数在
`service/index_futures_service`——与 TradeX 看板同一份实现。

注册轨：只用 `register(mcp)` 函数轨（`@register_tool` 装饰器轨已删除，
用了会静默消失）。
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from ..service import index_futures_service
from ._mcp_serve import mcp_serve

# 本票（FUTB-01）只落快照；trend / chain 由 FUTB-02、intraday 由 FUTB-04 补齐
SUPPORTED_VIEWS: tuple[str, ...] = ("snapshot",)


async def get_index_futures_basis(view: str = "snapshot") -> str:
    """
    获取股指期货主力连续升贴水（IF 沪深300 / IH 上证50 / IC 中证500 / IM 中证1000）。

    口径：基差 = 期货价 − 现货指数价；升贴水率 = 基差 ÷ 现货 × 100（%）；
    年化 = 升贴水率 ÷ 剩余自然日 × 365（交割日 = 每月第三个周五）。
    负值 = 贴水，正值 = 升水。

    Args:
        view: 视图。当前仅支持 "snapshot"（四品种当前快照）。
            历史趋势与合约链见后续版本。

    Returns:
        快照 JSON：count（有效品种数）+ items[]，每项含 id、name、fut_code、
        fut_price、idx_price、basis、basis_pct、annual、days_to_expiry、oi。
        单品种缺数时该品种字段为 null（不整单失败）。
    """
    view = (view or "snapshot").strip().lower()

    def _build() -> dict:
        if view not in SUPPORTED_VIEWS:
            raise ValueError(
                f"不支持的 view: {view}（当前支持 {'、'.join(SUPPORTED_VIEWS)}）"
            )
        return index_futures_service.snapshot()

    return mcp_serve(
        "get_index_futures_basis",
        _build,
        f"获取股指期货升贴水失败 ({view})",
        value_error_detail="参数错误",
    )


def register(mcp: FastMCP):
    """Register index futures basis tools with the MCP server."""
    mcp.tool()(get_index_futures_basis)
