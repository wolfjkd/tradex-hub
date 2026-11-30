#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tradex MCP WorkBuddy 托管 venv 依赖同步自检（#65，2026-11-30，只读）。

背景（2026-11-28 实测）：WorkBuddy 升级会移动 vendor python 目录，而 tradex MCP
跑在 `~/.workbuddy/binaries/python/envs/default` 托管 venv 上——当时 venv 失效
（pyvenv.cfg 的 home 悬空）且缺 pypdf，MCP 起不来/工具报缺包。本脚本把「升级后
自检」固化成一条命令，避免下次靠人肉发现。

升级后四步流程：
  1. 自检（本脚本，只读）：
       python scripts/check_mcp_venv.py
  2. 缺包补装（按脚本给出的命令）：
       <venv>/Scripts/python.exe -m pip install -r tradex/requirements.txt
  3. 重启 tradex MCP：杀 8000 网关进程，WorkBuddy supervisor 约 5 秒自动拉起
     （或手动：<venv>/Scripts/pythonw.exe -m tradex --http --host 127.0.0.1 --port 8000）
  4. 回归探针：
       python scripts/check_mcp_venv.py --probe-http
     （/health 版本与工具数 + get_official_sources 对应 REST 行为探针）

检查项（静态）：
  - venv python.exe 存在；
  - pyvenv.cfg 的 home / executable 指向存在的解释器（WorkBuddy 挪位即在此拦下）；
  - 关键依赖可 import：pypdf / akshare / eltdx / fastapi / mcp / pandas / curl_cffi；
  - tradex.__version__ == 仓库 VERSION，且 editable 指向本仓库 src（装错仓/装成旧副本即红）。

只读纪律：不修改 venv、pyvenv.cfg、WorkBuddy 安装目录——只检查并打印人话修复建议。
国内回环直连（--probe-http 走 127.0.0.1，显式绕代理）。

退出码：0 全绿 / 1 有 FAIL。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "VERSION"
REPO_SRC = ROOT / "tradex" / "src"
DEFAULT_VENV = Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "default"
REQUIREMENTS = ROOT / "tradex" / "requirements.txt"

KEY_MODULES = ["pypdf", "akshare", "eltdx", "fastapi", "mcp", "pandas", "curl_cffi"]

_failures = 0


