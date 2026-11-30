"""pyflakes F821 + F401/F841 全仓扫描（QI-RETRO-03 确定性护栏）。

QI-BUG-01（fetch_profit_forecast 内 prefix NameError 被组合函数 except 吞成
valuation_note，潜伏数月）与 A⑨ 拆分期间 pyflakes 临时护航实抓 9 处搬运缺漏
共同证明：未定义名类编程错误必须由门机械拦截，不再依赖人肉临时护航。

门口径（2026-11-22 立项；2026-11-30 #63 卫生批扩门）：
  - F821 未定义名（pyflakes UndefinedName / UndefinedLocal /
    UndefinedExport 三形态）——NameError 级编程错误，零容忍
    （含语法错误文件：解析失败则 F821 无法核验，同样门红）；
  - F401 unused import / F841 unused local variable——2026-11-30 卫生批
    全仓清零后挂门，防回流（rd 批次已按模块落盘清零，单批可独立回滚）；
    确有副作用的 import 一律不允许以裸 noqa 放过，须改写代码或书面说明。

扫描范围：tradex/src（tradex + astock_signals 两包）+ tests + tradex/tests
+ scripts（含 _retired——退役脚本若有 F821 同样门红，退役 ≠ 带病）。
依赖：pyflakes（pyproject dev extra 声明；venv 缺失时门红并提示安装）。

用法：python scripts/check_pyflakes.py  →  退出码 0 全绿 / 1 有告警
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_ROOTS = [
    ROOT / "tradex" / "src",
    ROOT / "tests",
    ROOT / "tradex" / "tests",
    ROOT / "scripts",
]


def find_undefined_names(scan_roots: list[Path]) -> list[str]:
    """扫描 .py 文件返回 F821 报告行列表，空列表 = 零告警。

    位置为「文件:行」相对仓库根（与 check_dep_sync 等同款相对化显示）。
    """
    return scan_all(scan_roots)["F821"]


def find_unused(scan_roots: list[Path]) -> tuple[list[str], list[str]]:
    """扫描返回 (F401 unused import 列表, F841 unused variable 列表)。"""
    groups = scan_all(scan_roots)
    return groups["F401"], groups["F841"]


def scan_all(scan_roots: list[Path]) -> dict[str, list[str]]:
    """单次遍历按门类分组：F821 / F401 / F841。

    F401/F841 支持行级 `# noqa` 豁免（与 ruff 口径对齐；pyflakes 本身不认 noqa）：
    兼容 re-export（from .mod import x  # noqa: F401）与故意副作用 import
    （import tradex  # noqa: F401 ← 触发 __init__）凭注释豁免。F821 零容忍，不豁免。
    """
    from pyflakes import messages as msgs
    from pyflakes.checker import Checker

    groups: dict[str, list[str]] = {"F821": [], "F401": [], "F841": []}
    f821_kinds = (msgs.UndefinedName, msgs.UndefinedLocal, msgs.UndefinedExport)
    for root in scan_roots:
        for f in sorted(root.rglob("*.py")):
            rel = f.relative_to(ROOT).as_posix()
            text = f.read_text(encoding="utf-8", errors="ignore")
            try:
                tree = ast.parse(text)
            except SyntaxError as exc:
                groups["F821"].append(f"{rel}:{exc.lineno}: syntax error, F821 无法核验")
                continue
            lines = text.splitlines()
            checker = Checker(tree, filename=str(f))
            for m in checker.messages:
                msg = f"{rel}:{m.lineno}: {m.message % m.message_args}"
                if isinstance(m, f821_kinds):
                    groups["F821"].append(msg)
                elif isinstance(m, msgs.UnusedImport):
                    if not _suppressed(lines, m.lineno, "F401"):
                        groups["F401"].append(msg)
                elif isinstance(m, msgs.UnusedVariable):
                    if not _suppressed(lines, m.lineno, "F841"):
                        groups["F841"].append(msg)
    return groups


_NOQA_RE = re.compile(r"#\s*noqa(?::\s*([A-Z0-9,\s]+))?", re.IGNORECASE)


def _suppressed(lines: list[str], lineno: int, code: str) -> bool:
    """该行是否用 `# noqa` / `# noqa: F401` 书面豁免。"""
    if not 1 <= lineno <= len(lines):
        return False
    m = _NOQA_RE.search(lines[lineno - 1])
    if not m:
        return False
    codes = {c.strip().upper() for c in (m.group(1) or "").split(",") if c.strip()}
    return not codes or code in codes


def main() -> int:
    groups = scan_all(SCAN_ROOTS)
    f821, f401, f841 = groups["F821"], groups["F401"], groups["F841"]

    if not f821 and not f401 and not f841:
        print(
            f"[OK] 全仓零告警（扫描 {len(SCAN_ROOTS)} 根：tradex/src + tests + tradex/tests + scripts）："
            "F821 未定义名 0 / F401 未用 import 0 / F841 未用局部变量 0"
        )
        return 0

    if f821:
        print(f"[FAIL] 发现 {len(f821)} 处未定义名（NameError 级编程错误，零容忍）：")
        for line in f821:
            print(f"  - {line}")
        print("处置：补 import / 修正引用名；组合函数内不得用 except 吞 NameError（见 QI-BUG-01 教训）。")
    if f401 or f841:
        print(f"[FAIL] 发现 F401 未用 import {len(f401)} 处 / F841 未用局部变量 {len(f841)} 处（卫生门，#63 起挂门）：")
        for line in f401 + f841:
            print(f"  - {line}")
        print("处置：ruff check --select F401,F841 --fix <文件>；有副作用 import 改写代码，不得裸 noqa。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
