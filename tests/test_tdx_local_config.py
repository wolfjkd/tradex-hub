"""TICKET-01（tdx-config-unify）：tdx_local 配置文件层单测。

覆盖：config 读写（config_path/load_config/save_config）、优先级四层
（外部 set > 配置文件 > env TRADEX_TDX_DIR > 候选清单）、mtime 热生效
（外部改真源文件 → 不清缓存下次 detect 命中新路径，模拟 hub 网关免重启）。
"""
from __future__ import annotations

import json
import os

import pytest
from tradex.data_sources import tdx_local


def _mk_tdx(tmp_path, name: str):
    """造一个最小假通达信目录（vipdoc/sh/lday 存在即可过探测）。"""
    d = tmp_path / name
    (d / "vipdoc" / "sh" / "lday").mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """隔离：真源文件重定向到 tmp、env 清零、模块级缓存清零。"""
    monkeypatch.setenv("TRADEX_TDX_CONFIG", str(tmp_path / "hub" / "data" / "tdx_path.json"))
    monkeypatch.delenv("TRADEX_TDX_DIR", raising=False)
    tdx_local.clear_cache()
    tdx_local._cfg_cache = None
    yield tmp_path
    tdx_local.clear_cache()
    tdx_local._cfg_cache = None


# ── config_path / load_config / save_config ──


class TestConfigPath:
    def test_env_override(self, tmp_path, monkeypatch):
        p = tmp_path / "custom.json"
        monkeypatch.setenv("TRADEX_TDX_CONFIG", str(p))
        assert tdx_local.config_path() == p

    def test_default_is_hub_data_dir(self, monkeypatch):
        monkeypatch.delenv("TRADEX_TDX_CONFIG", raising=False)
        # 与 futures_spread_store 同款定位口径：parents[4] = hub 仓库根
        assert tdx_local.config_path().name == "tdx_path.json"
        assert tdx_local.config_path().parent.name == "data"
        assert "tradex-hub" in str(tdx_local.config_path())


class TestLoadSaveConfig:
    def test_load_missing_file_returns_empty(self, isolated):
        assert tdx_local.load_config() == {"path": ""}

    def test_load_bad_json_returns_empty(self, isolated):
        cp = tdx_local.config_path()
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text("not-json{", encoding="utf-8")
        assert tdx_local.load_config() == {"path": ""}

    def test_save_writes_file_and_hot_refresh(self, isolated):
        d1 = _mk_tdx(isolated, "tdx1")
        cp = tdx_local.save_config(str(d1))
        assert cp == tdx_local.config_path() and cp.exists()
        assert json.loads(cp.read_text(encoding="utf-8"))["path"] == str(d1)
        assert tdx_local.load_config() == {"path": str(d1)}
        # save_config 内部 set_tdx_dir → 同进程立即热刷新
        assert tdx_local.detect_tdx_dir() == d1

    def test_save_empty_clears_back_to_fallback(self, isolated, monkeypatch):
        d1 = _mk_tdx(isolated, "tdx1")
        monkeypatch.setattr(tdx_local, "_TDX_CANDIDATES", [r"C:\nonexistent-tdx-test"])  # 候选不可用
        tdx_local.save_config(str(d1))
        assert tdx_local.detect_tdx_dir() == d1
        tdx_local.save_config("")
        assert json.loads(tdx_local.config_path().read_text(encoding="utf-8"))["path"] == ""
        # 清空后回退（无 env / 候选不可用 → None）
        assert tdx_local.detect_tdx_dir() is None


# ── 优先级四层 ──


class TestPriority:
    def test_external_set_beats_config(self, isolated):
        d1, d2 = _mk_tdx(isolated, "tdx1"), _mk_tdx(isolated, "tdx2")
        tdx_local.save_config(str(d1))
        tdx_local.set_tdx_dir(str(d2))
        assert tdx_local.detect_tdx_dir() == d2
        # clear_cache 清外部 set → 回到配置层
        tdx_local.clear_cache()
        assert tdx_local.detect_tdx_dir() == d1

    def test_config_beats_env(self, isolated):
        d1, d2 = _mk_tdx(isolated, "tdx1"), _mk_tdx(isolated, "tdx2")
        tdx_local.save_config(str(d1))
        os.environ["TRADEX_TDX_DIR"] = str(d2)
        try:
            tdx_local.clear_cache()
            assert tdx_local.detect_tdx_dir() == d1
        finally:
            os.environ.pop("TRADEX_TDX_DIR", None)

    def test_env_beats_candidates(self, isolated, monkeypatch):
        d_env = _mk_tdx(isolated, "tdx_env")
        monkeypatch.setattr(tdx_local, "_TDX_CANDIDATES", [str(_mk_tdx(isolated, "tdx_cand"))])
        monkeypatch.setenv("TRADEX_TDX_DIR", str(d_env))
        assert tdx_local.detect_tdx_dir() == d_env

    def test_invalid_config_path_falls_through_to_env(self, isolated, monkeypatch):
        # 配置指向存在但无 vipdoc 的目录 → 视为无效，降级到 env
        bogus = isolated / "bogus"
        bogus.mkdir()
        tdx_local.save_config(str(bogus))
        d_env = _mk_tdx(isolated, "tdx_env")
        monkeypatch.setenv("TRADEX_TDX_DIR", str(d_env))
        assert tdx_local.detect_tdx_dir() == d_env


# ── mtime 热生效（hub 网关免重启的关键机制）──


class TestMtimeHotReload:
    def test_external_file_edit_hits_next_detect(self, isolated, monkeypatch):
        d_cand, d_new = _mk_tdx(isolated, "tdx_cand"), _mk_tdx(isolated, "tdx_new")
        monkeypatch.setattr(tdx_local, "_TDX_CANDIDATES", [str(d_cand)])
        # 首次 detect 走候选并缓存
        assert tdx_local.detect_tdx_dir() == d_cand
        # 外部进程直接写真源文件（模拟 UI/另一进程改配置），不动任何缓存
        cp = tdx_local.config_path()
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps({"path": str(d_new)}, ensure_ascii=False), encoding="utf-8")
        os.utime(cp, (1e9 + 5, 1e9 + 5))  # 显式改 mtime，绕开文件系统时间粒度
        # 不 clear_cache：下次 detect 自动命中新路径
        assert tdx_local.detect_tdx_dir() == d_new

    def test_external_file_delete_falls_back(self, isolated, monkeypatch):
        d_cand, d_cfg = _mk_tdx(isolated, "tdx_cand"), _mk_tdx(isolated, "tdx_cfg")
        monkeypatch.setattr(tdx_local, "_TDX_CANDIDATES", [str(d_cand)])
        # 外部直写文件（不经 save_config，避免落进外部 set 层）
        cp = tdx_local.config_path()
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps({"path": str(d_cfg)}, ensure_ascii=False), encoding="utf-8")
        assert tdx_local.detect_tdx_dir() == d_cfg
        cp.unlink()
        assert tdx_local.detect_tdx_dir() == d_cand

    def test_same_signature_uses_cache(self, isolated, monkeypatch):
        d_cand = _mk_tdx(isolated, "tdx_cand")
        monkeypatch.setattr(tdx_local, "_TDX_CANDIDATES", [str(d_cand)])
        assert tdx_local.detect_tdx_dir() == d_cand
        sig_before = tdx_local._cfg_cache
        assert tdx_local.detect_tdx_dir() == d_cand
        assert tdx_local._cfg_cache == sig_before  # 签名未变，缓存未被反复失效