def report(ok: bool, title: str, detail: str = "", hint: str = "") -> None:
    global _failures
    if not ok:
        _failures += 1
    print(f"[{'PASS' if ok else 'FAIL'}] {title}" + (f"：{detail}" if detail else ""))
    if not ok and hint:
        print(f"       处置：{hint}")


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run_py(py: Path, code: str, timeout: int = 120) -> tuple[int, str]:
    """在目标 venv 解释器里跑一段代码，返回 (退出码, 合并输出)。"""
    try:
        p = subprocess.run(
            [str(py), "-c", code],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"timeout {timeout}s"
    except OSError as exc:
        return 125, str(exc)


def check_static(venv: Path) -> Path | None:
    py = venv_python(venv)
    print(f"== tradex MCP venv 自检（只读）==\nvenv: {venv}\n")

    # 1) venv python
    if not venv.is_dir():
        report(False, "venv 目录", f"不存在 {venv}",
               "WorkBuddy 侧重建默认 venv，或用 --venv 指向新路径")
        return None
    report(py.exists(), "venv python.exe", str(py),
           "venv 已损坏：重建 venv，或按 pyvenv.cfg 的 home 修正解释器")
    if not py.exists():
        return None

    # 2) pyvenv.cfg（WorkBuddy 升级挪 vendor python 的首个受害者）
    cfg = venv / "pyvenv.cfg"
    if not cfg.exists():
        report(False, "pyvenv.cfg", f"缺失 {cfg}", "venv 不完整：重建 venv")
    else:
        text = cfg.read_text(encoding="utf-8", errors="replace")
        kv = dict(
            (m.group(1).strip(), m.group(2).strip())
            for m in re.finditer(r"(?m)^\s*([A-Za-z_]+)\s*=\s*(.+)$", text)
        )
        home = kv.get("home", "")
        exe = kv.get("executable", "")
        home_ok = bool(home) and Path(home).is_dir()
        report(home_ok, "pyvenv.cfg home", home or "（缺 home 字段）",
               "WorkBuddy 升级挪了 vendor python：把 home/executable 改到存在的版本目录"
               "（先备份 pyvenv.cfg.bak-日期），或重建 venv")
        exe_ok = (not exe) or Path(exe).exists()
        report(exe_ok, "pyvenv.cfg executable", exe or "（未声明，按 home 推导）",
               "同上：executable 指向的解释器已不存在，改到新 vendor 路径或重建 venv")

    # 3) 关键依赖
    missing = []
    for name in KEY_MODULES:
        rc, out = run_py(py, f"import {name}")
        if rc != 0:
            missing.append(name)
            print(f"  [FAIL] import {name}：{out.strip().splitlines()[-1] if out.strip() else '失败'}")
    if missing:
        report(False, "关键依赖", f"缺 {len(missing)} 个：{', '.join(missing)}",
               f"{py} -m pip install -r {REQUIREMENTS}")
    else:
        report(True, "关键依赖", f"{len(KEY_MODULES)} 个全部可导入（{', '.join(KEY_MODULES)}）")

    # 4) 版本与 editable 指向
    rc, out = run_py(py, "import tradex; print(tradex.__version__); print(tradex.__file__)")
    lines = [ln.strip() for ln in out.strip().splitlines() if ln.strip()]
    repo_ver = VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.exists() else ""
    if rc != 0 or len(lines) < 2:
        report(False, "tradex 可导入", f"失败：{out.strip()[:200]}",
               f"{py} -m pip install -e {ROOT / 'tradex'}")
        return py
    inst_ver, inst_file = lines[0], lines[1]
    report(inst_ver == repo_ver, "tradex 版本", f"venv={inst_ver} / 仓库 VERSION={repo_ver}",
           f"重装 editable 对齐：{py} -m pip install -e {ROOT / 'tradex'}")
    inst_path = Path(inst_file).resolve()
    report(inst_path.is_relative_to(REPO_SRC.resolve()), "editable 指向本仓库",
           str(inst_path),
           f"装到了别处/旧副本：{py} -m pip install -e {ROOT / 'tradex'}")

    print()
    return py


def _get_json(url: str, timeout: int = 10) -> tuple[int, dict | None]:
    """回环直连 GET（显式绕系统代理——国内接口直连铁律）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 — 探针只报状态，不抛
        return 0, None


def check_probe(base: str, expect_tools: int | None) -> None:
    print(f"== 网关回归探针 {base} ==")

    status, health = _get_json(f"{base}/health")
    if status != 200 or not isinstance(health, dict):
        report(False, "GET /health", "网关未响应",
               "重启 MCP：杀 8000 网关进程（WorkBuddy supervisor 约 5 秒自动拉起），"
               "或 pythonw -m tradex --http --host 127.0.0.1 --port 8000")
        return
    repo_ver = VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.exists() else ""
    tools = health.get("tools", -1)
    report(health.get("status") == "ok" and health.get("version") == repo_ver,
           "GET /health", f"service={health.get('service')} version={health.get('version')} tools={tools}",
           "网关版本与仓库 VERSION 不一致：重启 MCP 加载新代码")
    if expect_tools is not None:
        report(tools == expect_tools, "网关工具数", f"tools={tools}（期望 {expect_tools}）",
               "确认 config/mcp_tool_profile.json 的 profile 与 hidden 名单；全量口径由 "
               "tests/test_tools_total_count.py 断言")
    else:
        print(f"       工具数 {tools}（受 profile 影响；全量口径由 tests/test_tools_total_count.py 断言）")

    status, body = _get_json(f"{base}/api/v1/official/sources")
    sources = (((body or {}).get("data") or {}).get("sources")) if isinstance(body, dict) else None
    report(
        status == 200 and isinstance(body, dict) and body.get("code") == 0 and bool(sources),
        "行为探针 GET /api/v1/official/sources（get_official_sources 同源）",
        f"code={(body or {}).get('code')} sources={len(sources) if sources else 0}",
        "官方源接口异常：查 venv 依赖（pypdf 等）与 MCP 日志",
    )
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="tradex MCP 托管 venv 自检（只读）")
    ap.add_argument("--venv", type=Path, default=Path(os.environ.get("TRADEX_MCP_VENV", DEFAULT_VENV)),
                    help=f"托管 venv 路径（默认 {DEFAULT_VENV}，可用环境变量 TRADEX_MCP_VENV 覆盖）")
    ap.add_argument("--probe-http", nargs="?", const="http://127.0.0.1:8000", default=None,
                    metavar="BASE", help="追加网关探针（默认 http://127.0.0.1:8000）")
    ap.add_argument("--expect-tools", type=int, default=None,
                    help="断言 /health 的 tools 数（如本机 lean profile=119；全量 194 由测试断言）")
    args = ap.parse_args()

    venv = args.venv.expanduser()
    py = check_static(venv)
    if args.probe_http:
        if py is None:
            report(False, "网关探针", "静态检查未通过，跳过",
                   "先修复 venv（见上方 FAIL 处置），再重启 MCP 后重跑")
        else:
            check_probe(args.probe_http.rstrip("/"), args.expect_tools)

    if _failures:
        print(f"结论：FAIL（{_failures} 项未过）——按上方「处置」逐项修复后重跑")
        return 1
    print("结论：PASS（venv / 依赖 / 版本 / 指向全绿"
          + ("；网关与行为探针通过）" if args.probe_http else "）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
