"""股指期货升贴水工具（FUTBASIS 下沉，2026-11-30）。

单工具聚合四品种（IF/IH/IC/IM）主力连续的基差、升贴水率、年化与剩余天数，
让盘后复盘经 MCP 一次取到「期指升贴水」（此前 hub 只有 `get_futures_news`
新闻工具，该口径长期标暂缺）。视图经 `view` 参数切换：`snapshot`（当前快照）/
`trend`（多日日终基差率 + 当前分位）/`chain`（单品种全挂牌合约）/`intraday`。

数据链路：期货走 7727 扩展行情（`data_sources/cffex_fetchers`，独立单例），
现货走 7709 标准协议（`eltdx_fetchers`），口径纯函数在
`service/index_futures_service`——与 TradeX 看板同一份实现。

缓存（FUTB-03）：四视图共用「过期先返旧值 + 后台单飞刷新」语义，完整数据 60s /
残缺 15s / 空 5s。请求线程不等上游：有旧值立返（信封标 `stale`），无旧值最多等
5s 后返空态（标 `loading`）并继续后台拉取；网关启动时已预热快照。

注册轨：只用 `register(mcp)` 函数轨（`@register_tool` 装饰器轨已删除，
用了会静默消失）。
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from ..service import index_futures_service
from ._mcp_serve import mcp_serve

# 视图扩展位：新增视图要同步四处——本元组、下方 `_build` 派发、service 的
# `cache_key` 与 `ttl_policy`（漏改 ttl_policy 会让新视图落错 TTL 档，FUTB-04 实证）。
# 未知 view 仍走 ValueError。
SUPPORTED_VIEWS: tuple[str, ...] = ("snapshot", "trend", "chain", "intraday")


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
            + 四品种当前年化与分位；"chain" = 单品种全挂牌合约明细；
            "intraday" = 当日分时基差率（期货 × 指数分钟线按 HHMM 对齐）。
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
        - intraday：day + series[]（t = HHMM，IF/IH/IC/IM 分时基差率%）；
          只取两侧分钟线的**交集**（缺分钟不补齐）；收盘/非交易时段
          series 为空是合法答案（不是失败）
        单品种缺数时该品种字段为 null 或键缺失（不整单失败）。

        缓存状态位（所有视图）：cache_hit=true 命中未过期缓存；stale=true 返的
        是过期旧值（后台正在刷新）；loading=true 无旧值且等满 5s（后台继续拉）；
        cached_at 为数据构建时刻。刷新失败且无旧值时附 error 字段（空态 + 原因）。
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
        if view == "intraday":
            return index_futures_service.intraday()
        return index_futures_service.snapshot()

    # 出口仍走 mcp_serve 单点直出（出口形态护栏 `check_exit_shapes.py` 只认这一形态，
    # 换 asyncio.to_thread 包裹会被判成「手写出口」→ 需改护栏或新增豁免行，均不在
    # 本票边界内）。冷启等待上限 5s 由 FIRST_WAIT_SEC 兜住，且网关启动预热后首调即命中。
    return mcp_serve(
        "get_index_futures_basis",
        _build,
        f"获取股指期货升贴水失败 ({view})",
        value_error_detail="参数错误",
    )


def register(mcp: FastMCP):
    """Register index futures basis tools with the MCP server."""
    mcp.tool()(get_index_futures_basis)
