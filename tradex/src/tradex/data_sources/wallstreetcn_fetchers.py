"""
华尔街见闻数据源 fetch_fn 包装器。

提供以下 fetcher：
  - fetch_wallstreetcn_lives:    7×24 全球财经快讯（按频道 + 翻页游标）
  - fetch_macro_calendar:        全球宏观日历（公布值/预期/前值）

设计原则：
  - 华尔街见闻接口零鉴权、低风险
  - 失败时返回空 DataFrame，不抛异常
  - 与已有 tradex-hub 财经新闻源（财联社/新浪）上游完全独立

借鉴：simonlin1212/a-stock-data 的 §5.4 / §11.6 端点实现思路。
"""

from __future__ import annotations

import logging
import re

import pandas as pd
from curl_cffi import requests as curl_requests

logger = logging.getLogger("tradex.wallstreetcn")

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
_TIMEOUT = 15


# ============================================================
# 华尔街见闻 7×24 快讯 — wallstreetcn_lives
# ============================================================

# 2026-11-30 域名迁移（任务池 #58 遗留工单）：7×24 快讯与宏观日历同批迁移。
# 旧端点 api-ddc-wallstreetcn.com/mapi/wapi/v2/live/list 已 NXDOMAIN（实测 DNSError），
# 现役端点 = api-one-wscn.awtmt.com/apiv1/content/lives（同一 API 网关，与日历
# macrodatas 同主机）。差异三处：①频道用字符串名（global-channel 等）而非数字
# channel_id；②翻页游标来自响应 data.next_cursor（旧 last_time 已失效，服务端忽略）；
# ③正文在 content_text（纯文本），content 为 HTML 版本，title 多为空串。
_WSC_LIVES_URL = "https://api-one-wscn.awtmt.com/apiv1/content/lives"

# 旧接口 channel_id → 新接口 channel 名。important 沿用旧语义（旧接口与 global 同
# channel_id -820，本轮不擅自改过滤口径；若要「只看重要」，需另行按 score 阈值过滤）。
_WSC_LIVE_CHANNELS = {
    "global": "global-channel",
    "important": "global-channel",
    "a-stock": "a-stock-channel",
    "us-stock": "us-stock-channel",
    "forex": "forex-channel",
    "commodity": "commodity-channel",
}

_TAG_RE = re.compile(r"<[^>]+>")


