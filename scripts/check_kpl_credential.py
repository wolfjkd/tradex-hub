"""KPL 竞价榜凭据自检（2026-12-03）。

为什么需要这个脚本
------------------
竞价榜（``MorningBiddingList``）是 KPL 里唯一强制鉴权的接口，而它**凭据错误时的
响应与「当天没有数据」完全同形**：``errcode=0``、``info=[]``。2026-12-03 实测五种
错误形态（伪造 Token / 错 UserID / 只给一半 / 全缺）全部返回 200 + 空列表。

后果是凭据失效时前端只是"一张一直空着的卡"，跟休市、非交易日、竞价未开始长得
一模一样，无法从运行日志或接口响应区分。所以把判定收敛到本脚本：**看最近几个
交易日里有没有任何一天能取到数据**。有 → 凭据有效；全无 → 凭据失效或未配置。

用法::

    python scripts/check_kpl_credential.py          # 查最近 8 个自然日
    python scripts/check_kpl_credential.py --days 5 # 自定义回溯窗口

退出码：0 = 凭据有效；1 = 未配置 / 已失效 / 窗口内无交易日可判。
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tradex" / "src"))


def _candidate_days(days: int) -> list[str]:
    """最近 N 个自然日里的工作日（YYYYMMDD，由近及远；不含今天与周末）。

    不含今天：历史接口（HisHomeDingPan）不接受当日日期，传今天会回 errcode=1020。
    """
    today = dt.date.today()
    out: list[str] = []
    for offset in range(1, days + 1):
        d = today - dt.timedelta(days=offset)
        if d.weekday() < 5:  # 0=周一 … 4=周五
            out.append(d.strftime("%Y%m%d"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="KPL 竞价榜凭据自检")
    ap.add_argument("--days", type=int, default=8, help="回溯自然日数（默认 8，覆盖一个完整交易周）")
    args = ap.parse_args()

    from tradex.config import config
    from tradex.data_sources.kpl_fetchers import fetch_kpl_bidding

    main_uid = (getattr(config, "KPL_USER_ID", "") or "").strip()
    bid_tok = (getattr(config, "KPL_BIDDING_TOKEN", "") or "").strip()
    bid_uid = (getattr(config, "KPL_BIDDING_USER_ID", "") or "").strip()
    if not main_uid:
        print("[未配置] 缺少 KPL_USER_ID / KPL_TOKEN（写进 tradex-hub/.env）")
        return 1
    if bid_tok and bid_uid:
        print(f"竞价榜凭据: UserID={bid_uid} Token={bid_tok[:6]}…{bid_tok[-4:]}（覆盖项）")
        if bid_uid != main_uid:
            print(f"            ⚠️ 与主账号 {main_uid} 不同：仅竞价榜走这对，其余接口用主账号")
    else:
        tok = (getattr(config, "KPL_TOKEN", "") or "").strip()
        print(f"竞价榜凭据: UserID={main_uid} Token={tok[:6]}…{tok[-4:]}（主账号）")

    tried = 0
    for day in _candidate_days(args.days):
        try:
            df = fetch_kpl_bidding(date=day)
        except Exception as e:  # 含 1020（该日无历史档期）与网络故障，都不判定凭据
            print(f"  {day}  请求失败（不计入判定）: {type(e).__name__}: {e}")
            continue
        tried += 1
        if not df.empty:
            print(f"  {day}  ✓ {len(df)} 行  首行 {df.iloc[0]['code']} {df.iloc[0]['name']}")
            print("[有效] 凭据可用（窗口内至少一个交易日取到数据）")
            return 0
        print(f"  {day}  空")

    if tried == 0:
        print("[无法判定] 窗口内没有成功的请求（检查网络）")
        return 1
    print(
        "[失效] 窗口内全部交易日均为空 —— 凭据极可能已过期。\n"
        "        处理：在开盘啦 App 重新登录后取新的 Token/UserID，更新 tradex-hub/.env 再跑本脚本确认。"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
