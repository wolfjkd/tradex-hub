"""读通达信本地数据（离线，不封 IP）。

能力源自开源项目 **mootdx**（https://github.com/mootdx/mootdx，通达信数据读取封装），
借鉴其 reader 模块对 vipdoc 本地二进制文件的定位与解析思路，此处自行用 struct 实现
（不引入 mootdx 底层的 tdxpy 依赖，更轻量）。

通达信每天收盘后把行情写成本地二进制文件：
  - 日线：vipdoc/{market}/lday/{market}{code}.day（每条 32 字节）
  - 5分钟：vipdoc/{market}/fzline/{market}{code}.lc5
  - 1分钟：vipdoc/{market}/minline/{market}{code}.lc1

价值：本地数据零网络依赖，全市场 5900+ 只票离线可取，
是「东财被封、网络全断」时的兜底数据源。数据新鲜度取决于通达信最后更新的时间。

本地数据路径配置（2026-10-14 老板需求；2026-12-01 TICKET-01 单一真源收拢到 hub）：
  优先级从高到低（四层）：
    1. set_tdx_dir(path) 运行时设置（最高，外部进程热切换用）
    2. 配置文件 data/tdx_path.json 的 path 字段（UI 操作意图，压过部署期 env 残留）
    3. 环境变量 TRADEX_TDX_DIR
    4. _TDX_CANDIDATES 自动探测
  配置文件真源 = hub data/tdx_path.json（env TRADEX_TDX_CONFIG 可覆盖路径），
  读取带 mtime 签名缓存：外部进程改了文件，下次 detect_tdx_dir 自动重新解析——
  hub 网关进程免重启热生效的关键机制。
  clear_cache() 清缓存让新设置立即生效（缓存是进程级，
  import 后绑定的旧路径只有清缓存才会重新探测）。
"""
from __future__ import annotations

import json
import logging
import os
import struct
from pathlib import Path

import pandas as pd

logger = logging.getLogger("tradex.tdx_local")

ENV_CONFIG = "TRADEX_TDX_CONFIG"  # 真源配置文件路径覆盖（测试/部署用）

# 通达信安装目录候选（自动探测最新可用的，按优先级从上到下）
_TDX_CANDIDATES = [
    "D:/通达信金融终端X64(开心果整合版)V2026.11",  # 2026-12-01 老板更新的整合版（vipdoc 实测 6073 个日线文件）
    "D:/通达信金融终端X64(开心果整合版)V2026.8",  # 旧整合版，仅作新版缺数据时的回退
    "D:/通达信金融终端(开心果交易版)V2026.6",
    "D:/通达信金融终端(开心果交易版)V2026.3",
    "D:/通达信金融终端(开心果交易版)V2026",
    "D:/ciccwm_allinone",
    "C:/new_tdx",
]

# 进程内缓存：
#   - None 表示尚未探测；非 None 是已锁定的目录（含外部 set 的）
#   - 与 _tdxdir_external 配合：external 优先级最高，但探测结果也缓存避免重复 IO
_tdxdir_cache: Path | None = None
# 外部显式设置的目录（最高优先级）。set_tdx_dir 写、clear_cache 重置。
_tdxdir_external: Path | None = None
# 配置文件 mtime 签名缓存 (config_path_str, mtime | None)：签名变了 → 目录缓存失效。
# 这是外部改文件 → 本进程免重启生效的关键；None = 尚未读过。
_cfg_cache: tuple[str, float | None] | None = None


def clear_cache() -> None:
    """清空目录缓存与配置签名缓存，让下次 detect_tdx_dir() 全链重新探测。

    调用场景：上层通过 POST /api/tdx/path 改了外部配置后，立即调用本函数，
    让后续 fetch_local_kline 等读路径操作命中新配置。
    """
    global _tdxdir_cache, _tdxdir_external, _cfg_cache
    _tdxdir_cache = None
    _tdxdir_external = None
    _cfg_cache = None


