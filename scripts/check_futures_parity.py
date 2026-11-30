#!/usr/bin/env python3
"""期指升贴水双端一致性回归（FUTB-07）。

**验什么**：同一参数下，hub 与 TradeX 看板给出同一个数（容差 0.01），
并逐字段核对**键集合 / 类型 / 数值**三类差异——只比数值会漏掉「字段改名」
这类直接破前端契约的错（FUTB-06 硬约束 = 看板展示零变化）。

**两端怎么取数**（避免自证循环）：

- hub 侧：进程内调 `index_futures_service.build_view`（MCP 工具与 REST 端点
  共用的同一个派发单点）——**不经看板 shim**；
- 看板侧：HTTP 打看板自身四端点（`/api/futures/{basis,trend,chain,intraday}`），
  走的是「REST 路由 → shim → hub」的完整链路，正是前端看到的那条。

两侧是**两个独立进程**（各用自己的 venv），因此比对结果能同时证明：shim 剥键
正确、REST 契约未漂移、口径实现只有一份。

**剥离与豁免**（hub 独有 / 看板独有，均非契约差异）：

- hub 独有：所有视图 `cache_hit`；`trend` 的 `products[]`（看板 `series` 之外
  无此键，FUTB-06 shim 已剥，本脚本同款剥法）;
- 看板独有：`intraday` 走 DB 时多 `source` / `stale` / `empty`（D3：历史落库
  留看板）；
- `cached_at` 是构建时刻字符串，跨进程必然不同 → 排除。

**intraday 为什么分两档判**（2026-11-30 实测，不是理论推演）：
看板 `/intraday` 走 `futures_history`（60s 采样，写入时刻的**实时快照**，
且可能带 ≤60s 的缓存旧值），hub 走**上游分钟线收盘**按 HHMM 交集。两者
「同一分钟」对应的时刻不同：

| 观测 | 值 |
|---|---|
| 重合分钟 | 239（板 243 点 / hub 239 点） |
| 逐点 \\|Δbasis_pct\\| | 中位 **0.060**、p90 **0.214**、最大 **0.685** |
| ±1 分钟邻域最小差 | 中位 **0.006**（同一条曲线，采样时刻错位） |
| 回补行（ts 秒=00，源自分钟线） | 与 hub **完全一致** |

所以 DB 路径的数值差是**采样语义差**，不是口径漂移；0.01 逐点严比在该路径上
永远红。判据据此分两档，并由看板返回体的 `source` **运行时自动分流**（跨日 /
新库 / 采样线程未启用 → DB 空 → 回退实时链路 → 自动收紧回 0.01 严比）：

- `strict`（看板走实时回退 shim→hub，或其余三端）：**0.01 逐字段严比**；
- `sampled`（看板走 DB 采样）：**结构严比**（键集合 / 类型 / t 升序 / 四品种
  覆盖 / 重合率）+ **数量级护栏**（\\|Δ\\| > 1.0 判失败，防单位/品种错位），
  数值差以中位/p90/最大与「邻域 0.01 命中率」入表，不判失败。

**用法**（收盘后跑；盘中两侧上游时差会导致合法差异）：

    python scripts/check_futures_parity.py                  # 自动起 :8021 冒烟口，跑完必停
    python scripts/check_futures_parity.py --base-url http://127.0.0.1:8020  # 打已在跑的实例
    python scripts/check_futures_parity.py --json-out .scratch/futb07/run   # 落原始响应与报告

**不挂全量门**：需要看板进程 + 真连上游，属手动回归（与 `check_mcp_venv.py` 同款）。
门内的机械护栏是 `tests/test_futures_cross_endpoint.py`（比对器单测 + network 端到端）。

退出码：0 = 零差异；1 = 有差异；2 = 起看板/连看板失败。
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tradex" / "src"))

DEFAULT_TOL = 0.01
SAMPLED_MAX_DELTA = 1.0  # 采样档数量级护栏（basis_pct 量级 ~1，越界即单位/品种级错误）
HEALTH_TIMEOUT_SEC = 120.0  # 冷启动含 tradex-hub 导入（看板 smoke_check 90s + 宽限）


# ── 样本定义（与 FUTB-06 基线录制同一组 8 个端点）──────────────────────

@dataclass(frozen=True)
class Sample:
    """一个待比对的端点样本：看板 URL + hub 侧等价的 (view, days, product)。"""

    name: str
    path: str
    view: str
    days: int = 20
    product: str = "IC"
    board_only_keys: frozenset[str] = frozenset()  # 看板合法多出的键（非契约差异）
    series_by_minute: bool = False  # True = 按 t 取交集比（intraday）
    numeric: str = "auto"  # auto = 按看板 source 分流；strict = 0.01 严比；sampled = 采样档

    def effective_mode(self, board: dict) -> str:
        """auto 档按**看板实际走的路径**分流（不是写死）：

        `source == "db"` → DB 采样档；否则（空库回退 shim→hub，或其余三端）
        → 严格档。跨日 / 新库 / 采样线程未启用时会自动收紧到 0.01 严比。
        """
        if self.numeric != "auto":
            return self.numeric
        return "sampled" if board.get("source") == "db" else "strict"


SAMPLES: tuple[Sample, ...] = (
    Sample("basis", "/api/futures/basis", "snapshot", numeric="strict"),
    Sample("trend20", "/api/futures/trend?days=20", "trend", days=20, numeric="strict"),
    Sample("trend60", "/api/futures/trend?days=60", "trend", days=60, numeric="strict"),
    Sample("chain_IF", "/api/futures/chain?product=IF", "chain", product="IF", numeric="strict"),
    Sample("chain_IH", "/api/futures/chain?product=IH", "chain", product="IH", numeric="strict"),
    Sample("chain_IC", "/api/futures/chain?product=IC", "chain", product="IC", numeric="strict"),
    Sample("chain_IM", "/api/futures/chain?product=IM", "chain", product="IM", numeric="strict"),
    Sample(
        "intraday", "/api/futures/intraday", "intraday",
        board_only_keys=frozenset({"source", "stale", "empty"}),
        series_by_minute=True,
        numeric="auto",
    ),
)

# hub 独有键：cache_hit 全视图有；products 仅 trend 有（看板 series 之外无该键）
_HUB_ONLY_ALWAYS = ("cache_hit",)
_HUB_ONLY_BY_VIEW = {"trend": ("products",)}
_TIME_VARYING = frozenset({"cached_at"})


# ── 取数 ──────────────────────────────────────────────────────────

def hub_body(sample: Sample, *, retries: int = 3) -> dict:
    """hub 侧真实入口：`build_view`（MCP / REST 共用的派发单点），不经看板 shim。

    首次调用可能处于「无旧值但上游未回」→ `loading`；等后台刷新落定后重取，
    保证比的是已定值而非占位空态。
    """
    from tradex.service import index_futures_service as svc
    from tradex.utils import stale_cache

    unsettled: list[str] = []
    for _ in range(retries):
        body = svc.build_view(sample.view, sample.days, sample.product)
        unsettled = [k for k in ("loading", "stale", "error") if k in body]
        if not unsettled:
            return body
        stale_cache.wait_idle(HEALTH_TIMEOUT_SEC)
    raise RuntimeError(f"hub {sample.name} 三次取数仍不稳定（{unsettled}）")


def board_body(base_url: str, sample: Sample, *, retries: int = 90) -> dict:
    """看板侧：打自身端点（前端看到的那条链路）。等 `loading` 消失再取。"""
    url = base_url.rstrip("/") + sample.path
    # 直连铁律：本地探测绝不过系统代理
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(retries):
        with opener.open(url, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if not body.get("loading"):
            return body
        time.sleep(1.0)
    raise RuntimeError(f"看板 {sample.name} 一直 loading（{retries}s 未定）")


def strip_hub_only(body: dict, view: str) -> dict:
    """剥 hub 独有键，产看板契约形态（与 FUTB-06 shim 同款剥法）。"""
    drop = set(_HUB_ONLY_ALWAYS) | set(_HUB_ONLY_BY_VIEW.get(view, ()))
    return {k: v for k, v in body.items() if k not in drop}


# ── 比对器（三类判：键集合 / 类型 / 数值）──────────────────────────────

@dataclass
class CompareResult:
    sample: str
    numeric: str = "strict"
    fields: int = 0
    diffs: list[dict] = field(default_factory=list)
    deltas: list[float] = field(default_factory=list)
    prod_deltas: list[float] = field(default_factory=list)  # 采样档：四品种同分钟 |Δ|
    points_board: int = 0
    points_hub: int = 0
    points_overlap: int = 0
    series_by_minute: bool = False
    neighbor_hit: int = 0
    neighbor_total: int = 0

    def count(self, kind: str) -> int:
        return sum(1 for d in self.diffs if d["kind"] == kind)

    @property
    def ok(self) -> bool:
        return not self.diffs

    @property
    def _dist(self) -> list[float]:
        """分布口径：采样档只看四品种同分钟差（避开 t 等恒等字段拉低分位）。"""
        return self.prod_deltas or self.deltas

    @property
    def max_delta(self) -> float:
        return max(self._dist) if self._dist else 0.0

    def pct(self, q: float) -> float:
        """差值分位（q ∈ 0..1）；无样本返回 0。"""
        if not self._dist:
            return 0.0
        s = sorted(self._dist)
        return s[min(int(len(s) * q), len(s) - 1)]

    @property
    def neighbor_rate(self) -> float:
        return self.neighbor_hit / self.neighbor_total if self.neighbor_total else 0.0


def _scalar(a: Any, b: Any, path: str, tol: float, res: CompareResult,
            *, judge: bool) -> None:
    """标量比对：类型优先（int/float/None/str 分判），数值按容差。

    `judge=False` 时只记差值、不判失败（采样档，见模块 docstring）。
    """
    if a is None or b is None:
        if not (a is None and b is None):
            res.diffs.append({
                "path": path, "kind": "type",
                "detail": f"None vs {type(b).__name__}" if a is None else f"{type(a).__name__} vs None",
            })
        return
    if isinstance(a, bool) or isinstance(b, bool):
        if type(a) is not type(b):
            res.diffs.append({"path": path, "kind": "type",
                              "detail": f"{type(a).__name__} vs {type(b).__name__}"})
        elif a != b:
            res.diffs.append({"path": path, "kind": "value", "detail": f"{a} vs {b}"})
        return
    if type(a) is not type(b):
        # int ↔ float 是真问题：JSON 侧形态一变，前端 TS 联合类型即失配
        res.diffs.append({"path": path, "kind": "type",
                          "detail": f"{type(a).__name__} vs {type(b).__name__}"})
        return
    if isinstance(a, (int, float)):
        delta = abs(float(a) - float(b))
        res.deltas.append(delta)
        if judge and delta > tol:
            res.diffs.append({
                "path": path, "kind": "value",
                "detail": f"{a} vs {b}（Δ={delta:.6f} > {tol}）",
            })
        return
    if a != b:
        res.diffs.append({"path": path, "kind": "value", "detail": f"{a!r} vs {b!r}"})


def _walk(a: Any, b: Any, path: str, tol: float, res: CompareResult,
          *, by_minute: bool = False, judge: bool = True) -> None:
    """递归比对（a = hub 基准，b = 看板）。"""
    if isinstance(a, dict) and isinstance(b, dict):
        ka, kb = set(a), set(b)
        missing = sorted(ka - kb)      # hub 有、看板没有
        extra = sorted(kb - ka)        # 看板有、hub 没有
        if missing:
            res.diffs.append({"path": path, "kind": "key", "detail": f"看板缺键 {missing}"})
        if extra:
            res.diffs.append({"path": path, "kind": "key", "detail": f"看板多键 {extra}"})
        for k in sorted(ka & kb):
            if k in _TIME_VARYING:
                continue
            res.fields += 1
            _walk(a[k], b[k], f"{path}.{k}" if path else k, tol, res,
                  by_minute=by_minute, judge=judge)
        return

    if isinstance(a, list) and isinstance(b, list):
        if by_minute and path.rsplit(".", 1)[-1] == "series":
            _walk_by_minute(a, b, path, tol, res, judge=judge)
            return
        if len(a) != len(b):
            res.diffs.append({"path": path, "kind": "len",
                              "detail": f"长度 hub={len(a)} 看板={len(b)}"})
        for i, (x, y) in enumerate(zip(a, b)):
            res.fields += 1
            _walk(x, y, f"{path}[{i}]", tol, res, judge=judge)
        return

    if type(a) is not type(b) and not (a is None or b is None):
        res.diffs.append({"path": path, "kind": "type",
                          "detail": f"{type(a).__name__} vs {type(b).__name__}"})
        return
    _scalar(a, b, path, tol, res, judge=judge)


def _is_num(v: Any) -> bool:
    """数值判定（排除 bool：True/False 不是数值参与差值统计）。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _walk_by_minute(a: list, b: list, path: str, tol: float, res: CompareResult,
                    *, judge: bool) -> None:
    """分钟序列比对（intraday）：只比两侧**重合分钟**，点数差异如实记录。

    看板侧来自 60s 采样库（含回补），hub 侧来自上游分钟线交集——点数天然可能不同，
    点数差异不判失败；但重合为空则无法证明一致性，按失败记。

    采样档（`judge=False`）额外算「±1 分钟邻域 0.01 命中率」：同一条曲线因采样
    时刻错位产生的差，在邻域内能被吸收；口径/单位错则不能。该指标如实入表，
    不单独判失败（判定看结构 + 数量级护栏）。
    """
    ma = {row.get("t"): row for row in a if isinstance(row, dict) and "t" in row}
    mb = {row.get("t"): row for row in b if isinstance(row, dict) and "t" in row}
    res.points_hub, res.points_board = len(ma), len(mb)
    overlap = sorted(set(ma) & set(mb))
    res.points_overlap = len(overlap)
    if not overlap:
        # 盘前 / 收盘后 / 上游全断源：两侧都空序列是合法答案（FUTB-04 设计内），
        # 不算「无重合」失败；只有一侧有点、另一侧为空才是真差异。
        if len(ma) == len(mb) == 0:
            return
        res.diffs.append({"path": path, "kind": "len",
                          "detail": f"无重合分钟（hub={len(ma)} 看板={len(mb)}）"})
        return

    hub_keys = sorted(ma)
    pos = {t: i for i, t in enumerate(hub_keys)}
    for t in overlap:
        res.fields += 1
        _walk(ma[t], mb[t], f"{path}[t={t}]", tol, res, judge=judge)
        if judge:
            continue
        i = pos[t]
        for pid in ("IF", "IH", "IC", "IM"):
            if not _is_num(mb[t].get(pid)):
                continue  # 类型错已由结构比对报过，这里只算数值命中
            best = min(
                (abs(mb[t][pid] - ma[hub_keys[j]][pid])
                 for j in (i - 1, i, i + 1)
                 if 0 <= j < len(hub_keys) and _is_num(ma[hub_keys[j]].get(pid))),
                default=float("inf"),
            )
            res.neighbor_total += 1
            res.neighbor_hit += best <= tol
            if _is_num(ma[t].get(pid)):
                res.prod_deltas.append(abs(mb[t][pid] - ma[t][pid]))