def _parse_wsc_lives(items: list[dict], channel: str) -> list[dict]:
    """lives 原始 items → 输出行（纯函数，不触网，供单测覆盖字段映射）。"""
    from datetime import datetime, timezone

    rows: list[dict] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        content_text = str(it.get("content_text") or "").strip()
        if not content_text:
            content_text = _TAG_RE.sub("", str(it.get("content") or "")).strip()
        title = str(it.get("title") or "").strip()
        if not title:
            # 7×24 快讯多数无标题，用正文首句兜底（旧实现留空，下游展示列全空）
            title = content_text[:60]

        ctime = it.get("display_time") or it.get("created_at") or 0
        try:
            if int(ctime) <= 0:  # 缺字段不能落成 1970-01-01（卡上比空值更误导）
                raise ValueError("no timestamp")
            dt = datetime.fromtimestamp(int(ctime), tz=timezone.utc).astimezone()
            pub_time = dt.strftime("%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError, OSError, OverflowError):
            pub_time = ""

        rows.append({
            "标题": title,
            "内容": content_text[:500],  # 截断长内容
            "发布时间": pub_time,
            "频道": channel,
            "原文链接": it.get("uri", ""),
        })
    return rows


def fetch_wallstreetcn_lives(
    channel: str = "global",  # global / important / a-stock / us-stock / forex / commodity
    limit: int = 30,
    cursor: str = "",
    **kwargs,
) -> pd.DataFrame:
    """华尔街见闻 7×24 全球财经快讯（按频道 + 翻页游标）。

    Args:
        channel: 频道过滤（默认全部）
        limit: 返回条数（最大 100）
        cursor: 翻页游标（首页留空；下一页传上游 data.next_cursor，见 _WSC_LIVES_URL 注）

    Returns:
        DataFrame with columns: 标题, 内容, 发布时间, 频道, 原文链接
    """
    try:
        params: dict[str, str] = {
            "channel": _WSC_LIVE_CHANNELS.get(channel, "global-channel"),
            "limit": str(min(max(limit, 1), 100)),
        }
        if cursor:
            params["cursor"] = str(cursor)

        headers = {
            "User-Agent": _UA,
            "Referer": "https://wallstreetcn.com/live/global",
            "Accept": "application/json",
        }
        resp = curl_requests.get(
            _WSC_LIVES_URL, params=params, headers=headers, timeout=_TIMEOUT,
            impersonate="chrome120",
        )
        resp.raise_for_status()
        data = resp.json()
        data_block = data.get("data") or {}
        items = data_block.get("items") or []
        # 翻页游标随响应回传（末页/缺字段为空串），由 DataFrame attrs 带到 service 层。
        next_cursor = str(data_block.get("next_cursor") or "")
        # QI-STD-26（工单 17）：7×24 快讯流正常永不为空，空载荷 = 断源/结构变化。
        if not items:
            raise RuntimeError(f"华尔街见闻快讯返回空载荷（断源或结构变化）: {channel}")

        rows = _parse_wsc_lives(items, channel)
        if not rows:
            empty = pd.DataFrame()
            empty.attrs["next_cursor"] = next_cursor
            return empty
        df = pd.DataFrame(rows)
        df.attrs["next_cursor"] = next_cursor
        return df

    except Exception as e:
        logger.warning("fetch_wallstreetcn_lives(%s) failed: %s", channel, e)
        raise  # 2026-09-28 审计修复：失败必须抛出，由 SmartRouter 记账降级（吞成空表会让降级链与健康分全部失效）


# ============================================================
# 全球宏观日历 — macro_calendar
# ============================================================

# 2026-11-30 域名迁移（任务池 #58 M1）：旧 api-ddc-wallstreetcn.com 已 NXDOMAIN
# （阿里/腾讯公共 DNS 双确认），现役端点 = 华尔街见闻日历页实际调用的
# api-one-wscn.awtmt.com/apiv1/finance/macrodatas（start/end 为 Unix 秒时间戳，
# 实测 2026-12 全月 544 条、importance 四级 1-4）。字段映射对齐 akshare
# macro_info_ws（同端点）：public_date/country/title/importance/actual/forecast/previous。
_WSC_CALENDAR_URL = "https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas"


def fetch_macro_calendar(
    start_date: str = "",
    end_date: str = "",
    country: str = "",  # "" 全部 / "中国" / "美国" / "欧元区" / "日本"（本地过滤，新接口无 country 参数）
    min_importance: str = "",  # "" 全部 / "高" / "中" / "低"
    **kwargs,
) -> pd.DataFrame:
    """华尔街见闻全球宏观日历（公布值/预期/前值）。

    Args:
        start_date: YYYY-MM-DD
        end_date: YYYY-MM-DD
        country: 国家/地区过滤（本地过滤；新接口无服务端 country 参数）
        min_importance: 重要性过滤（本地过滤）

    Returns:
        DataFrame with columns: 时间, 国家/地区, 指标, 重要性, 公布值, 预期值, 前值
    """
    try:
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        if not end_date:
            end_date = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
        if not start_date:
            start_date = datetime.now().strftime("%Y-%m-%d")

        sh = ZoneInfo("Asia/Shanghai")
        start_ts = int(
            datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=sh).timestamp()
        )
        end_ts = int(
            (
                datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=sh)
                + timedelta(days=1)
                - timedelta(seconds=1)
            ).timestamp()
        )
        params = {"start": str(start_ts), "end": str(end_ts)}
        headers = {
            "User-Agent": _UA,
            "Referer": "https://wallstreetcn.com/calendar",
            "Accept": "application/json",
        }
        resp = curl_requests.get(
            _WSC_CALENDAR_URL, params=params, headers=headers,
            timeout=_TIMEOUT, impersonate="chrome120",
        )
        resp.raise_for_status()
        data = resp.json()
        items = (data.get("data") or {}).get("items") or []
        # QI-STD-26（工单 17）：全球宏观日历正常每天均有事件，空载荷 = 断源/结构变化；
        # （min_importance 过滤后为空 = 合法查询答案「该时段无该级别事件」，保留原样）
        if not items:
            raise RuntimeError("华尔街见闻宏观日历返回空载荷（断源或结构变化）")

        # 新接口 importance 四级：4=头条级事件 / 3=核心数据 → 「高」；2=中；1=低
        importance_map = {1: "低", 2: "中", 3: "高", 4: "高"}
        rows = []
        for it in items:
            importance = importance_map.get(it.get("importance") or 0, "中")
            if min_importance and importance != min_importance:
                continue
            country_val = str(it.get("country") or "").strip()
            if country and country_val != country:
                continue
            pub_ts = it.get("public_date") or 0
            try:
                pub_time = (
                    datetime.fromtimestamp(int(pub_ts), tz=sh).strftime("%Y-%m-%d %H:%M")
                )
            except (ValueError, TypeError, OSError):
                pub_time = ""
            rows.append({
                "时间": pub_time,
                "国家/地区": country_val,
                "指标": str(it.get("title") or "").strip(),
                "重要性": importance,
                "公布值": str(it.get("actual") or "").strip(),
                "预期值": str(it.get("forecast") or "").strip(),
                "前值": str(it.get("previous") or "").strip(),
            })
        if not rows:
            return pd.DataFrame()
        return pd.DataFrame(rows)

    except Exception as e:
        logger.warning("fetch_macro_calendar failed: %s", e)
        raise  # 2026-09-28 审计修复：失败必须抛出，由 SmartRouter 记账降级（吞成空表会让降级链与健康分全部失效）
