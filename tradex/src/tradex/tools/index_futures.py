"""股指期货升贴水工具（FUTBASIS 下沉，2026-11-30）。

单工具聚合四品种（IF/IH/IC/IM）主力连续的基差、升贴水率、年化与剩余天数，
让盘后复盘经 MCP 一次取到「期指升贴水」（此前 hub 只有 `get_futures_news`
新闻工具，该口径长期标暂缺）。视图经 `view` 参数切换：`snapshot`（当前快照）/
`trend`（多日日终基差率 + 当前分位）/`chain`（单品种全挂牌合约）/`intraday`。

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

# 视图扩展位：新增视图只改此元组与 _build 分支（未知 view 仍走 ValueError）
SUPPORTED_VIEWS: tuple[str, ...] = ("snapshot", "trend", "chain")


async def get_index_futures_basis(
    view: str = "snapshot", days: int = 20, product: str = "IC"
) -> str:
    """
    获取股指期货主力连续升贴水（IF 沪深300 / IH 上证50 / IC 中证500 / IM 中证1000）。

    口径：基差 = 期货价 − 现货指数价；升贴水率 = 基差 ÷ 现货 × 100（%）；
    年化 = 升贴水率 ÷ 剩余自然日 × 365（交割日 = 每月第三个周五）。
    负值 = 贴水，正值 = 升水。

    Args:
        view: 视图。"snapshot" = 四品种当前快照；"trend" = 多日日终基差率序列
            + 四品种当前年化与分位；"chain" = 单品种全挂牌合约明细。
        days: trend 视图的窗口（20 或 60，其余按 20）。
        product: chain 视图的品种 id（IF/IH/IC/IM，缺省 IC）。

    Returns:
        - snapshot：count + items[]（id/name/fut_code/fut_price/idx_price/
          basis/basis_pct/annual/days_to_expiry/oi）
        - trend：days + series[]（t 日键 + 四品种日终基差率%）+ products[]
          （当前 basis_pct/annual/rank/n；rank 为**窗口**内分位，样本 <20
          返回 50 中性值）
        - chain：ok + id + name + idx_price + rows[]（code/type/expiry/dte/
          fut_price/fut_chg_pct/basis/basis_pct/annual/hist_n/rank/status/
          action）+ percentiles（rank 为合约上市以来全史分位，与 trend 口径不同）
        单品种缺数时该品种字段为 null（不整单失败）。
    """
    view = (view or "snapshot").strip().lower()

    def _build() -> dict:
        if view not in SUPPORTED_VIEWS:
            raise ValueError(
                f"不支持的 view: {view}（当前支持 {'、'.join(SUPPORTED_VIEWS)}）"
            )
        if view == "trend":
            return index_futures_service.trend(days)
        if view == "chain":
            return index_futures_service.chain_detail((product or "IC").strip().upper())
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
