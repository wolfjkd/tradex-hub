"""用自有账号登录开盘啦，换取 UserID/Token 并写入 .env（2026-12-03）。

背景：竞价榜强制鉴权且上游对错误凭据零区分（``errcode=0`` + 空列表），靠社区文档
里的他人 Token 不可持续。本脚本用 ``KPL_PHONE`` / ``KPL_PASSWORD`` 登录自有账号，
把 ``KPL_USER_ID`` / ``KPL_TOKEN`` 刷新到 ``tradex-hub/.env``，之后跑
``scripts/check_kpl_credential.py`` 即可确认可用。

用法::

    python scripts/kpl_login.py              # 登录并打印结果，不改文件
    python scripts/kpl_login.py --write-env  # 登录成功后写回 .env
    python scripts/kpl_login.py --show-token # 连 Token 一起打印（默认掩码）

退出码：0 = 登录成功；1 = 失败（账号密码错 / 网络 / 上游拒绝）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

_HUB_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HUB_ROOT / "tradex" / "src"))

_ENV_PATH = _HUB_ROOT / ".env"


def _mask(token: str) -> str:
    if len(token) <= 10:
        return "*" * len(token)
    return f"{token[:6]}…{token[-4:]}（{len(token)} 位）"


def _write_env(user_id: str, token: str) -> str:
    """把 UserID/Token 写进 .env：有则替换、无则追加，不动其它行。"""
    text = _ENV_PATH.read_text(encoding="utf-8") if _ENV_PATH.is_file() else ""
    for key, value in (("KPL_USER_ID", user_id), ("KPL_TOKEN", token)):
        line = f"{key}={value}"
        if re.search(rf"^{key}=.*$", text, flags=re.MULTILINE):
            text = re.sub(rf"^{key}=.*$", line, text, flags=re.MULTILINE)
        else:
            if text and not text.endswith("\n"):
                text += "\n"
            text += line + "\n"
    _ENV_PATH.write_text(text, encoding="utf-8")
    return str(_ENV_PATH)


def main() -> int:
    ap = argparse.ArgumentParser(description="开盘啦账号登录，换取 UserID/Token")
    ap.add_argument("--write-env", action="store_true", help="登录成功后写回 tradex-hub/.env")
    ap.add_argument("--show-token", action="store_true", help="打印完整 Token（默认掩码）")
    args = ap.parse_args()

    from tradex.config import config
    from tradex.data_sources.kpl_auth import login_by_password

    phone = (getattr(config, "KPL_PHONE", "") or "").strip()
    password = (getattr(config, "KPL_PASSWORD", "") or "").strip()
    if not phone or not password:
        print("[未配置] .env 缺少 KPL_PHONE / KPL_PASSWORD")
        return 1

    print(f"登录账号：{phone[:3]}****{phone[-4:]}（密码 {len(password)} 位）")
    result = login_by_password(phone, password)
    if not result.get("ok"):
        print(f"[失败] {result.get('error')}")
        return 1

    token = str(result["token"])
    endtime = str(result.get("endtime") or "")
    end_desc = ""
    if endtime.isdigit():
        end_desc = dt.datetime.fromtimestamp(int(endtime)).strftime("（有效期至 %Y-%m-%d %H:%M）")

    print(f"[成功] UserID={result['user_id']}  昵称={result.get('username') or '—'}")
    print(f"       Token={'%s' % token if args.show_token else _mask(token)}{end_desc}")

    if args.write_env:
        path = _write_env(str(result["user_id"]), token)
        print(f"[已写入] {path} 的 KPL_USER_ID / KPL_TOKEN")
        print("         建议接着跑：python scripts/check_kpl_credential.py")
    else:
        print("[未写文件] 加 --write-env 可直接写回 .env")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
