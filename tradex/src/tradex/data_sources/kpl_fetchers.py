"""
开盘啦（KPL / longhuvip）数据源 fetch_fn 包装器。

对应交接文档 07（T1' 逆向摸排）+ 09（T3 适配器施工）。接口参数组合来自
GitHub 开源抓包文档（LowellLee/kpl 的 KPL接口.md 等），并于 2026-11-07
本机逐接口实测验证（errcode=0）。

实测结论（2026-11-07，全接口免鉴权直连）：
  - 域名按用途分四个：apphq / apphwhq（涨停实时）/ apphwshhq（情绪·板块
    实时）/ apphis（历史）。07 号交接曾用 apphq 打涨停实时导致参数错。
  - UA 必须是安卓 Dalvik（app 自带 UA），07 号交接用的 UA "ad" 会得到
    errcode=1020「参数出错」。
  - 涨停接口 a=DailyLimitPerformance 的 PidType 只接受 1~5（1 首板 …
    5 更高连板），传 0 报 1020——"全量" 由本层循环 1~5 拼接。
  - 涨停行是无字段名的位置数组（实测 23 位；文档注释 21 位），字段映射
    见 KPL_LIMIT_UP_FIELDS，尾部未知位不消费。
  - DeviceID/Token 用社区文档样例值即可（多数接口不校验其真实性）。
  - **竞价榜是例外**：``MorningBiddingList`` 强制校验 ``Token`` + ``UserID``，
    缺失时上游照样回 errcode=0 但 info 恒为空（2026-12-03 竞价时段实测，
    实时 6 种 PidType/Type 组合、历史 4 个交易日全部为空；补上鉴权后
    实时 60 行、历史 60 行）。鉴权值走 ``KPL_TOKEN``/``KPL_USER_ID`` 环境变量，
    不硬编码 —— 本仓为公开仓，且 Token 系他人账号凭据、会过期。
  - 历史保留期实测至少覆盖 2 个交易日（2026-12-03 查 12-02、12-01 均有 60 行），
    更早的 2026-11-28（周六）为空属非交易日，非保留期问题。

设计原则：
  - 失败抛异常由 SmartRouter 记账降级（2026-09-28 审计纪律）
  - 直连铁律：Session trust_env=False，禁读 HTTP(S)_PROXY
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd
import requests

logger = logging.getLogger("tradex.kpl")

# 域名（2026-11-07 实测；apphwhq 的 w 是涨停实时专用，apphwshhq 是沪端）
KPL_HQ = "https://apphq.longhuvip.com/w1/api/index.php"       # 实时通用
KPL_HWHQ = "https://apphwhq.longhuvip.com/w1/api/index.php"   # 涨停实时
KPL_SHHQ = "https://apphwshhq.longhuvip.com/w1/api/index.php"  # 情绪/板块实时
KPL_HIS = "https://apphis.longhuvip.com/w1/api/index.php"     # 历史

KPL_HEADERS = {
    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 14; V2178A Build/UP1A.231005.007)",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
}
KPL_DEVICE_ID = "d66474b3-fd78-3a95-a56d-76e29e765ea3"  # 社区文档样例设备号
KPL_TIMEOUT = 30

# 涨停行字段映射（位置索引 → 语义名）。来源： LowellLee/kpl 文档示例 32/33
# 的逐位注释 + 2026-11-07 实测（PidType=5 为 23 位）。0 起。
KPL_LIMIT_UP_FIELDS: dict[int, str] = {
    0: "code",
    1: "name",
    4: "limit_up_time",        # 涨停时间 epoch 秒
    5: "reason",               # 涨停原因（KPL 题材口径）
    6: "seal_amount",          # 当前封单额（元）
    7: "max_seal_amount",      # 最大封单额（元）
    8: "main_net_inflow",      # 主力净额（元）
    9: "main_buy",             # 主力买入（元）
    10: "main_sell",           # 主力卖出（元）
    11: "turnover",            # 成交额（元）
    12: "board_tags",          # 板块/属性串（顿号分隔）
    13: "actual_circulation",  # 实际流通（元）
    14: "actual_turnover_rate",  # 实际换手（%）
    17: "amplitude",           # 振幅（%）
    19: "kpl_board_code",      # KPL 概念板块码（801xxx）
    20: "board_limit_up_count",  # 该板块涨停家数
}

# 精选板块行字段映射（19 位；来源：文档示例 21 逐位注释）
KPL_BOARD_FIELDS: dict[int, str] = {
    0: "kpl_board_code",
    1: "name",
    2: "strength",          # 强度（KPL 板块强度值）
    3: "pct_change",        # 涨幅（%）
    4: "speed",             # 涨速
    5: "turnover",          # 成交额（元）
    6: "main_net_inflow",   # 主力净额（元）
    7: "main_buy",
    8: "main_sell",
    9: "vol_ratio",         # 量比
    10: "circulation_value",  # 流通值
    12: "big_order_net_3m",   # 300万大单净额
    13: "market_cap",         # 总市值
    14: "institution_change",  # 机构增仓
}

# 破板（炸板）行字段映射（18 位；2026-12-03 实测 + ken196502 仓库逐位注释交叉核对）
KPL_BROKEN_FIELDS: dict[int, str] = {
    0: "code",
    1: "name",
    4: "price",                # 现价（元）
    5: "pct_change",           # 当日涨幅（%）
    6: "board_tags",           # 题材/板块串（顿号分隔）
    7: "main_net_inflow",      # 主力净额（元，常为 0）
    8: "main_buy",
    9: "main_sell",
    10: "turnover",            # 成交额（元）
    11: "actual_circulation",  # 实际流通（元）
    12: "actual_turnover_rate",  # 实际换手（%）
    14: "amplitude",           # 振幅（%）
    17: "seal_before_break",   # 炸板前封单（元）
}

# 竞价行字段映射（17 位；来源：文档示例 19 逐位注释）
KPL_BIDDING_FIELDS: dict[int, str] = {
    0: "code",
    1: "name",
    2: "pre_close",
    3: "pct_change",          # 实时涨幅（%）
    4: "bid_buy_amount",      # 涨停委买额（元）
    5: "bid_pct_change",      # 竞价涨幅（%）
    6: "bid_net_amount",      # 竞价净额（元）
    7: "bid_turnover_rate",   # 竞价换手（%）
    8: "bid_turnover",        # 竞价成交额（元）
    9: "bid_buy_20m",         # 20分后委买（元）
    11: "board_tags",
    12: "actual_circulation",
    16: "ladder_tag",         # 连板标签，如 "6天4板"
}

_session: requests.Session | None = None


class KplBusinessError(RuntimeError):
    """KPL 业务性应答错误（如 errcode=1020：参数无效/当日数据尚未发布）。

    与 HTTP/解析类错误区分：这不是源故障，不应计入 SmartRouter 连败与拉黑。
    """


def _kpl_session() -> requests.Session:
    """KPL 会话（懒初始化）。铁律：国内接口直连，禁读代理环境变量。"""
    global _session
    if _session is None:
        _session = requests.Session()
        _session.trust_env = False
        _session.headers.update(KPL_HEADERS)
    return _session


def _kpl_get(base: str, params: dict[str, Any]) -> dict[str, Any]:
    """GET 一帧 KPL 应答并校验 errcode。

    Raises:
        RuntimeError: errcode 非 "0"（含 1020 参数出错）或应答结构异常。
        requests.HTTPError / Timeout: HTTP 层错误。
    """
    try:
        resp = _kpl_session().get(base, params=params, timeout=KPL_TIMEOUT)
        resp.raise_for_status()
    except Exception as e:
        logger.warning("kpl request failed (a=%s): %s", params.get("a"), e)
        raise
    payload = resp.json()
    errcode = str(payload.get("errcode", ""))
    if errcode != "0":
        exc_type = KplBusinessError if errcode == "1020" else RuntimeError
        raise exc_type(
            f"KPL {params.get('a')} 返回 errcode={errcode} "
            f"errmsg={payload.get('errmsg')!r}"
        )
    return payload


def _rows_to_df(rows: list, fields: dict[int, str]) -> pd.DataFrame:
    """位置数组行 → 命名 DataFrame（映射外的位置忽略）。"""
    if not rows:
        return pd.DataFrame()
    records = []
    for row in rows:
        if not isinstance(row, list):
            continue
        records.append({name: row[i] for i, name in fields.items() if i < len(row)})
    return pd.DataFrame(records)


def _common_params(apiv: str, version: str, **extra: Any) -> dict[str, Any]:
    """KPL 公共参数（PhoneOSNew/DeviceID/VerSion/apiv）。"""
    return {
        "PhoneOSNew": "1",
        "DeviceID": KPL_DEVICE_ID,
        "VerSion": version,
        "apiv": apiv,
        **extra,
    }


def _auth_params() -> dict[str, str]:
    """竞价榜鉴权参数（Token + UserID 必须成对出现）。

    竞价榜是 KPL 里少数强制鉴权的接口：缺 Token 不报错、只静默返回空列表，
    因此这里改为显式抛业务异常，让上层报"未配置"而不是"无数据"。

    Raises:
        KplBusinessError: 未配置 KPL_TOKEN / KPL_USER_ID。
    """
    from tradex.config import config  # 延迟 import：确保 .env 已加载

    token = str(getattr(config, "KPL_TOKEN", "") or "").strip()
    user_id = str(getattr(config, "KPL_USER_ID", "") or "").strip()
    if not token or not user_id:
        raise KplBusinessError(
            "KPL 竞价榜需要鉴权：请在 .env 配置 KPL_TOKEN 与 KPL_USER_ID"
            "（缺值时上游静默返回空列表，不报错）"
        )
    return {"Token": token, "UserID": user_id}


# ============================================================
# 涨停复盘 — kpl_limit_up（实时 + 历史，PidType 1~5）
# ============================================================

def fetch_kpl_limit_up(
    date: str = "",
    pid_type: int = 0,
    **kwargs,
) -> pd.DataFrame:
    """KPL 涨停复盘（代码/涨停时间/原因/封单/主力/板块码/连板板位）。

    Args:
        date: 交易日 ``YYYY-MM-DD``（或 ``YYYYMMDD``，自动转格式）。
            空 = 实时（最近交易日/盘中实时）。
        pid_type: 板位 1~5（1 首板…5 更高连板）；0 = 全部（循环 1~5 拼接）。

    Returns:
        DataFrame：列见 KPL_LIMIT_UP_FIELDS，另加 ladder 列（板位 1~5）。
    """
    day = _normalize_day(date)

    def one(pid: int) -> pd.DataFrame:
        if day:
            # 历史接口（文档原文组合，VerSion/apiv 用 5.7.0.12/w31）
            payload = _kpl_get(
                KPL_HIS,
                _common_params("w31", "5.7.0.12", Order="0", st="1000",
                               a="DailyLimitPerformance", c="HisHomeDingPan",
                               Index="0", PidType=str(pid), Type="4", Day=day),
            )
        else:
            # 实时接口（apphwhq + HomeDingPan，VerSion 5.18.0.2/w39）
            payload = _kpl_get(
                KPL_HWHQ,
                _common_params("w39", "5.18.0.2", Order="0", st="2000",
                               a="DailyLimitPerformance", c="HomeDingPan",
                               Index="0", PidType=str(pid), Type="4"),
            )
        info = payload.get("info") or []
        # info 结构：[ [ 行, 行, ... ] ]（单元素包裹），部分应答直接是行数组
        rows = info[0] if info and isinstance(info[0], list) and info[0] and isinstance(info[0][0], list) else info
        df = _rows_to_df(rows, KPL_LIMIT_UP_FIELDS)
        if not df.empty:
            df.insert(0, "ladder", pid)  # 板位（1 首板 … 5 更高）
        return df

    pids = range(1, 6) if int(pid_type) == 0 else [int(pid_type)]
    frames = [one(p) for p in pids]
    frames = [f for f in frames if not f.empty]
    if not frames:
        # QI-STD-26（工单 17）：全部板位零数据不再折叠空表——独占源无降级目标，
        # 假「今日无涨停」对情绪看板是危险误读，如实报错（含非交易日可能）。
        raise RuntimeError(
            "KPL 涨停池全部板位零数据（可能为非交易日或接口结构变化）: "
            f"date={date or 'realtime'}"
        )
    return pd.concat(frames, ignore_index=True)


# ============================================================
# 市场情绪 — kpl_sentiment（涨停/跌停/炸板率 + 情绪值/连板高度）
# ============================================================

def fetch_kpl_sentiment(**kwargs) -> dict[str, Any]:
    """KPL 市场情绪读数（实时）。

    Returns:
        dict：limit_up / limit_down / zhaban / zhaban_rate（RiseFallAnalysis）
        + strength / ladder_height / ztjs（ChangeStatistics 情绪指标）+ day。
    """
    rise = _kpl_get(
        KPL_SHHQ,
        _common_params("w43", "5.22.0.2", a="RiseFallAnalysis", c="HomeDingPan"),
    )
    out: dict[str, Any] = {}
    info = (rise.get("info") or [None])[0]
    if isinstance(info, list) and len(info) >= 7:
        out.update({
            "limit_up": info[0],        # 涨停家数
            "limit_down": info[1],      # 跌停家数
            "natural_limit_up": info[2],  # 自然涨停
            "once_limit_down": info[3],   # 曾跌停
            "zhaban_rate": info[4],       # 炸板率（%）
            "zhaban": info[5],            # 炸板家数
            "day": info[6],               # 应答日期
        })
    try:
        stat = _kpl_get(KPL_HQ, {"a": "ChangeStatistics", "st": "10", "c": "HomeDingPan"})
        item = (stat.get("info") or [{}])[0]
        if isinstance(item, dict) and item:
            extras = {
                "strength": item.get("strong"),       # KPL 情绪指标（0-100）
                "ladder_height": item.get("lbgd"),    # 连板高度
                "ztjs": item.get("ztjs"),             # 涨停家数
                "day": item.get("Day") or out.get("day"),
            }
            # 只并入非 None 键：空应答不能让主读数结构被 None 污染
            out.update({k: v for k, v in extras.items() if v is not None})
    except Exception as exc:  # noqa: BLE001 - 情绪指标失败不拖垮主读数
        logger.debug("fetch_kpl_sentiment: ChangeStatistics failed: %s", exc)
        out["strength_error"] = str(exc)
    if not out:
        raise RuntimeError("KPL 情绪应答结构异常（info 为空）")
    return out


# ============================================================
# 精选板块 — kpl_boards（801xxx 板块强度/主力净额）
# ============================================================

def fetch_kpl_boards(date: str = "", **kwargs) -> pd.DataFrame:
    """KPL 精选板块列表（801xxx 板块码/强度/涨幅/主力净额）。

    Args:
        date: 交易日 ``YYYY-MM-DD``；空 = 实时。

    Returns:
        DataFrame：列见 KPL_BOARD_FIELDS。
    """
    day = _normalize_day(date)
    if day:
        payload = _kpl_get(
            KPL_HIS,
            _common_params("w41", "5.20.0.2", Order="1", st="60",
                           a="RealRankingInfo", c="ZhiShuRanking", PhoneOSNew="1",
                           RStart="0925", REnd="1500", Index="0",
                           Date=day, Type="5", ZSType="7"),
        )
    else:
        payload = _kpl_get(
            KPL_SHHQ,
            _common_params("w44", "5.23.0.4", Order="1", st="60",
                           a="RealRankingInfo", c="ZhiShuRanking",
                           RStart="0925", REnd="1500", Index="0",
                           Type="1", ZSType="7"),
        )
    rows = payload.get("list") or []
    return _rows_to_df(rows, KPL_BOARD_FIELDS)


# ============================================================
# 竞价涨停委买额 — kpl_bidding（MorningBiddingList）
# ============================================================

def _bidding_auth() -> dict[str, str]:
    """竞价榜凭据：优先用 KPL_BIDDING_* 覆盖对，否则回落到主账号。

    2026-12-03 实测：竞价榜应答里的 ``status`` 是服务端给出的账号权限位，
    自有账号（``241029``）在该接口上恒为 ``0``、恒空表；社区账号（``2675923``）
    恒为 ``1`` 且实时/历史均 60 行。``UserID`` 与 ``Token`` 必须配对，权限位
    挂在账号记录上——因此这不是凭据错误，补任何参数、换任何 UA/版本/设备都
    不会改变结果（同日已逐条排除，见 CHANGELOG「Known issue」）。

    老板 2026-12-03 决定：**不再为打通自有账号通道投入**，竞价榜长期沿用
    这对社区凭据，其余 KPL 接口继续用主账号。该凭据没有密码，无法自动续期，
    失效后本接口回到静默空表——用 ``scripts/check_kpl_credential.py`` 判定
    （它会打印 ``status``，区分"无权限"与"当天无数据"）。
    """
    from tradex.config import config  # 延迟 import：确保 .env 已加载

    token = str(getattr(config, "KPL_BIDDING_TOKEN", "") or "").strip()
    user_id = str(getattr(config, "KPL_BIDDING_USER_ID", "") or "").strip()
    if token and user_id:
        return {"Token": token, "UserID": user_id}
    return _auth_params()


def fetch_kpl_bidding_payload(
    date: str = "",
    user_id: str = "",
    token: str = "",
) -> dict[str, Any]:
    """竞价榜**原始应答**（保留 ``status`` 权限位），供自检与诊断使用。

    2026-12-03 实测：应答里的 ``status`` 是服务端给出的**账号权限位**，
    同一请求下社区账号 ``status=1`` 且有 60 行，自有账号 ``status=0`` 恒空；
    且 ``UserID`` 与 ``Token`` 必须配对（交叉取值两组均回落 ``status=0``）。
    由于 ``fetch_kpl_bidding`` 只返回 DataFrame，会把这一位丢掉——权限问题
    与"当天没数据"因此无法区分。需要判定时走本函数。

    Args:
        date: 交易日 ``YYYY-MM-DD``；空 = 实时。
        user_id/token: 显式指定凭据（自检用）；留空则走 ``_bidding_auth()``。

    Returns:
        上游原始 dict（含 ``info`` / ``status`` / ``errcode`` / ``day``）。
    """
    auth = {"UserID": user_id, "Token": token} if (user_id and token) else _bidding_auth()
    day = _normalize_day(date)
    if day:
        return _kpl_get(
            KPL_HIS,
            _common_params("w41", "5.20.0.2", Order="1", st="60",
                           a="MorningBiddingList", c="HisHomeDingPan",
                           Index="0", PidType="0", Date=day, Type="4", **auth),
        )
    return _kpl_get(
        KPL_HWHQ,
        _common_params("w41", "5.20.0.2", Order="1", st="60",
                       a="MorningBiddingList", c="HomeDingPan",
                       Index="0", PidType="0", Type="4", **auth),
    )


def fetch_kpl_bidding(date: str = "", **kwargs) -> pd.DataFrame:
    """KPL 竞价涨停委买额榜（9:15-9:25 竞价口径）。

    ⚠️ 本接口**强制鉴权**：缺 KPL_TOKEN/KPL_USER_ID 时上游静默返回空列表
    （errcode=0，info=[]），看起来像"竞价期间没数据"。见 ``_auth_params``。
    历史保留期实测覆盖最近数个交易日，跨周/跨月查不到属正常。

    ⚠️ 即使凭据合法，**账号若无竞价榜权限位**同样恒返回空（``status=0``），
    与"当天无数据"同形；需要区分时用 ``fetch_kpl_bidding_payload`` 读 ``status``。

    Args:
        date: 交易日 ``YYYY-MM-DD``；空 = 实时。

    Returns:
        DataFrame：列见 KPL_BIDDING_FIELDS。
    """
    payload = fetch_kpl_bidding_payload(date)
    rows = payload.get("info") or []
    return _rows_to_df(rows, KPL_BIDDING_FIELDS)


def _normalize_day(date: str) -> str:
    """``YYYYMMDD``/``YYYY-MM-DD``/空 → ``YYYY-MM-DD``（空返回空=实时）。"""
    s = str(date or "").strip().replace("-", "")
    if not s:
        return ""
    if len(s) != 8 or not s.isdigit():
        raise ValueError(f"非法日期参数：{date!r}（期望 YYYYMMDD 或 YYYY-MM-DD）")
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


# ============================================================
# 市场情绪页（App「市场情绪」tab 三面板：市场量能 / 涨跌统计 / 涨停表现）
# ============================================================
# 2026-12-03 逐接口实测（Type 枚举自洽校验：上证+深证=沪深，+北证=沪深京）。
# 面板 ← 接口对应关系：
#   市场量能  ← MarketCapacity（实时 c=HomeDingPan）/ MarketSCLN（历史，等价同义）
#   涨跌统计  ← MarketZDTJ（实时 c=HomeDingPan）/ HisZhangFuDetail（历史 c=HisHomeDingPan）
#   涨停表现  ← MarketStockZDNum + ZhangTingPoBan（实时）
#              + HisZhangFuDetail + ZhangTingExpression + ZhangTingPoBan（历史）
#
# 两条硬事实（决定字段可用性，别当 bug 修）：
#   1. 历史域（apphis）对**当日**恒回 errcode=1020——当日数据要等收盘后才发布，
#      盘中查"今天的历史"必然 1020，属业务语义不是源故障（KplBusinessError）。
#   2. 盘中（today 域）打 ZhangTingExpression / DaBanHeadInfo 会回**反爬占位串**
#      （list 里全是 "longhuvip.com"）。App 这两个面板盘中走 socket 长连接，
#      HTTP 侧拿不到 → 天梯/连板率/昨日表现盘中为 None 并带 note，收盘后齐。

# 市场量能的交易所范围枚举（Type）。实测 2026-12-03 11:35 收盘前自洽：
# 上证 4586亿 + 深证 = 沪深 10349亿；沪深 + 北证 107亿 = 沪深京 10456亿。
KPL_MOOD_INDEX_TYPES: dict[int, str] = {
    0: "沪深",
    1: "上证",
    2: "创业板",
    3: "北证",
    4: "沪深京",
    5: "科创板",
}

# 涨跌统计 11 档（App 桶定义：key k 覆盖 (k-1, k]%，负值对称）
KPL_BREADTH_BUCKETS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("涨停", ()),        # 特殊桶，取 ZT
    (">10%", (11,)),
    ("10~7%", (10, 9, 8)),
    ("7~3%", (7, 6, 5, 4)),
    ("3~0%", (3, 2, 1)),
    ("平", (0,)),
    ("0~3%", (-1, -2, -3)),
    ("3~7%", (-4, -5, -6, -7)),
    ("7~10%", (-8, -9, -10)),
    ("10%<", (-11,)),
    ("跌停", ()),        # 特殊桶，取 DT
)

_PLACEHOLDER_HOST = "longhuvip.com"


def _is_anti_bot_placeholder(payload: dict[str, Any]) -> bool:
    """判定应答是否为反爬占位串（list 内元素全为 "longhuvip.com"）。"""
    rows = payload.get("list") or []
    if not isinstance(rows, list) or not rows:
        return False
    flat: list[Any] = []
    for it in rows:
        flat.extend(it if isinstance(it, list) else [it])
    return bool(flat) and all(str(x) == _PLACEHOLDER_HOST for x in flat)


def _to_int(v: Any, default: int = 0) -> int:
    """宽松取整（KPL 数字字段是字符串，缺失/畸形回退 default）。"""
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return default


def _to_float(v: Any, default: float | None = None) -> float | None:
    """宽松转 float（KPL 数字字段普遍是字符串；缺失/畸形回退 default）。"""
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return default


def wan_to_yi(wan: Any) -> float | None:
    """万元 → 亿元（保留 2 位）。KPL 成交额字段单位是**万元**。

    实测锚点：MarketCapacity.last=104557071（万）→ 10455.71 亿，
    与 App 面板「沪深京｜实际量能 10455.71亿」逐字一致。
    """
    try:
        return round(float(wan) / 1e4, 2)
    except (TypeError, ValueError):
        return None


def parse_yi_str(s: Any) -> float | None:
    """从 ``"16575亿(-9.67%,缩量1774亿)"`` 取 16575.0（取首个「N亿」）。"""
    import re

    m = re.match(r"\s*([\d.]+)\s*亿", str(s or ""))
    return float(m.group(1)) if m else None


def breadth_buckets(info: dict[str, Any]) -> dict[str, int]:
    """涨跌统计 11 档聚合（纯函数）。

    实测锚点（2026-12-03 盘中，与 App 面板逐格一致）：
    78 / 19 / 40 / 552 / 3435 / 158 / 1130 / 148 / 15 / 1 / 0。
    """
    out: dict[str, int] = {}
    for label, keys in KPL_BREADTH_BUCKETS:
        if label == "涨停":
            out[label] = _to_int(info.get("ZT"))
        elif label == "跌停":
            out[label] = _to_int(info.get("DT"))
        else:
            out[label] = sum(_to_int(info.get(str(k))) for k in keys)
    return out


def seal_rate(tzb: Any) -> float | None:
    """封板率(%) = 100 − 破板率(%)（纯函数，保留 2 位）。

    实测交叉校验：12-02 破板率 TZB=25.4386 → 74.56%，
    与 App 涨停表现面板「封板率 昨日 75%」及 HisDaBanHeadInfo.tFengBan=74.5614 同值。
    """
    try:
        return round(100.0 - float(tzb), 2)
    except (TypeError, ValueError):
        return None


def _norm_day_str(s: Any) -> str:
    """上游日期串归一：``20261202``/``2026-12-02`` → ``2026-12-02``（无法识别原样回）。"""
    t = str(s or "").strip().replace("-", "")
    if len(t) == 8 and t.isdigit():
        return f"{t[:4]}-{t[4:6]}-{t[6:]}"
    return str(s or "").strip()


def _prev_trading_day(before: str = "", depth: int = 12) -> str:
    """取 ``before`` 之前（严格小于）的最近交易日；``before`` 空则取最近已收盘日。

    用 KPL 自身历史序列定位，不依赖外部交易日历（避免新增跨源依赖）。
    """
    n = max(2, min(int(depth), 100))
    try:
        payload = _kpl_get(
            KPL_HIS,
            _common_params("w47", "6.2.20.2", a="ChangeStatistics",
                           c="HisHomeDingPan", st=str(n), Index="0", Red="0"),
        )
    except Exception as exc:  # noqa: BLE001 - 锚点失败不该拖垮主读数
        logger.debug("_prev_trading_day: ChangeStatistics 失败: %s", exc)
        return ""
    rows = payload.get("info") or []
    if not isinstance(rows, list):
        return ""
    days = [_norm_day_str(r.get("Day")) for r in rows if isinstance(r, dict)]
    days = [d for d in days if d]
    if not days:
        return ""
    if not before:
        return days[0]
    earlier = [d for d in days if d < before]
    return earlier[0] if earlier else ""


def _kpl_mood_get(
    *,
    action: str,
    params: dict[str, Any] | None = None,
    day: str = "",
    his_action: str = "",
    date_param: str = "Day",
) -> dict[str, Any]:
    """情绪页取数单点：按 day 自动切实时/历史域与 action 名。

    Args:
        date_param: 历史域的日期参数名——``Day``（``YYYY-MM-DD``，涨跌统计/涨停表现族）
            或 ``Date``（``YYYYMMDD``，量能族）。两族命名不统一是上游事实
            （2026-12-03 实测：量能族传 Day 报 1020，涨停表现族传 Date 亦报 1020）。

    Raises:
        KplBusinessError: 历史域查当日（1020，数据未发布）或盘中反爬占位。
        RuntimeError: 其余 errcode / 结构异常。
    """
    if day:
        act = his_action or action
        if date_param == "Date":
            date_kv: dict[str, Any] = {"Date": day.replace("-", "")}
        else:
            date_kv = {"Day": day}
        payload = _kpl_get(
            KPL_HIS,
            _common_params("w47", "6.2.20.2",
                           a=act, c="HisHomeDingPan", **date_kv, **(params or {})),
        )
    else:
        payload = _kpl_get(
            KPL_SHHQ,
            _common_params("w43", "5.22.0.2",
                           a=action, c="HomeDingPan", **(params or {})),
        )
    if _is_anti_bot_placeholder(payload):
        raise KplBusinessError(
            f"KPL {action} 盘中回反爬占位串（该面板盘中走 socket，HTTP 侧无数据）"
        )
    return payload


def fetch_kpl_market_capacity(
    date: str = "",
    index_type: int = 4,
    **kwargs,
) -> dict[str, Any]:
    """市场量能面板（实际量能 / 预测量能 / 分时预测曲线）。

    Args:
        date: 交易日 ``YYYY-MM-DD``/``YYYYMMDD``；空 = 实时。
        index_type: 交易所范围 0=沪深 1=上证 2=创业板 3=北证 4=沪深京 5=科创板。

    Returns:
        dict：``turnover_yi`` 今日累计成交额（亿）、``yest_total_yi`` 昨日全天、
        ``yest_same_yi`` 昨同刻、``prev_total_yi`` 前日全天、
        ``predict_yi`` 预测量能（亿）、``predict_change_pct`` 相对昨全天%、
        ``predict_text`` 上游原文、``trends`` 分时（每点含当刻预测）。

    Raises:
        KplBusinessError: 历史域查当日（数据未发布）；Type 非法。
    """
    if int(index_type) not in KPL_MOOD_INDEX_TYPES:
        raise ValueError(
            f"非法 index_type={index_type}（合法：0=沪深 1=上证 2=创业板 "
            "3=北证 4=沪深京 5=科创板）"
        )
    day = _normalize_day(date)
    # 历史侧 MarketSCLN 与 MarketCapacity 实测同义（2026-12-03 逐字段比对一致）
    payload = _kpl_mood_get(
        action="MarketCapacity",
        params={"Type": str(int(index_type))},
        day=day,
        his_action="MarketCapacity",
        date_param="Date",
    )
    info = payload.get("info") or {}
    if not isinstance(info, dict) or not info:
        raise RuntimeError(
            f"KPL MarketCapacity 应答结构异常（info 非 dict 或空）: date={date or 'realtime'}"
        )
    trends = []
    for row in info.get("trends") or []:
        if not isinstance(row, list) or len(row) < 6:
            continue
        trends.append({
            "time": str(row[0]),
            "today_yi": wan_to_yi(row[1]),
            "yest_same_yi": wan_to_yi(row[2]),
            "prev_same_yi": wan_to_yi(row[3]),
            "change_pct": row[4],
            "predict_text": row[5],
            "predict_yi": parse_yi_str(row[5]),
        })
    return {
        "day": _norm_day_str(info.get("date") or day),
        "index_type": int(index_type),
        "index_name": KPL_MOOD_INDEX_TYPES[int(index_type)],
        "turnover_yi": wan_to_yi(info.get("last")),
        "yest_same_yi": wan_to_yi(info.get("s_zrcs")),
        "yest_total_yi": wan_to_yi(info.get("s_zrtj")),
        "prev_total_yi": wan_to_yi(info.get("s3_zrtj")),
        "predict_yi": parse_yi_str(info.get("ycln")) or parse_yi_str(info.get("yclnstr")),
        "predict_text": info.get("yclnstr"),
        "predict_change_pct": _to_float(info.get("csbl")),
        "up_down_flag": info.get("color"),   # 1=红(增量) 2=绿(缩量)
        "trends": trends,
    }


def fetch_kpl_market_breadth(date: str = "", **kwargs) -> dict[str, Any]:
    """涨跌统计面板（11 档分布 + 实际涨跌停 + 涨跌家数）。

    Args:
        date: 交易日；空 = 实时。

    Returns:
        dict：``buckets`` 11 档、``limit_up``/``limit_down``（含ST 口径 ZT/DT）、
        ``actual_limit_up``/``actual_limit_down``（过滤ST，App 面板「实际涨跌停」）、
        ``up``/``down``/``flat`` 家数、``sign`` 上游人气短语。
    """
    day = _normalize_day(date)
    payload = _kpl_mood_get(
        action="MarketZDTJ",
        params={"FBJS": "1"},
        day=day,
        his_action="HisZhangFuDetail",
    )
    info = payload.get("info") or {}
    if not isinstance(info, dict) or not info:
        raise RuntimeError(
            f"KPL 涨跌统计应答结构异常（info 非 dict 或空）: date={date or 'realtime'}"
        )
    buckets = breadth_buckets(info)
    return {
        "day": _norm_day_str(payload.get("date") or day),
        "buckets": buckets,
        "limit_up": _to_int(info.get("ZT")),
        "limit_down": _to_int(info.get("DT")),
        "actual_limit_up": _to_int(info.get("SJZT")),
        "actual_limit_down": _to_int(info.get("SJDT")),
        "st_limit_up": _to_int(info.get("STZT")),
        "st_limit_down": _to_int(info.get("STDT")),
        "up": _to_int(info.get("SZJS")),
        "down": _to_int(info.get("XDJS")),
        "flat": buckets.get("平", 0),
        "sign": info.get("sign"),
    }


def fetch_kpl_limit_up_perf(date: str = "", **kwargs) -> dict[str, Any]:
    """涨停表现面板（涨停板/封板率/跌停板 今日·昨日 + 天梯 + 昨日表现）。

    盘中可用：涨停板数（MarketStockZDNum）、封板率（100−ZhangTingPoBan.TZB）、
    今日破板率；**天梯/连板率/昨日表现盘中为空**（App 走 socket，HTTP 无）。
    收盘后可查任意历史日，字段齐全。

    Args:
        date: 交易日；空 = 实时。

    Returns:
        dict：``limit_up_today/prev``、``seal_rate_today/prev``、``limit_down_today/prev``、
        ``break_rate_today``（%）、``broken_count_today``、
        ``ladder``（一板/二板/三板/四板/高度板数量，**盘中亦可得**，走 DailyLimitIndex）、
        ``ladder_rates``（连板晋级率%）、
        ``yest_limit_up_perf``/``yest_ladder_perf``/``yest_broken_perf``、
        ``text`` 上游点评、``intraday_missing`` 缺失字段说明。
    """
    day = _normalize_day(date)
    out: dict[str, Any] = {
        "day": day or "",
        "limit_up_today": None, "limit_up_prev": None,
        "seal_rate_today": None, "seal_rate_prev": None,
        "limit_down_today": None, "limit_down_prev": None,
        "break_rate_today": None, "broken_count_today": None,
        "ladder": None, "ladder_rates": None,
        "yest_limit_up_perf": None, "yest_ladder_perf": None, "yest_broken_perf": None,
        "text": None, "intraday_missing": None,
    }

    # ── 昨日 = 最近一个已收盘交易日（用 ChangeStatistics 历史首行自洽取，不依赖外部日历）
    prev_day = ""
    # 历史模式取「查询日之前」的交易日；实时模式取最近已收盘日
    prev_day = _prev_trading_day(before=day if day else "")

    # ── 天梯（一板~高度板）：独立接口 DailyLimitIndex，**实时与历史都可用** ──
    # 2026-12-03 实测：盘中实时返回 [62,10,1,0,2]，与 App 面板逐格一致；
    # 且与历史 ZhangTingExpression 前 5 位同源同值（12-02: [73,6,1,2,3] 两边一致）。
    # 这条推翻了早先「盘中天梯只能走 socket」的判断——那条只适用于连板率与昨日表现。
    try:
        if day:
            idx = _kpl_get(
                KPL_HIS,
                _common_params("w47", "6.2.20.2", a="DailyLimitIndex",
                               c="HisHomeDingPan", Day=day),
            ).get("info") or []
        else:
            idx = _kpl_get(
                KPL_SHHQ,
                _common_params("w43", "5.22.0.2", a="DailyLimitIndex", c="HomeDingPan"),
            ).get("info") or []
        if isinstance(idx, list) and len(idx) >= 5:
            out["ladder"] = {
                "first": _to_int(idx[0]), "second": _to_int(idx[1]),
                "third": _to_int(idx[2]), "fourth": _to_int(idx[3]),
                "high": _to_int(idx[4]),
            }
    except Exception as exc:  # noqa: BLE001 - 天梯失败不拖垮主读数
        logger.debug("DailyLimitIndex 失败: %s", exc)

    if day:
        # ── 历史模式：一次拿全 ──
        zf = _kpl_mood_get(action="MarketZDTJ",
                           params={"FBJS": "1"}, day=day, his_action="HisZhangFuDetail")
        zi = zf.get("info") or {}
        out["limit_up_today"] = _to_int(zi.get("SJZT"))
        out["limit_down_today"] = _to_int(zi.get("SJDT"))
        out["day"] = _norm_day_str(zf.get("date") or day)
        try:
            expr = _kpl_get(
                KPL_HIS,
                _common_params("w47", "6.2.20.2", a="ZhangTingExpression",
                               c="HisHomeDingPan", Day=day, Is_New="1"),
            ).get("info") or []
            _fill_expression(out, expr)
        except Exception as exc:  # noqa: BLE001
            out["intraday_missing"] = f"天梯接口失败：{exc}"
        try:
            pb = _kpl_get(
                KPL_HIS,
                _common_params("w47", "6.2.20.2", a="ZhangTingPoBan",
                               c="HisHomeDingPan", Day=day),
            ).get("info") or []
            _fill_break_rate(out, pb)
        except Exception as exc:  # noqa: BLE001
            logger.debug("break_rate 历史失败: %s", exc)
    else:
        # ── 实时模式 ──
        znum = _kpl_mood_get(action="MarketStockZDNum")
        zi = znum.get("info") or {}
        out["limit_up_today"] = _to_int(zi.get("SJZT"))
        out["limit_down_today"] = _to_int(zi.get("SJDT"))
        try:
            pb = _kpl_mood_get(action="ZhangTingPoBan")
            _fill_break_rate(out, [pb.get("info") or {}])
        except Exception as exc:  # noqa: BLE001
            logger.debug("break_rate 实时失败: %s", exc)
        out["intraday_missing"] = (
            "连板晋级率与昨日涨停/连板/破板今表现由 ZhangTingExpression 提供，"
            "盘中该接口回反爬占位串（App 走 socket）→ 收盘后可查；"
            "天梯已由 DailyLimitIndex 盘中给出，不受此限"
        )

    # ── 昨日对照（无论实时/历史都用已收盘日，稳定可得）
    if prev_day:
        try:
            zf_p = _kpl_get(
                KPL_HIS,
                _common_params("w47", "6.2.20.2", a="HisZhangFuDetail",
                               c="HisHomeDingPan", Day=prev_day, FBJS="1"),
            ).get("info") or {}
            out["limit_up_prev"] = _to_int(zf_p.get("SJZT"))
            out["limit_down_prev"] = _to_int(zf_p.get("SJDT"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("昨日涨跌统计失败: %s", exc)
        try:
            pb_p = _kpl_get(
                KPL_HIS,
                _common_params("w47", "6.2.20.2", a="ZhangTingPoBan",
                               c="HisHomeDingPan", Day=prev_day),
            ).get("info") or []
            # 该应答是多日倒序列表，必须按 Day 精确取 prev_day 那行，
            # 不能取 pb_p[0]（那是锚定日自己的破板率，会把今昨两值做成同数）
            tmp: dict[str, Any] = {"day": prev_day}
            _fill_break_rate(tmp, pb_p)
            out["seal_rate_prev"] = seal_rate(tmp.get("break_rate_today"))
            out["break_rate_prev"] = tmp.get("break_rate_today")
        except Exception as exc:  # noqa: BLE001
            logger.debug("昨日破板率失败: %s", exc)
        out["prev_day"] = prev_day

    if out["seal_rate_today"] is None and out["break_rate_today"] is not None:
        out["seal_rate_today"] = seal_rate(out["break_rate_today"])
    return out


def _fill_expression(out: dict[str, Any], expr: Any) -> None:
    """ZhangTingExpression 位置数组 → 天梯/连板率/破板率/昨日表现（14 位）。"""
    if not isinstance(expr, list) or len(expr) < 13:
        return
    def f(v: Any) -> float:
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0
    if not out.get("ladder"):
        # 兜底：DailyLimitIndex 未取到时用 Expressing 前 5 位（两源实测同值）
        out["ladder"] = {
            "first": _to_int(expr[0]),      # 一板
            "second": _to_int(expr[1]),     # 二板
            "third": _to_int(expr[2]),      # 三板
            "fourth": _to_int(expr[3]),     # 四板
            "high": _to_int(expr[4]),       # 高度板
        }
    out["ladder_rates"] = {
        "second": f(expr[5]),           # 二板晋级率%
        "third": f(expr[6]),
        "fourth": f(expr[7]),
        "high": f(expr[8]),
    }
    out["break_rate_expr"] = f(expr[9])
    out["yest_limit_up_perf"] = f(expr[10])
    out["yest_ladder_perf"] = f(expr[11])
    out["yest_broken_perf"] = f(expr[12])
    if len(expr) > 13:
        out["text"] = expr[13]


def _fill_break_rate(out: dict[str, Any], rows: Any) -> None:
    """ZhangTingPoBan 行（多日升序）→ 取与 out['day'] 同日或首行。"""
    if not isinstance(rows, list) or not rows:
        return
    row = rows[0]
    target = out.get("day") or ""
    for r in rows:
        if isinstance(r, dict) and str(r.get("Day") or "") == target:
            row = r
            break
    if isinstance(row, dict):
        try:
            out["break_rate_today"] = float(row.get("TZB"))
        except (TypeError, ValueError):
            out["break_rate_today"] = None
        out["broken_count_today"] = _to_int(row.get("PBS")) if row.get("PBS") is not None else None


def fetch_kpl_sentiment_history(days: int = 10, **kwargs) -> pd.DataFrame:
    """市场情绪指标历史序列（综合强度/涨停家数/连板高度/跌停家数）。

    对应 App「市场情绪」页顶部综合强度条的历史展开（KPL-post #11 市场情绪更多）。

    Args:
        days: 取最近 N 个交易日（1~100）。

    Returns:
        DataFrame：day / strength（0-100 综合强度）/ limit_up_cnt（涨停家数）/
        ladder_height（连板高度）/ limit_down_cnt（跌停家数）。
    """
    n = max(1, min(int(days), 100))
    payload = _kpl_get(
        KPL_HIS,
        _common_params("w47", "6.2.20.2", a="ChangeStatistics",
                       c="HisHomeDingPan", st=str(n), Index="0", Red="0"),
    )
    rows = payload.get("info") or []
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"KPL 情绪指标历史空应答（st={n}）")
    recs = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        recs.append({
            "day": _norm_day_str(it.get("Day")),
            "strength": _to_int(it.get("strong")),
            "limit_up_cnt": _to_int(it.get("ztjs")),
            "ladder_height": _to_int(it.get("lbgd")),
            "limit_down_cnt": _to_int(it.get("df_num")),
        })
    return pd.DataFrame(recs)


def fetch_kpl_break_rate_history(days: int = 10, date: str = "", **kwargs) -> pd.DataFrame:
    """涨停破板率历史序列（破板率% + 破板家数）。

    Args:
        days: 截取最近 N 行（上游一次给多日，按倒序）。
        date: 锚定交易日（该日及更早）；空 = 自动取最近已收盘交易日。

    Returns:
        DataFrame：day / break_rate（破板率%）/ broken_cnt（破板家数）。
    """
    anchor = _normalize_day(date)
    if not anchor:
        stat = _kpl_get(
            KPL_HIS,
            _common_params("w47", "6.2.20.2", a="ChangeStatistics",
                           c="HisHomeDingPan", st="1", Index="0", Red="0"),
        ).get("info") or []
        anchor = str((stat[0] if stat else {}).get("Day") or "")
    if not anchor:
        raise RuntimeError("KPL 破板率历史：无法确定锚定交易日")
    payload = _kpl_get(
        KPL_HIS,
        _common_params("w47", "6.2.20.2", a="ZhangTingPoBan",
                       c="HisHomeDingPan", Day=anchor),
    )
    rows = payload.get("info") or []
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"KPL 破板率历史空应答（anchor={anchor}）")
    recs = []
    for it in rows[: max(1, int(days))]:
        if not isinstance(it, dict):
            continue
        recs.append({
            "day": _norm_day_str(it.get("Day")),
            "break_rate": _to_float(it.get("TZB")),
            "broken_cnt": _to_int(it.get("PBS")),
        })
    return pd.DataFrame(recs)


def fetch_kpl_money_effect(days: int = 20, **kwargs) -> pd.DataFrame:
    """赚钱效应序列（打板成功率% + 平均盈利率%）。

    对应 App「市场情绪」页右上角「赚钱效应」入口（KPL-post #28 GetMoneyDate）。

    Args:
        days: 截取最近 N 行。

    Returns:
        DataFrame：day / success_rate（成功率%）/ profit_rate（盈利率%）。
    """
    payload = _kpl_get(
        KPL_HIS,
        _common_params("w47", "6.2.20.2", a="GetMoneyDate", c="Emotion"),
    )
    rows = (payload.get("ZY") or payload.get("info") or [])
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("KPL 赚钱效应空应答")
    recs = []
    for it in rows[: max(1, int(days))]:
        if not isinstance(it, dict):
            continue
        recs.append({
            "day": _norm_day_str(it.get("Day")),
            "success_rate": _to_float(it.get("CGL")),
            "profit_rate": _to_float(it.get("YLL")),
        })
    return pd.DataFrame(recs)


def fetch_kpl_broken_board(date: str = "", **kwargs) -> pd.DataFrame:
    """破板（炸板）个股明细 —— 「涨停表现」面板破板率的逐票下钻。

    对应 App 点「今日涨停破板率 14.77%」进的那张表。实时与历史都可用
    （2026-12-03 实测：盘中即返 13 行，与 ZhangTingPoBan.PBS=13 一致）。

    Args:
        date: 交易日 ``YYYY-MM-DD``/``YYYYMMDD``；空 = 实时。

    Returns:
        DataFrame：列见 ``KPL_BROKEN_FIELDS``（code/name/price/pct_change/
        board_tags/main_net_inflow/turnover/actual_circulation/
        actual_turnover_rate/amplitude/seal_before_break）。

    Raises:
        RuntimeError: 应答结构异常；当日无破板时返回空 DataFrame（不是错误）。
    """
    day = _normalize_day(date)
    params = {
        "Index": "0", "Order": "1", "PidType": "1", "Type": "5", "st": "1000",
    }
    if day:
        payload = _kpl_get(
            KPL_HIS,
            _common_params("w47", "6.2.20.2", a="DailyLimitPerformance2",
                           c="HisHomeDingPan", Day=day, **params),
        )
    else:
        payload = _kpl_get(
            KPL_SHHQ,
            _common_params("w43", "5.22.0.2", a="DailyLimitPerformance2",
                           c="HomeDingPan", **params),
        )
    info = payload.get("info") or []
    # 结构：[ [行, 行, ...] ]（单元素包裹），与涨停池同款
    rows = info[0] if info and isinstance(info[0], list) and info[0] and isinstance(info[0][0], list) else info
    if not rows:
        return pd.DataFrame(columns=list(KPL_BROKEN_FIELDS.values()))
    return _rows_to_df(rows, KPL_BROKEN_FIELDS)
