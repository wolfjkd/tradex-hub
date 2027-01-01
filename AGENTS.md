# AGENTS.md — tradex-hub 仓内工作约定（一页导航，背景叙事见 Obsidian）

> 本页只放**硬约定与指针**，不讲原理。项目背景 / 历史裁决 / 交接叙事在
> Obsidian `D:\wolfjkd-OB\wolfjkd\开发计划\项目-tradex-hub\`（交接文档按 NN 编号递增）。

## 环境与命令

- **venv 口径**：pytest 在 `tradex/.venv`（仓库根 `.venv` 无 pytest；`tradex/venv` 不存在）。
- **跑门优先用包装脚本**：`python scripts/run_gate.py`（QI-RETRO-04）——输出落
  `.scratch/gate-<时间戳>.txt`、超时守护（默认 300s）、总结行已出即按日志判定
  退出（挂住 flaky 不干等）、打印总结行与可靠退出码。原始命令保留为底层形态：
  `./tradex/.venv/Scripts/python.exe -m pytest tests tradex/tests -m "not network" -q`
  基线 **1235 passed / 5 skipped / 36 deselected**（2026-11-14，+test_undeclared_imports 挂载 + fund_flow 参数兼容四用例）。
  ⚠️ 基线溯源：对应 commit `32070ff`（v3.9.4 后、qc-20261117 整改前）｜ 基线测试机 **HOME-WOLFJKD**——多机以本机实跑为准（2026-11-18 注记）。
  ⚠️ 偶发「测试全绿但 pytest 进程不退出（CPU 0 挂住）」——某测试泄漏阻塞退出资源（flaky，
  非 tests 内容失败）；总结行以日志为准，超 3 分钟无输出先查日志再判卡死。
  只认「退出码 + 总结行」；跑前确认无遗留 python/pytest 进程（并发 pytest 互污染 `.pytest_cache`）。
- 依赖用 **uv** 管理（`tradex/uv.lock`）；装新依赖 `cd tradex && uv add <pkg>`。

## 硬约定（违反即测试/审计翻车）

1. **依赖双处同步**：`tradex/pyproject.toml` 与 `tradex/requirements.txt` 必须同步加
   （uv add 只动 pyproject+uv.lock，requirements 手动补）——历史硬违规 #1。
2. **计数断言护栏**：注册表/工具/端点计数有测试断言钉着，动注册表（`registry.py`
   `_SOURCE_TABLE`，唯一知识源）或加删工具/端点后同步改
   `tests/test_v3314_fixes.py` / `test_v3315_fixes.py` 的计数与演进注释。
3. **接口删除/改名前先 grep 下游消费仓**：TradeX（`wolfjkd/TradeX`）经 MCP 消费本仓
   工具与 service 函数——批次A 曾误删 `shortline_service.get_history`（TradeX
   `emotion_review` 在调），跨仓调用方在 CI 才炸。删改前查 TradeX 仓引用。
4. **真连网用例必须打 `@pytest.mark.network`**：全量回归 `-m "not network"` 跳过；
   录制 fixture / monkeypatch 优先（参照 `tests/test_index_valuation.py`）。
5. **akshare 调用必须过 `_ak()`**（超时防御统一入口），fetcher 失败必须
   **抛出**由 SmartRouter 记账降级——吞成空表 = 降级链失效（v3.3.15 起约定）。
   **书面豁免（QI-STD-01，2026-11-18 老板拍板①）**：三新全球指数 fetcher
   （`dzh_fetchers` 大智慧365 / `fetch_sina_world_index` 新浪 znb /
   `fetch_global_index_spot` 东财 spot）**未注册进 SmartRouter**（registry 无
   global_index 类型）、TradeX 直连消费——断源时返回诚实空态 `{}` 不抛，
   属设计内例外；一旦注册进 SmartRouter，本豁免即失效，必须改抛出语义
   （见 11 注册门槛）。
6. **哨兵用自定义异常**，禁止消息字符串匹配做控制流（`"空壳" in str(e)` 反例已清）；
   异常链禁止裸 `raise`（要 `raise ... from exc` 保留真因）。
7. **缓存序列化边界**：对象缓存一律走 `cache.get_or_set(key, factory, ttl)`
   （`tradex/utils/cache.py`）；裸 get/set 豁免**收紧为仅限 tools 层 `df_to_json`
   序列化字符串缓存**（2026-11-22 拍板，范围登记 `docs/EXEMPTIONS.md` 表三，
   其余手写 get/set 一律迁移 get_or_set）；
   `None` 不缓存（失败/空值不冻结语义）。
8. **visibility_catalog 手工归组**（`tradex/tools/visibility_catalog.py` 纯数据真源）：
   加 MCP 工具后在此归组，工具计数断言同步。
9. **REST 错误样板**：新端点用 `routes/_helpers.py` 的
   `serve_envelope`（**唯一语义**（2026-11-11 裁决统一）：ValueError→400 /
   其余→502 / HTTPException 穿透）+ `validate_symbol`；不要新定义本地错误转换 helper。
10. **collect_snapshot 契约**：shortline 四池快照经 `_serve`/`_build_envelope`
    统一信封出（含 compliance/cache 段）；`shortline.history` 例外无此两段（纯落库读）。
11. **数据源注册**：改 `registry.py` 的 `_SOURCE_TABLE` 五元组表（历史裁决注释随行内联），
    不要在 `_do_register` 加散装 register；死源/复活裁决记 Obsidian 交接。
    **注册门槛（2026-11-18 拍板②）**：新 fetcher 注册进 SmartRouter 前**必须过
    空态语义检查**——把断源/错码/无数据一律折叠为静默 `{}`/空表的形态先统一为
    抛出语义（或明确豁免并书面化，见 rule 5），防止降级链静默失效。

## 工具与文档指针

- **设计内豁免唯一清单**：`docs/EXEMPTIONS.md`（mcp_serve 手写出口 / rule 5 空态 / rule 7 裸缓存三张表；改豁免先改那里并经老板确认，出口形态有门机械核验）。
- MCP 工具清单：`docs/MCP_TOOLS.md`（发版时重生成，头部版本戳要随版本走）。
- 版本管理：SemVer；发版 SOP 见真源 `2-独立规则/版本管理规则.md`（软件项目 6 处同步）。
- CHANGELOG 措辞必须对照 git log 史实（v3.9.1「零代码」失实教训）；
  `scripts/check_changelog_claims.py` 可机械核验（发版前跑）。
- 确定性检查脚本（**挂载 = 全量回归门内自动核验**（2026-11-11 裁决③，tests/test_guard_checks.py
  跑 main() 断言）+ CLI 手动用法保留；无 GitHub Actions）：
  `scripts/check_dep_sync.py`（依赖双处）、
  `scripts/check_undeclared_imports.py`（import×声明比对，传递依赖侥幸防线，白名单=设计内可选依赖）、
  `scripts/check_pyflakes.py`（pyflakes 全仓零告警：F821 未定义名 + F401 未用 import + F841 未用局部变量，NameError 级与卫生类双重防线；F401/F841 支持 `# noqa` 书面豁免，2026-11-30 #63 扩门）、
  `scripts/check_exit_shapes.py`（MCP 出口形态 AST 枚举 × EXEMPTIONS.md 表一比对，`--list` 全量三列清单）、
  `scripts/check_akshare_names.py`（akshare 已改名旧名零引用 + `_POOL_AK_FUNCS` 等动态名字表 hasattr，DEP-AKSHARE-121 T4；旧名→新名→版本唯一维护点 RENAMED 表）、
  `scripts/probe_akshare_surface.py`（akshare 21 新名 hasattr + 关键接口真实取值网络探针，**手动 CLI**，不挂门（真连网））、
  `scripts/check_readme_counts.py`（README 计数 vs 实跑）、
  `scripts/check_changelog_claims.py`（CHANGELOG 措辞 vs git log，`--selftest` 自证）；
  `scripts/check_mcp_venv.py`（WorkBuddy 托管 venv 自检，**手动 CLI**（依赖本机 WorkBuddy 环境，不挂门）：
  pyvenv.cfg / 关键依赖 / tradex 版本与 editable 指向；升级后四步「自检 → 补包 → 重启 MCP → `--probe-http` 网关探针」见脚本 docstring）；
  REST 端点计数在 `tests/test_rest_count.py` 断言（改端点四处一体：断言/README badge/正文/CHANGELOG）。
