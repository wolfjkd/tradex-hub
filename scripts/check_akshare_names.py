"""akshare 旧名零引用 + 动态名字表存在性护栏（DEP-AKSHARE-121 T4，确定性护栏）。

背景：akshare 1.20.41–46 集中改名 21 个活跃调用面（1.20.55 起旧名调用直接
`AttributeError: <旧名> 已在 <版本> 更名为 <新名>`，不自动转发）。T2 完成改名
适配后，本脚本把「旧名零引用」钉成全量门内的确定性检查，防新代码/测试 mock
误用旧名回归；同时校验 `_POOL_AK_FUNCS` 这类**动态名字表**（`getattr(ak,
func_name)` 取名字，静态名称访问扫不到）里的名字在当前安装的 akshare 下
`hasattr` 为真（防上游再次改名静默炸）。

维护方式：`RENAMED`（旧名 → 新名 → 改名版本）是唯一维护点——下次上游再
改名时只往表里补一行，不改脚本逻辑。扫描范围与 check_pyflakes 同口径：
`tradex/src` + `tests` + `tradex/tests` + `scripts`（文本后缀 .py/.md/.json/
.txt/.toml/.yaml/.yml/.bat/.ps1），命中旧名（标识符边界）即 FAIL。

特例与边界：
  - `CONTEXT_ONLY` 显式登记在扫描范围内仍合法出现的旧名并写明理由：
    `news_cctv` 同时是 news_data 的公共 endpoint 键（`endpoint == "news_cctv"`
    对外契约）与 docstring 枚举，不能改名；对该名只拦「akshare 接口引用
    形态」（`ak.news_cctv` / `akshare.news_cctv` / `from akshare import
    news_cctv` / `getattr(..., "news_cctv")`），其余旧名一律全上下文拦；
  - 脚本自身不参与扫描（`RENAMED` 清单数据本身含旧名）。
  - 动态名字表：AST 收集 `tradex/src` 下所有 `DYNAMIC_NAME_TABLES` 中表名的
    赋值为 dict 字面量的字符串值，逐个在**当前解释器**安装的 akshare 上
    `hasattr` 必须为真。

用法：python scripts/check_akshare_names.py  →  退出码 0 全绿 / 1 有命中或缺失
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
SRC_ROOT = ROOT / "tradex" / "src"
TEXT_SUFFIXES = {".py", ".md", ".json", ".txt", ".toml", ".yaml", ".yml", ".bat", ".ps1"}
SELF_PATH = Path(__file__).resolve()

# 旧名 → 新名 → 改名版本（唯一维护点：上游再改名只加行；来源见 DEP-AKSHARE-121 §1.2）
RENAMED: list[tuple[str, str, str]] = [
    ("bond_cov_comparison", "bond_cb_comparison_em", "1.20.44"),
    ("bond_zh_cov", "bond_cb_list_em", "1.20.44"),
    ("bond_zh_cov_info", "bond_cb_info_em", "1.20.44"),
    ("bond_zh_cov_value_analysis", "bond_cb_value_analysis_em", "1.20.44"),
    ("bond_zh_us_rate", "bond_zh_us_yield_em", "1.20.41"),
    ("macro_china_money_supply", "macro_china_money_supply_em", "1.20.42"),
    ("news_cctv", "alternative_news_cctv", "1.20.45"),
    ("news_economic_baidu", "macro_calendar_baidu", "1.20.41"),
    ("news_report_time_baidu", "stock_calendar_report_baidu", "1.20.41"),
    ("news_trade_notify_dividend_baidu", "stock_calendar_dividend_baidu", "1.20.41"),
    ("news_trade_notify_suspend_baidu", "stock_calendar_suspend_baidu", "1.20.41"),
    ("stock_fund_flow_industry", "stock_fund_flow_industry_ths", "1.20.45"),
    ("stock_rank_forecast_cninfo", "stock_rating_forecast_cninfo", "1.20.41"),
    ("stock_sector_fund_flow_rank", "stock_fund_flow_sector_rank_em", "1.20.45"),
    ("stock_zh_a_hist", "stock_zh_a_hist_em", "1.20.46"),
    ("stock_zh_a_spot", "stock_zh_a_spot_sina", "1.20.46"),
    ("stock_zh_index_daily_em", "index_zh_daily_em", "1.20.44"),
    ("stock_zh_index_daily_tx", "index_zh_daily_tx", "1.20.44"),
    ("stock_zh_index_spot_em", "index_zh_spot_em", "1.20.44"),
    ("stock_zh_index_spot_sina", "index_zh_spot_sina", "1.20.44"),
    ("tool_trade_date_hist_sina", "calendar_trade_date_hist_sina", "1.20.45"),
]

# 在扫描范围内仍合法出现的旧名（必须写明理由；非表内的旧名一律全上下文拦）
CONTEXT_ONLY = {
    "news_cctv": "news_data 公共 endpoint 键 + docstring 枚举（对外契约，非 akshare 接口名），"
    "仅拦 akshare 接口引用形态（ak.news_cctv / akshare.news_cctv / from akshare import / getattr）",
}

# 动态名字表（模块级 dict：值 = getattr(ak, func_name) 取用的 akshare 属性名）
DYNAMIC_NAME_TABLES = {"_POOL_AK_FUNCS"}


def _token_re(name: str) -> re.Pattern[str]:
    """标识符边界匹配（ASCII 边界——中文 locale 下 \\b 不可靠，同 T2 核验口径）。"""
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])")


def _context_only_re(name: str) -> re.Pattern[str]:
    """context-only 旧名只拦 akshare 接口引用形态（属性访问 / import / getattr）。"""
    e = re.escape(name)
    boundary = rf"(?<![A-Za-z0-9_]){e}(?![A-Za-z0-9_])"
    return re.compile(
        rf"[A-Za-z_][A-Za-z0-9_]*\.{e}(?![A-Za-z0-9_])"  # ak.news_cctv / "akshare.news_cctv" / mock.news_cctv
        rf"|from\s+akshare\s+import\s+[^\n]*{boundary}"
        rf"|getattr\s*\([^)\n]*['\"]{e}['\"]"
    )


def scan_old_names() -> list[str]:
    """扫描四个根返回命中行列表（「path:line: 旧名 → 新名（版本）｜snippet」）。"""
    patterns = {
        old: (_token_re(old), _context_only_re(old) if old in CONTEXT_ONLY else None)
        for old, _new, _ver in RENAMED
    }
    new_of = {old: (new, ver) for old, new, ver in RENAMED}
    hits: list[str] = []
    seen: set[tuple[str, int, str]] = set()
    for root in SCAN_ROOTS:
        if not root.exists():
            continue
        for f in sorted(root.rglob("*")):
            if not f.is_file() or "__pycache__" in f.parts:
                continue
            if f.suffix.lower() not in TEXT_SUFFIXES or f.resolve() == SELF_PATH:
                continue
            text = f.read_text(encoding="utf-8", errors="ignore")
            rel = f.relative_to(ROOT).as_posix()
            for lineno, line in enumerate(text.splitlines(), 1):
                for old, (token_re, ctx_re) in patterns.items():
                    matched = bool((ctx_re or token_re).search(line))
                    if not matched:
                        continue
                    key = (rel, lineno, old)
                    if key in seen:
                        continue
                    seen.add(key)
                    new, ver = new_of[old]
                    snippet = line.strip()[:160]
                    hits.append(
                        f"{rel}:{lineno}: 旧名 {old} → {new}（akshare {ver} 已改名）｜{snippet}"
                    )
    return hits


def collect_dynamic_names() -> list[tuple[str, int, str, str]]:
    """AST 收集 `tradex/src` 动态名字表：（relpath, lineno, 表名, akshare 属性名）。"""
    found: list[tuple[str, int, str, str]] = []
    for f in sorted(SRC_ROOT.rglob("*.py")):
        if "__pycache__" in f.parts:
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        rel = f.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            else:
                continue
            for target in targets:
                if not (isinstance(target, ast.Name) and target.id in DYNAMIC_NAME_TABLES):
                    continue
                if not isinstance(value, ast.Dict):
                    continue
                for item in value.values:
                    if isinstance(item, ast.Constant) and isinstance(item.value, str):
                        found.append((rel, node.lineno, target.id, item.value))
    return found


def check_dynamic_names() -> tuple[int, list[str]]:
    """动态名字表逐个 hasattr 校验；返回 (检查数, 缺失清单)。"""
    entries = collect_dynamic_names()
    try:
        import akshare as ak
    except Exception as exc:  # noqa: BLE001 — 护栏只报缺失，不掩原因
        return len(entries), [f"import akshare 失败：{type(exc).__name__}: {exc}"]
    missing: list[str] = []
    for rel, lineno, table, name in entries:
        if not hasattr(ak, name):
            missing.append(
                f"{rel}:{lineno}: {table} 中的 {name} 在当前 akshare（{getattr(ak, '__version__', '?')}）不存在"
            )
    return len(entries), missing


def main() -> int:
    hits = scan_old_names()
    checked, missing = check_dynamic_names()
    if not hits and not missing:
        print(
            f"[OK] akshare 旧名零引用（{len(RENAMED)} 个旧名 × {len(SCAN_ROOTS)} 根："
            "tradex/src + tests + tradex/tests + scripts）；"
            f"动态名字表 {checked} 个名字在当前 akshare 下 hasattr 全真"
        )
        return 0
    if hits:
        print(f"[FAIL] 命中 {len(hits)} 处已改名旧名（1.21.6 下调用即 AttributeError，不转发）：")
        for line in hits:
            print(f"  - {line}")
        print("处置：改用新名；旧名映射见本脚本 RENAMED 表（唯一维护点）。")
    if missing:
        print(f"[FAIL] 动态名字表 akshare 属性缺失 {len(missing)} 个（上游再改名/降级即静默炸）：")
        for line in missing:
            print(f"  - {line}")
        print("处置：核对当前已安装 akshare 的可用接口名并更新动态名字表/版本声明。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