def config_path() -> Path:
    """真源配置文件路径：env TRADEX_TDX_CONFIG 可覆盖，默认 hub 仓库根 data/tdx_path.json。

    定位口径与 futures_spread_store 一致：本文件位于 <root>/tradex/src/tradex/
    data_sources/ → parents[4] = hub 仓库根。
    """
    env = os.environ.get(ENV_CONFIG, "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[4] / "data" / "tdx_path.json"


def load_config() -> dict:
    """读真源配置文件（每次直读，不做缓存）。缺失/坏 JSON → {"path": ""}。"""
    cfg = {"path": ""}
    cp = config_path()
    if not cp.exists():
        return cfg
    try:
        user = json.loads(cp.read_text(encoding="utf-8"))
        if isinstance(user, dict):
            cfg.update(user)
    except Exception as e:  # noqa: BLE001 —— 坏 JSON 按未配置处理，不向读路径抛错
        logger.warning("tdx config load failed (%s): %s", cp, e)
    return cfg


def save_config(path: str | Path) -> Path:
    """写真源配置文件（原子替换）+ set_tdx_dir 热刷新，返回写入的文件路径。

    path 空字符串 = 清空外部配置（落盘 {"path": ""}，探测回退到 env/候选）。
    UI 保存的唯一入口；看板与 hub 网关进程都经此写，保证单一真源。
    """
    p = str(path).strip()
    cp = config_path()
    cp.parent.mkdir(parents=True, exist_ok=True)
    tmp = cp.with_name(cp.name + ".tmp")
    tmp.write_text(json.dumps({"path": p}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, cp)
    global _cfg_cache, _tdxdir_cache
    _cfg_cache = None       # 签名缓存立即失效，下次 detect 重读
    _tdxdir_cache = None
    set_tdx_dir(p or None)  # 本进程热刷新（外部 set 层）
    return cp


def _config_signature() -> tuple[str, float | None]:
    """真源配置文件签名 (path, mtime)；文件不存在 mtime=None。"""
    cp = config_path()
    try:
        return (str(cp), cp.stat().st_mtime)
    except OSError:
        return (str(cp), None)


def set_tdx_dir(path: str | Path | None) -> Path | None:
    """运行时显式设置通达信目录（最高优先级），并清旧缓存。

    传 None 等于 clear_cache()，回退到自动探测 / 环境变量。
    返回最终生效目录（探测失败返回 None）。不校验路径存在性，调用方负责。
    """
    global _tdxdir_external, _tdxdir_cache
    if path is None or str(path).strip() == "":
        _tdxdir_external = None
        _tdxdir_cache = None
        return detect_tdx_dir()
    p = Path(str(path).strip())
    _tdxdir_external = p
    _tdxdir_cache = p  # 同时锁定缓存，避免后续重新探测覆盖外部设置
    return p


def detect_tdx_dir() -> Path | None:
    """自动探测通达信目录（找 vipdoc/sh/lday 存在的）。

    优先级：外部 set > 配置文件 > 环境变量 TRADEX_TDX_DIR > _TDX_CANDIDATES。
    配置文件带 mtime 签名缓存：外部改了文件，下次 detect 自动重新解析
    （hub 网关进程免重启热生效的关键机制）。
    """
    global _tdxdir_cache, _cfg_cache
    # 0) 配置文件签名变了 → 目录缓存失效（外部进程改文件 → 本进程下次 detect 生效）
    sig = _config_signature()
    if sig != _cfg_cache:
        _cfg_cache = sig
        _tdxdir_cache = None
    if _tdxdir_cache is not None:
        return _tdxdir_cache
    # 1) 外部运行时设置（最高优先级，set_tdx_dir 已写入 _tdxdir_external）
    #    —— 因 set_tdx_dir 会同时写 _tdxdir_cache，此处正常不该命中；
    #       但若外部模块直接写了 _tdxdir_external（不推荐），仍兜底生效。
    if _tdxdir_external is not None and (_tdxdir_external / "vipdoc" / "sh" / "lday").is_dir():
        _tdxdir_cache = _tdxdir_external
        return _tdxdir_external
    # 2) 配置文件真源（UI 操作意图压过部署期 env 残留；路径无效降级下一层）
    cfg_path = str(load_config().get("path") or "").strip()
    if cfg_path:
        p = Path(cfg_path)
        if (p / "vipdoc" / "sh" / "lday").is_dir():
            _tdxdir_cache = p
            return p
    # 3) 环境变量（外部进程不改代码动态覆盖用）
    env_path = os.environ.get("TRADEX_TDX_DIR", "").strip()
    if env_path:
        p = Path(env_path)
        if (p / "vipdoc" / "sh" / "lday").is_dir():
            _tdxdir_cache = p
            return p
    # 4) 候选清单自动探测
    for cand in _TDX_CANDIDATES:
        p = Path(cand)
        if (p / "vipdoc" / "sh" / "lday").is_dir():
            _tdxdir_cache = p
            return p
    return None


def _market(code: str) -> str:
    """判断市场：sh 沪 / sz 深 / bj 北。"""
    c = str(code).zfill(6)
    if c.startswith(("6", "9", "5")):
        return "sh"
    if c.startswith(("8", "4")):
        return "bj"
    return "sz"


def _find_day_file(code: str, tdxdir: Path | None = None) -> Path | None:
    tdxdir = tdxdir or detect_tdx_dir()
    if tdxdir is None:
        return None
    code = str(code).split(".")[0].split("_")[0].zfill(6)
    market = _market(code)
    # 北交所日线也在 sh 目录下（通达信把北交所并入沪市 lday）
    sub_market = "sh" if market == "bj" else market
    path = tdxdir / "vipdoc" / sub_market / "lday" / f"{sub_market}{code}.day"
    return path if path.exists() else None


def fetch_local_kline(code: str, tdxdir: Path | None = None, **kwargs) -> pd.DataFrame:
    """读通达信本地日线（.day 二进制，离线）。

    Returns columns: date / open / high / low / close / volume / amount
    """
    path = _find_day_file(code, tdxdir)
    if path is None:
        return pd.DataFrame()
    data = path.read_bytes()
    rows = []
    for i in range(0, len(data), 32):
        rec = struct.unpack("<IIIIIfII", data[i:i + 32])
        rows.append({
            "date": str(rec[0]),
            "open": rec[1] / 100.0,
            "high": rec[2] / 100.0,
            "low": rec[3] / 100.0,
            "close": rec[4] / 100.0,
            "amount": rec[5],
            "volume": rec[6],
        })
    return pd.DataFrame(rows)


def get_last_trade_date(code: str, tdxdir: Path | None = None) -> str | None:
    """快速读取日线最后一条记录的日期（只读最后 32 字节，不读全量）。

    用于判断股票是否仍在正常交易：退市股/停牌股/已换代码股的最后交易日
    会明显早于市场最新交易日，据此可过滤掉本地残留的脏数据。
    """
    path = _find_day_file(code, tdxdir)
    if path is None:
        return None
    try:
        data = path.read_bytes()
        if len(data) < 32:
            return None
        rec = struct.unpack("<IIIIIfII", data[-32:])
        return str(rec[0])
    except Exception:  # noqa: BLE001
        return None


def _is_a_share(code: str) -> bool:
    """判断是否为正常 A 股（排除 B股/基金/债券/逆回购/可转债/通达信板块指数）。"""
    return (
        code.startswith(("600", "601", "603", "605", "688"))      # 沪主板 + 科创
        or code.startswith(("000", "001", "002", "003", "300", "301"))  # 深主板 + 创业
        or code.startswith(("43", "83", "87", "920"))  # 北交所（88 开头是通达信板块指数，排除）
    )


def list_local_codes(tdxdir: Path | None = None, markets: tuple = ("sh", "sz")) -> list[str]:
    """列出本地 vipdoc 日线目录下所有正常 A 股代码（纯 6 位）。"""
    tdxdir = tdxdir or detect_tdx_dir()
    if tdxdir is None:
        return []
    codes: list[str] = []
    for m in markets:
        lday = tdxdir / "vipdoc" / m / "lday"
        if not lday.is_dir():
            continue
        for f in lday.glob(f"{m}*.day"):
            code = f.stem[len(m):]  # 去掉 sh/sz 前缀
            if code.isdigit() and len(code) == 6 and _is_a_share(code):
                codes.append(code)
    return sorted(set(codes))


def fetch_local_minute(code: str, period: int = 5, tdxdir: Path | None = None, **kwargs) -> pd.DataFrame:
    """读通达信本地分钟线（.lc5=5分钟 / .lc1=1分钟，离线）。

    分钟线格式与日线不同（date 为 YYMMDD 压缩编码），此处解析 5 分钟线。
    """
    tdxdir = tdxdir or detect_tdx_dir()
    if tdxdir is None:
        # QI-STD-26（工单 17）：本地源不可用（未检出通达信目录）不再折叠空表，
        # 同 tq/tdx_mcp 客户端缺失抛出先例（fetch_local_minute 源态；单票无文件
        # 的数据态空表 :213 保留原样，见台账盘点账）。
        raise RuntimeError("未检测到通达信安装目录（tdx_local 源不可用）")
    code = str(code).split(".")[0].split("_")[0].zfill(6)
    market = _market(code)
    sub_market = "sh" if market == "bj" else market
    subdir = "fzline" if period == 5 else "minline"
    suffix = "lc5" if period == 5 else "lc1"
    path = tdxdir / "vipdoc" / sub_market / subdir / f"{sub_market}{code}.{suffix}"
    if not path.exists():
        return pd.DataFrame()
    data = path.read_bytes()
    rows = []
    for i in range(0, len(data), 32):
        rec = struct.unpack("<HHffffII", data[i:i + 32])
        dt = rec[0]  # YYMMDD 压缩：高16位是年份相关编码
        year = (dt // 2048) + 2004
        month = (dt % 2048) // 100
        day = (dt % 2048) % 100
        tm = rec[1]  # 分钟数
        hh, mm = tm // 60, tm % 60
        rows.append({
            "datetime": f"{year}-{month:02d}-{day:02d} {hh:02d}:{mm:02d}",
            "open": rec[2], "high": rec[3], "low": rec[4], "close": rec[5],
            "amount": rec[6], "volume": rec[7],
        })
    return pd.DataFrame(rows)
