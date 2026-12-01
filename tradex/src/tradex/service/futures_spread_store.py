"""跨品种价差日 K append-only 落库（SPREAD-02，2026-12-01）。

落库口径承自便携版 `update.py` 的 ``merge_new_rows``（SPEC 拍板④）：

- 落点 = hub ``data/futures_spread/spread_daily.db``（数据真源在 hub），
  可用环境变量 ``FUTURES_SPREAD_DATA_DIR`` 覆盖（测试专用）；
- 键 = ``pair + trade_date``（pair 已由 service 层按固定序归一化）；
- **append-only**：``INSERT OR IGNORE``——只追加新交易日，绝不改写历史行；
- **追加前 .bak**：仅当确有新行时对现有库文件做 ``.bak`` 快照（无新行不动
  库文件、不产生备份，与便携版 ``merge_new_rows`` 行为一致）；
- **幂等**：已存在的日期自动跳过，重跑零副作用。

分层：本模块不 import service（落库层无口径依赖），pair 仅做基本格式校验；
合成口径与取数编排在 `futures_spread_service`。
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("tradex.futures_spread_store")

ENV_DATA_DIR = "FUTURES_SPREAD_DATA_DIR"
DB_FILENAME = "spread_daily.db"

# schema v1：键 (pair, trade_date)，append-only（结构变更必须走新表迁移，不改写历史）
_SCHEMA = """
CREATE TABLE IF NOT EXISTS spread_daily (
    pair        TEXT NOT NULL,
    trade_date  INTEGER NOT NULL,
    open        REAL NOT NULL,
    high        REAL NOT NULL,
    low         REAL NOT NULL,
    close       REAL NOT NULL,
    a_close     REAL,
    b_close     REAL,
    source      TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL,
    PRIMARY KEY (pair, trade_date)
)
"""

_write_lock = threading.Lock()


def data_dir() -> Path:
    """落库根目录（默认 hub 仓库根 ``data/futures_spread``，环境变量可覆盖）。

    store.py → service → tradex(pkg) → src → tradex(子目录) → 仓库根，
    与 ``shortline.store`` 同款定位口径。
    """
    env = os.getenv(ENV_DATA_DIR, "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[4] / "data" / "futures_spread"


def db_path() -> Path:
    return data_dir() / DB_FILENAME


@contextmanager
def _connect(path: Path):
    """上下文管理器：保证连接显式关闭。

    ``sqlite3.Connection.__exit__`` 只 commit 不 close，Windows 上会锁住库文件
    （write_service._cursor 同款教训）。所有读写经此进出。
    """
    conn = sqlite3.connect(path)
    try:
        conn.execute(_SCHEMA)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def append_bars(pair: str, bars: list[dict], source: str = "") -> dict:
    """追加价差日 K（append-only + .bak + 幂等）。

    Args:
        pair: 组合（如 ``IC-IM``，已归一化；此处仅做基本校验）。
        bars: 合成价差日 K 列表，``[{"date", "open", "high", "low", "close",
              "a_close", "b_close"}, ...]``，任意顺序（入库前按日期排序）。
        source: 两腿数据来源标注（如 ``tq+tq``，仅记录不参与逻辑）。

    Returns:
        ``{ok, pair, added(新日期列表), skipped, total, backed_up, bak}``
        结构异常 / 日期缺失的 bar 整条拒绝（不写半截数据）。
    """
    pair = str(pair).strip().upper()
    if "-" not in pair:
        return {"ok": False, "pair": pair, "reason": "pair 格式非法（应为 <A>-<B>）"}

    rows: list[tuple] = []
    for b in bars:
        try:
            rows.append((
                pair, int(b["date"]), float(b["open"]), float(b["high"]),
                float(b["low"]), float(b["close"]),
                float(b.get("a_close") or 0), float(b.get("b_close") or 0),
            ))
        except (KeyError, TypeError, ValueError) as exc:
            return {"ok": False, "pair": pair,
                    "reason": f"bar 结构非法 date={b.get('date')}: {exc}"}
    rows.sort(key=lambda r: r[1])

    path = db_path()
    with _write_lock:
        existing: set[int] = set()
        if path.exists():
            with _connect(path) as conn:
                existing = {d for (d,) in conn.execute(
                    "SELECT trade_date FROM spread_daily WHERE pair = ?", (pair,))}

        fresh = [r for r in rows if r[1] not in existing]
        if not fresh:
            return {"ok": True, "pair": pair, "added": [], "skipped": len(rows),
                    "total": len(existing), "backed_up": False, "bak": ""}

        # 追加前备份（仅库文件已存在时；首建无历史可保护，与便携版一致）
        bak = ""
        if path.exists():
            bak_path = path.with_suffix(path.suffix + ".bak")
            shutil.copy2(path, bak_path)
            bak = str(bak_path)

        path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _connect(path) as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO spread_daily "
                "(pair, trade_date, open, high, low, close, a_close, b_close, "
                " source, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [r + (source, now) for r in fresh],
            )
        logger.info("价差日K落库 %s +%d 行（backup=%s）", pair, len(fresh), bool(bak))
        return {"ok": True, "pair": pair, "added": [r[1] for r in fresh],
                "skipped": len(rows) - len(fresh), "total": len(existing) + len(fresh),
                "backed_up": bool(bak), "bak": bak}


def load_bars(pair: str) -> list[dict]:
    """读某组合全部落库行（升序；库不存在 / 无行返回空表）。"""
    path = db_path()
    if not path.exists():
        return []
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT trade_date, open, high, low, close, a_close, b_close, source "
            "FROM spread_daily WHERE pair = ? ORDER BY trade_date",
            (str(pair).strip().upper(),),
        ).fetchall()
    return [{"date": d, "open": o, "high": h, "low": l, "close": c,
             "a_close": ac, "b_close": bc, "source": src}
            for d, o, h, l, c, ac, bc, src in rows]
