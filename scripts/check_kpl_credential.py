"""KPL 竞价榜凭据 + 权限位自检（2026-12-03，含 status 判定）

为什么需要这个脚本
------------------
竞价榜（``MorningBiddingList``）是 KPL 里唯一强制鉴权的接口，而它的失败形态
**全部同形**：``errcode=0``、``info=[]``。已实测的四种成因：

  1. 缺鉴权参数          → 200 + 空列表
  2. Token/UserID 不配对 → 200 + 空列表（``status=0``）
  3. 凭据合法但**账号无竞价榜权限位** → 200 + 空列表（``status=0``）
  4. 该交易日确实无数据  → 200 + 空列表（``status=1``）

前三种是"卡坏了"，第四种是"正常空"。区分钥匙是应答里的 ``status``：
``status=1`` 表示服务端认可该账号对本接口的权限，此时空表才是真的没数据。

本脚本对**每一对已配置凭据**逐日探测，同时打印 ``status`` 与行数，据此给出
三种判定：有权限且有数据 / 有权限但窗口内无数据 / 无权限位。

用法::

    python scripts/check_kpl_credential.py            # 查最近 8 个自然日
    python scripts/check_kpl_credential.py --days 5   # 自定义回溯窗口

退出码：0 = 实际生效的竞价榜凭据有权限位；1 = 无权限位 / 未配置 / 无法判定。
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


def _probe(label: str, user_id: str, token: str, days: list[str], fetch_payload) -> str:
    """逐日探测一对凭据，返回判定结果：``ok`` / ``no_data`` / ``no_perm`` / ``unknown``。"""
    print(f"\n[{label}] UserID={user_id} Token={token[:6]}…{token[-4:]}")
    saw_perm = False
    tried = 0
    for day in days:
        try:
            payload = fetch_payload(date=day, user_id=user_id, token=token)
        except Exception as e:  # 含 1020（该日无历史档期）与网络故障，都不判定
            print(f"  {day}  请求失败（不计入判定）: {type(e).__name__}: {e}")
            continue
        tried += 1
        status = str(payload.get("status", ""))
        rows = payload.get("info") or []
        n = len(rows) if isinstance(rows, list) else -1
        mark = "✓" if n > 0 else " "
        print(f"  {day}  {mark} status={status:3s} rows={n}")
        if status == "1":
            saw_perm = True
        if n > 0:
            print(f"  → [有权限且有数据] {day} 取到 {n} 行")
            return "ok"

    if tried == 0:
        print("  → [无法判定] 窗口内没有成功的请求（检查网络）")
        return "unknown"
    if saw_perm:
        print("  → [有权限位但无数据] status 出现过 1，窗口内每日均为空")
        return "no_data"
    print("  → [无权限位] status 恒为 0 —— 该账号对本接口无权限")
    return "no_perm"


def main() -> int:
    ap = argparse.ArgumentParser(description="KPL 竞价榜凭据 / 权限位自检")
    ap.add_argument("--days", type=int, default=8, help="回溯自然日数（默认 8，覆盖一个完整交易周）")
    args = ap.parse_args()

    from tradex.config import config
    from tradex.data_sources.kpl_fetchers import fetch_kpl_bidding_payload

    main_uid = (getattr(config, "KPL_USER_ID", "") or "").strip()
    main_tok = (getattr(config, "KPL_TOKEN", "") or "").strip()
    bid_uid = (getattr(config, "KPL_BIDDING_USER_ID", "") or "").strip()
    bid_tok = (getattr(config, "KPL_BIDDING_TOKEN", "") or "").strip()

    if not main_uid or not main_tok:
        print("[未配置] 缺少 KPL_USER_ID / KPL_TOKEN（写进 tradex-hub/.env）")
        return 1

    accounts: list[tuple[str, str, str, bool]] = [
        ("主账号", main_uid, main_tok, not (bid_uid and bid_tok)),
    ]
    if bid_uid and bid_tok:
        accounts.append(("竞价榜覆盖项", bid_uid, bid_tok, True))

    days = _candidate_days(args.days)
    print(f"探测窗口：{days[0]} … {days[-1]}（{len(days)} 个工作日）")

    verdicts: dict[str, str] = {}
    for label, uid, tok, _ in accounts:
        verdicts[label] = _probe(label, uid, tok, days, fetch_kpl_bidding_payload)

    # 判定标准：实际会被竞价榜使用的那一对（覆盖项优先）必须有权限位
    effective = "竞价榜覆盖项" if (bid_uid and bid_tok) else "主账号"
    v = verdicts.get(effective, "unknown")

    print("\n=== 汇总 ===")
    for label, _, _, _ in accounts:
        print(f"  {label}: {verdicts[label]}")
    print(f"  实际生效：{effective} → {v}")
    if (bid_uid and bid_tok) and verdicts.get("主账号") == "no_perm":
        print("  注：主账号无权限位，竞价榜当前靠覆盖项兜底；覆盖项失效即整卡归零。")
    return 0 if v in {"ok", "no_data"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