def compare(sample: Sample, hub: dict, board: dict, *, tol: float = DEFAULT_TOL) -> CompareResult:
    """一个样本的完整比对（先按样本规则剥键，再三类判：键 / 类型 / 数值）。"""
    mode = sample.effective_mode(board)
    res = CompareResult(sample=sample.name, numeric=mode,
                        series_by_minute=sample.series_by_minute)
    hub_norm = strip_hub_only(hub, sample.view)
    # DB 专属键只在采样档豁免：严格档（实时回退）若冒出 source，必须判差异
    board_norm = ({k: v for k, v in board.items() if k not in sample.board_only_keys}
                  if mode == "sampled" else dict(board))
    judge = mode == "strict"
    _walk(hub_norm, board_norm, "", tol, res, by_minute=sample.series_by_minute, judge=judge)
    if not judge and res.max_delta > SAMPLED_MAX_DELTA:
        res.diffs.append({
            "path": "(整体)", "kind": "magnitude",
            "detail": f"采样档数量级护栏：最大 Δ={res.max_delta:.4f} > {SAMPLED_MAX_DELTA}",
        })
    return res


# ── 看板进程管理（冒烟口 :8021；跑完必停）──────────────────────────────

def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _health_ok(base_url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(base_url.rstrip("/") + "/api/health", timeout=3) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def start_board(board_root: Path, port: int) -> subprocess.Popen:
    """起看板冒烟实例（看板自己的 venv；NO_PROXY 直连铁律同 start.bat）。"""
    py = board_root / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        raise RuntimeError(f"看板 venv 不存在：{py}")
    env = {**os.environ, "NO_PROXY": "*", "no_proxy": "*", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen(
        [str(py), "-m", "uvicorn", "tradex_app.api.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(board_root), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + HEALTH_TIMEOUT_SEC
    base = f"http://127.0.0.1:{port}"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"看板进程提前退出（returncode={proc.returncode}）")
        if _health_ok(base):
            return proc
        time.sleep(1.0)
    stop_board(proc)
    raise RuntimeError(f"看板 :{port} 未在 {HEALTH_TIMEOUT_SEC:.0f}s 内就绪")


def stop_board(proc: subprocess.Popen) -> None:
    """停看板子进程（异常路径也必须走到）。"""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


# ── 输出 ──────────────────────────────────────────────────────────

def render(results: list[CompareResult], *, tol: float) -> str:
    """人读表：每样本一行，字段数 / 三类差异 / 最大偏差 / 分时点数 / 数值分布。"""
    head = (f"{'样本':<10}{'档':<8}{'字段':>6}{'键差':>6}{'类型差':>7}{'数值差':>7}"
            f"{'最大Δ':>9}  分时点数(板/hub/重合)  数值分布")
    lines = [head, "-" * len(head)]
    for r in results:
        pts = (f"{r.points_board}/{r.points_hub}/{r.points_overlap}"
               if r.series_by_minute else "—")
        if r.numeric == "sampled" and r.deltas:
            dist = (f"四品种逐分钟 中位 {r.pct(0.5):.4f} / p90 {r.pct(0.9):.4f} / "
                    f"邻域命中 {r.neighbor_rate:.0%}")
        else:
            dist = ""
        lines.append(
            f"{r.sample:<10}{r.numeric:<8}{r.fields:>6}{r.count('key'):>6}"
            f"{r.count('type'):>7}{r.count('value') + r.count('len'):>7}"
            f"{r.max_delta:>9.4f}  {pts:<20}  {dist}"
        )
    total = sum(len(r.diffs) for r in results)
    fields = sum(r.fields for r in results)
    lines.append("-" * len(head))
    lines.append(f"合计：{len(results)} 个样本 / {fields} 个字段 / 差异 {total} 条（容差 {tol}）")
    for r in results:
        for d in r.diffs:
            lines.append(f"  [{r.sample}] {d['kind']:<9} {d['path']}: {d['detail']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="期指升贴水双端一致性回归（FUTB-07）")
    ap.add_argument("--port", type=int, default=8021, help="看板冒烟口（默认 8021，不动 8020）")
    ap.add_argument("--board-root", type=Path,
                    default=ROOT.parent / "tradex", help="看板仓根（默认 ../tradex）")
    ap.add_argument("--base-url", default="", help="直接打已在跑的看板实例（给了就不再起进程）")
    ap.add_argument("--no-server", action="store_true", help="不起看板进程，仅用 --base-url")
    ap.add_argument("--tol", type=float, default=DEFAULT_TOL, help=f"数值容差（默认 {DEFAULT_TOL}）")
    ap.add_argument("--json-out", type=Path, default=None, help="原始响应与报告落盘目录")
    args = ap.parse_args(argv)

    base_url = args.base_url or f"http://127.0.0.1:{args.port}"
    proc: subprocess.Popen | None = None
    try:
        if not args.base_url and not args.no_server:
            if _port_in_use(args.port):
                print(f"[parity] :{args.port} 已有进程在听——不抢占、不杀它。"
                      f"改用 --base-url 指向它，或先停掉。", file=sys.stderr)
                return 2
            print(f"[parity] 起看板冒烟口 :{args.port}（{args.board_root}）")
            proc = start_board(args.board_root, args.port)
            print(f"[parity] :{args.port} health 就绪")
        if not _health_ok(base_url):
            print(f"[parity] 连不上看板：{base_url}/api/health", file=sys.stderr)
            return 2

        results: list[CompareResult] = []
        raw: dict[str, dict] = {}
        for sample in SAMPLES:
            hub = hub_body(sample)
            board = board_body(base_url, sample)
            results.append(compare(sample, hub, board, tol=args.tol))
            raw[sample.name] = {"hub": hub, "board": board}

        print(render(results, tol=args.tol))

        if args.json_out:
            args.json_out.mkdir(parents=True, exist_ok=True)
            for name, pair in raw.items():
                for side, body in pair.items():
                    (args.json_out / f"{name}.{side}.json").write_text(
                        json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True),
                        encoding="utf-8")
            report = {
                "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "board_url": base_url,
                "tolerance": args.tol,
                "sampled_max_delta": SAMPLED_MAX_DELTA,
                "samples": [
                    {"sample": r.sample, "numeric": r.numeric, "fields": r.fields,
                     "key": r.count("key"), "type": r.count("type"),
                     "value": r.count("value") + r.count("len"),
                     "max_delta": round(r.max_delta, 6),
                     "median_delta": round(r.pct(0.5), 6),
                     "p90_delta": round(r.pct(0.9), 6),
                     "neighbor_hit": r.neighbor_hit, "neighbor_total": r.neighbor_total,
                     "points": {"board": r.points_board, "hub": r.points_hub,
                                "overlap": r.points_overlap},
                     "board_source": raw[r.sample]["board"].get("source", "realtime"),
                     "diffs": r.diffs}
                    for r in results
                ],
            }
            (args.json_out / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[parity] 证据落盘：{args.json_out}")

        return 0 if all(r.ok for r in results) else 1
    finally:
        if proc is not None:
            stop_board(proc)
            print(f"[parity] :{args.port} 冒烟实例已停")


if __name__ == "__main__":
    raise SystemExit(main())
