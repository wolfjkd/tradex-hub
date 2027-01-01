# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/lang/zh-CN/).

---

## [3.13.0] - 2027-01-01（akshare 1.20.21→1.21.6 升级：21 接口改名适配 + 腾讯口径归一为手 + 旧名护栏挂门）

### Changed（DEP-AKSHARE-121 T1/T2 · 依赖下界提升与接口改名适配，2027-01-01）
- **akshare 1.20.21→1.21.6**（依赖下界提升，对外部用户属破坏性变更 → MINOR 3.13.0，老板 2027-01-01 拍板）：
  `tradex/pyproject.toml` / `tradex/requirements.txt` / `tradex/uv.lock` 三处声明与锁定同步为 `akshare>=1.21.6,<1.22`
  （commit `88793fe`，锁文件仅 akshare 及其传递依赖变化）；`requires-python` 由 `>=3.11` 提升为 `>=3.11.5`
  （akshare 1.21.6 元数据要求，不改则 `uv lock` 不可解）；双环境落地（dev `tradex/.venv` + WorkBuddy 网关 venv 均
  1.21.6，网关 `pip check` 无损坏依赖、pandas 未跨大版本）；TradeX 跨仓连带 re-lock 至 1.21.6（TradeX commit `0eaf116`）
- **21 个 akshare 接口改名适配**（上游 1.20.41–46 集中改名，1.21.6 下旧名调用即 `AttributeError`，且 1.20.55 起
  旧名不自动转发）：26 处调用点 / 20 个函数 / 5 个源文件（`akshare_fetchers.py` / `akshare_backup.py` /
  `akshare_pools.py` / `astock_signals/convertible_bond.py` / `astock_signals/indicators.py`）+ 10 个测试 mock 文件
  同步（commit `43618eb`）；TradeX 仓 `etf_scan_baseline.py` 1 处旧名（`tool_trade_date_hist_sina` →
  `calendar_trade_date_hist_sina`）同批适配；动态名字表 `_POOL_AK_FUNCS` 等 8 个名字 1.21.6 下 `hasattr` 全真；
  全仓旧名零引用由静态护栏机械保证（见 Added）

### Changed（DEP-AKSHARE-121 T3 · akshare 1.21.6 语义 / 口径 / 默认日期适配）
- **口径统一为「手」（腾讯日 K 备源）**：akshare 1.21.6 将腾讯日 K 的 volume 统一为「股」（1.20.21 为手），
  本仓下游口径（push2his 主源 / 东财 `index_zh_daily_em` / `stock_zh_a_hist_em` 的成交量）为「手」，故两处备源反向归一：
  - `fetch_index_daily_amount`（`index_daily_amount` 源 akshare）：腾讯备源 `index_zh_daily_tx` 1.21.6 起为 8 列
    （`volume`=股 / `turnover`=小数 / `amount`=元），按列语义解析，`volume` 统一 `/100` → 手；`amount` 保留「元」并逐行标
    `_amount_source="tx"`（不再依赖新浪实时回填）；分支不再用「有无 volume 列」猜源；字段不足时上游抛
    `DataParsingError`（1.21.6 新增）不再被吞，直接抛出交 SmartRouter 记失败降级。
    **本仓口径为「手」，与上游「统一为股」方向相反，请勿改回 ×100。**
  - `astock_signals.indicators._load_ohlcv_akshare`：腾讯备源 `stock_zh_a_hist_tx` 的 `Volume` 统一 `/100` → 手
    （东财主源 `stock_zh_a_hist_em`「成交量」口径为手；T3 期间东财 push2 限流未直采，以 1.20.21 基线（手值 ×100=1.21.6 股值）
    与 eltdx 独立源交叉核对一致；全部代码同一公式，含科创板 sh688/sh689）。
- **`stock_notice_report` 默认公告窗口变化（行为变化）**：我方不传 `date`，akshare 1.21.6 上游默认日期由 `20220511`
  刷新为 `20261113` → `news_data(endpoint="stock_notice_report")` 默认调用返回近端公告（实测 1582 行、公告日期均为
  2026-11-13），不再是 2022-05-11 历史日；`symbol` 仍按上游语义作为「报告类型」透传，语义未改。
- **legu 主源未转正（实测受阻记录）**：`stock_market_activity_legu` 在 akshare 1.21.6 匿名调用被乐咕 WAF 拦截
  （普通请求返回 `/human-challenge` 滑块验证页、解析报 `AttributeError: 'NoneType' object has no attribute 'get_text'`；
  带完整浏览器头则跳转 `/login`，页面需登录），**未能复现「12 行 item/value」**，故 legu 主源不转为「已实测可用」；
  `index_news_sentiment` 注册条目与 prio 维持不变（legu_activity prio=1 / ths_distribution prio=100），
  真实链路自动降级到备源 `ths_distribution` 取数成功（11 行）；仅更新 registry 注释与
  `fetch_market_sentiment_legu` docstring 叙述，注册条目 / prio / 计数不变。

### Fixed
- **`bond_china_yield` 显式空串参数（既存隐患，与 akshare 升级无关）**：`fetch_macro_data(endpoint="bond_yield")`
  此前显式传 `start_date=""` / `end_date=""`，akshare 会把空串切成 `"--"` 打给 chinabond → 1.20.21 实测抛
  `ValueError: No tables found`（1.21.6 下同样失败）。改为不传参吃上游默认窗口（1.21.6 默认 `20251123`–`20261113`），
  实测返回 726 行非空（日期 2025-11-24 ~ 2026-11-13）。
- **雪球热榜仍不可用（上游收益项，升级不解决）**：`stock_hot_deal_xq` / `stock_hot_follow_xq` / `stock_hot_tweet_xq`
  在 1.20.21 与 1.21.6 实测均 `NetworkError`（akshare `stock_hot_xq.py` 请求雪球热榜端点返回非 JSON），
  升级不解决，本单不修、仅留档。

### Added（DEP-AKSHARE-121 T4 · 旧名静态护栏挂门 + 网络探针固化，2027-01-01）
- **`scripts/check_akshare_names.py`（挂全量门）**：扫 `tradex/src` + `tests` + `tradex/tests` + `scripts`，
  命中 21 个旧名即 FAIL（清单三列可维护：旧名 → 新名 → 改名版本，下次上游改名只补行）；`news_cctv` 按上下文
  白名单（公共 endpoint 键与 docstring 枚举不误报，只拦属性访问 / import / getattr 形态）；动态名字表
  （`_POOL_AK_FUNCS` 等）8 个名字在当前安装的 akshare 下 `hasattr` 校验。由 `tests/test_guard_checks.py` 挂载
  （与 `check_dep_sync` / `check_undeclared_imports` / `check_pyflakes` 同口径，CLI 保留）
- **`scripts/probe_akshare_surface.py`（仅 CLI，不挂门）**：21 个新名 `hasattr` + 关键接口真实取值抽样
  （公告窗口 / 指数 volume 口径 / 交易日历覆盖 / legu 可用性）；真连网探针不进全量回归，避免门不稳定
- 全量门随本单演进：T1 基线 **1973 passed** → T3 新增 8 例语义单测（`tests/test_akshare_1216_semantics.py`）
  → **1981 passed** → T4 挂门 `test_akshare_names` → **1982 passed**（8 skipped / 43 deselected 全程零漂移）

---

## [3.12.0] - 2026-12-31（KPL 市场情绪三面板 + 竞价榜鉴权与权限位诊断 + eltdx 3.4.3 升级）

### Changed（DEP-ELTDX-343 eltdx 升级，2026-12-31）
- **eltdx 3.3.7→3.4.3**（依赖下界提升，对外部用户属破坏性变更 → MINOR 3.12.0，老板 2026-12-31 拍板）：`tradex/pyproject.toml` / `tradex/requirements.txt` / `tradex/uv.lock` 声明与锁定同步（commit `88fa6a7`，锁文件仅 eltdx 变化）；双环境精确安装 `eltdx==3.4.3`（dev `tradex/.venv` + WorkBuddy 网关 venv），akshare 保持 1.20.21 未被连带升级；33 调用路径签名与 3.3.7 逐字一致（无业务代码适配），真实调用结构仅新增 `QuoteSnapshot.quote_time` 与分时点 `volume_raw` 两字段；双版本取值对照 49 项全部 PASS（同交易日竞价 162 点 / 分时 240 点 / 逐笔前 5 笔逐值一致）；三链路真实回归通过（郑州节点 `182.118.8.4:7709` / 逐笔 `trades.today`+`trades.history` / 集合竞价 `auctions.series`+`helpers.auction_data` / `quotes.refresh` 常驻流 / hub `fetch_historical_kline` 指数与个股口径）；3.4.x 命中修复点复验通过（3.3.8 / 3.4.0 短线统计重复行去重与冲突隔离、3.4.3 多页 K 线断线换源重拉）；全量门零漂移（升级前基线 1973 passed / 8 skipped / 43 deselected → 升级后逐项一致、0 failed）；确定性检查 `check_dep_sync.py` / `check_undeclared_imports.py` / `check_pyflakes.py` 全绿；网关重启加载 3.4.3（`/health` tools=127 与基线一致，REST `quote` / `kline` 探针 `code=0` `source=eltdx`，`check_mcp_venv.py --probe-http` PASS）。tag / Release 未执行，待老板授权
- **行为变化（指数 K 线成交量 ×100）**：指数代码（`sh000001` / `sh000300` / `sz399001` / `sh000016` 等）K 线「成交量」列为**旧值 ×100**——上游 3.4.2 修正单位，旧值偏小 100 倍（如 `sh000001` 2026-12-31 日线 4,492,024.96 → 449,202,496）；开高低收与成交额不变；**个股 / ETF 全字段不变**。全仓无「指数成交量 ×100」手动补偿代码

### Added（KPL 市场情绪页三面板 + 情绪序列，2026-12-03）
- **7 个新数据源类型 + 7 个新 MCP 工具**（工具数 **195→202**，类型 118→125，注册 163→170），对应开盘啦 App「市场情绪」页老板截图的三块面板：
  - `kpl_market_capacity` / `get_kpl_market_capacity` — **市场量能**：实际量能（万元→亿）、**预测量能**（`ycln`/`yclnstr`，服务端直出，非客户端算）、昨同刻/昨全天/前日全天、分时 `trends` 每点带当刻预测。`Type` 支持沪深/上证/创业板/北证/沪深京/科创板六档
  - `kpl_market_breadth` / `get_kpl_market_breadth` — **涨跌统计**：11 档分布（涨停/>10%/10~7%/7~3%/3~0%/平/0~3%/3~7%/7~10%/10%</跌停）、实际涨跌停（过滤 ST）、ST 涨跌停单列、涨跌家数、人气短语
  - `kpl_limit_up_perf` / `get_kpl_limit_up_perf` — **涨停表现**：涨停板/封板率/跌停板 今日·昨日、天梯（一~高度板）、连板晋级率、今日破板率、昨日涨停/连板/破板今表现
  - `kpl_sentiment_history` / `get_kpl_sentiment_history` — 综合强度/涨停家数/连板高度/跌停家数历史序列
  - `kpl_break_rate_history` / `get_kpl_break_rate_history` — 破板率 + 破板家数历史序列
  - `kpl_money_effect` / `get_kpl_money_effect` — 赚钱效应（成功率/盈利率）
  - `kpl_broken_board` / `get_kpl_broken_board` — 破板（炸板）个股明细，即「涨停表现」面板破板率的逐票下钻
- **`docs/KPL_API_MAP.md`**：三面板→接口映射（含截图实值逐字段对账）+ 八仓库盘点 + 未接入接口及理由，作为接 KPL 的唯一查表口径
- 口径纯函数化（可单测）：`wan_to_yi`（万元→亿，锚点 104557071→10455.71 亿）、`parse_yi_str`、`breadth_buckets`（11 档聚合，锚点 78/19/40/552/3435/158/1130/148/15/1/0）、`seal_rate`（封板率 = 100 − 破板率，交叉验证 74.56%/63.11% 对得上 `HisDaBanHeadInfo.tFengBan/lFengBan`）
- 三条上游硬事实写入代码注释与文档：①历史域查当日恒 `errcode=1020`（数据未发布，非源故障）；②盘中 `ZhangTingExpression`/`DaBanHeadInfo` 回 `longhuvip.com` 反爬占位串（App 走 socket）——但**天梯不受此限**，它有独立接口 `DailyLimitIndex` 盘中直返 `[62,10,1,0,2]`；③日期参数名两族不统一（量能族 `Date=YYYYMMDD`，涨跌统计/涨停表现族 `Day=YYYY-MM-DD`）
- **结论修正记录**：首版曾据「`ZhangTingExpression` 盘中返回占位串」推断「天梯盘中只能走 socket」，属结论过宽；由 `ken196502/kaipanla` 的 `DailyLimitIndex` 调用点反查后实测纠正，同时补出 `DailyLimitPerformance2` 破板股下钻
- 新增 24 个单测（纯函数口径 + 录制应答结构契约 + 「今昨封板率不得同值」回归锁 + 天梯两源交叉校验 + 破板字段映射）；README/`docs/MCP_TOOLS.md`/计数断言四处一体同步

### Known issue（竞价榜的账号通道差异，2026-12-03）
- **自有账号在 App 内可见竞价榜，但同一接口经 HTTP 对该账号恒返回空**：三种域名（apphwhq / apphq / apphwshhq）× 三页分页（Index 0/60/120）× 五种客户端版本 × 换设备，自有账号一律 0 行，社区账号一律 60/60/46 行。**分页合计 156，与官方 App「竞价 156」完全吻合** —— 数据源与接口均无误，差异只在账号被服务端识别的通道
- 已排除：凭据错误（登录成功、Token 有效）、版本差异、设备差异、参数组合（`Type` 0–7、`PidType` 0–5）、请求方法（GET/POST）、`DeviceToken`/`ClientID` 补参、**User-Agent**（App 6.4/6.3 安卓 OkHttp、5.23 iOS Alamofire、旧 Dalvik 四者结果一致）。附带发现：换成**浏览器 UA** 时连社区账号也返回 0 行 —— UA 是服务端的一道独立判断，但与账号差异无关
- 结论修正：先前判为"账号权益未覆盖"，经老板提供 App 截图（同一账号、同样数字）证伪 —— **App 内可见即账号有权限，问题是 HTTP 通道对非 App 客户端不下发**，需抓一次真实客户端请求才能定位
- **决定性突破（同日第二轮，权限位 `status`）**：应答里的 `status` 字段是本接口的**账号权限位**。同一请求、同一时刻，社区账号 `status=1` + 60 行，自有账号 `status=0` + 0 行，实时与历史（12-02/12-01）三处一致、可稳定复现
- **`UserID` 与 `Token` 必须配对**：交叉实验四格（借来ID+借来Token=60行/`status=1`；借来ID+自有Token=0行/`status=0`；自有ID+借来Token=0行/`status=0`；自有ID+自有Token=0行/`status=0`）证明服务端做会话配对校验，**权限位挂在账号记录上，不在 Token 上**
- 同日排除的四条假设：①登录响应藏设备令牌 —— `LoginDo` 全 45 字段已打印，无 `DeviceToken`/`Sign`/`Secret`，14 个非空字段逐个追加到请求均无变化；②请求头鉴权走另一套判定 —— `Token`/`UserID`、小写、`X-` 前缀、`Authorization: Bearer`、query+头双份五种形态全部 `status=0`；③`DeviceID` 绑定 —— 不带/带登录时值/带随机值三种均 0 行（两个账号同结论）；④付费权益可对比 —— `GetUserInfo` 只回 `Name`/`Phone`/`IconUrl` 等基础字段，不含权益位，无从对照
- 因此当前判断：**自有账号在 `MorningBiddingList` 这个 HTTP 接口上没有权限位**，App 内可见说明 App 走的是另一条通道（同机抓包只见一条到 `getsockip.longhuvip.com:443` 的 CONNECT 隧道，且状态 `Aborted`、证书为真实 DigiCert 证书 —— 即 TLS 未被解密，未能取得明文请求）。定位该通道需先解决证书校验
- **方案定型（2026-12-03 老板决定：不再为打通自有账号通道投入）**：竞价榜**长期沿用社区账号凭据**（`KPL_BIDDING_TOKEN`/`KPL_BIDDING_USER_ID`），其余 KPL 接口继续走主账号 `241029`。`.env` 已按此分流，看板实时 60 行、情绪读数正常
- 该凭据**没有密码，无法自动续期**，是这条方案的唯一长期风险：失效后竞价榜回到静默空表（与"当天无数据"同形）。缓解手段为 `scripts/check_kpl_credential.py`——它打印 `status`，可区分「无权限位」与「有权限但无数据」；前端卡片空态文案同步补上"数据源凭据已失效"这一可能，不再单方面归因为"非交易日"

### Added（KPL 自有账号登录，2026-12-03）
- **`data_sources/kpl_auth.py`**：账号密码登录换取 `UserID`/`Token`（`applhb.longhuvip.com` + `c=Login2 a=LoginDo`，`Phone`/`Password` RSA 密文，`EncryptType=RSA`）。RSA 为 PKCS#1 v1.5 + 76 字符折行 Base64（与 App 报文一致），纯 Python modexp 实现，不引入 `cryptography`
- **`scripts/kpl_login.py`**：`--write-env` 把登录结果写回 `.env`（有则替换、无则追加，不动其它行）；默认掩码 Token，`--show-token` 才明文
- `config.py` 新增 `KPL_PHONE` / `KPL_PASSWORD`（仅本机 `.env`，已 gitignore；不落日志、不进仓库）
- 实测：自有账号登录成功，`UserID=241029`、昵称 `wolfjkd`、Token 32 位、`EndTime` → **有效期至 2027-01-06 14:29（约 34 天）**。这同时校正了社区"约 2 个月"的传闻

### Added（KPL 凭据自检脚本，2026-12-03）
- **`scripts/check_kpl_credential.py`**：判定 KPL 竞价榜凭据是否还有效。背景是上游对错误凭据**不做区分**——2026-12-03 实测五种形态（伪造 Token / 错 UserID / 只给 Token / 只给 UserID / 全缺）一律 `200 + errcode=0 + info=[]`，与"当天没有数据"完全同形，卡片长期空白时无法从日志区分。脚本改为看"最近数个工作日里有没有任何一天取到数据"，有即有效、全无即失效，退出码 0/1 可直接进 CI 或定时任务
- 实测：真实凭据 `--days 6` → 12-02 命中 60 行、退出码 0；伪造 Token → 三个工作日全空、退出码 1
- 注意：历史接口不接受当日日期（传今天回 `errcode=1020`），故窗口从「昨天」起算

### Fixed（KPL 竞价榜静默空表，2026-12-03）
- **`fetch_kpl_bidding` 补鉴权，修复"竞价榜恒为空"**：开盘啦 `MorningBiddingList`（实时 `HomeDingPan` / 历史 `HisHomeDingPan`）强制校验 `Token`+`UserID`，**缺失时上游仍回 `errcode=0`、`info=[]`**，与"非交易日无数据"无法从响应区分。2026-12-03 竞价时段实测：无鉴权时实时 `PidType=0..5` × `Type=1..5` 全空、历史 4 个交易日全空；补鉴权后实时 60 行、历史 60 行。此前情绪/涨停/板块接口均免鉴权，故其它 KPL 卡一直正常，掩盖了本接口的差异
- 新增 `KplBusinessError` 分支：凭据未配置时**显式抛业务异常**（`smart_router` 按类名含 `Business` 归为 business 失败，不计连败/拉黑），不再返回能骗过调用方的空表
- 凭据走 `KPL_TOKEN`/`KPL_USER_ID`（`config.py` 新增两项 + `.env`），**不硬编码**：本仓为 public，且 Token 系账号登录态、会过期；过期后表现与未配置相同（静默空），需换新值
- 纠正文档口径：**"竞价历史保留期极短"不成立**——实测 2026-12-03 可查 12-02、12-01（各 60 行），更早的 11-28 为空系非交易日；模块 docstring 与 `fetch_kpl_bidding` 说明同步改正

### Changed（竞价榜权限位可诊断，2026-12-03）
- **新增 `fetch_kpl_bidding_payload(date, user_id, token)`**：返回上游原始应答（保留 `status` 权限位与 `errcode`）。`fetch_kpl_bidding` 只回 DataFrame，会把这一位丢掉，导致"账号无权限"与"当天没数据"无法区分。显式传 `user_id`/`token` 时绕开 `_bidding_auth()`，便于逐账号探测；留空仍走覆盖项回落逻辑，行为不变
- **`scripts/check_kpl_credential.py` 升级为凭据 + 权限位双检**：对每一对已配置凭据逐日打印 `status` 与行数，给出四类判定（有权限且有数据 / 有权限位但无数据 / 无权限位 / 无法判定），并明确"实际生效的是哪一对"。退出码以实际生效凭据为准
- 实测：`--days 6` → 主账号四个工作日 `status` 恒 0（无权限位）、覆盖项 12-02 命中 60 行（`status=1`），汇总提示"主账号无权限位，竞价榜靠覆盖项兜底"

### Test
- `tests/test_kpl_fetchers.py`：新增「原始应答保留 `status`」「显式凭据不读覆盖项」两例；KPL 相关 `-m "not network"` 38 passed
- `tests/test_kpl_tools.py`：`test_bidding_empty_history_ok` 由真网络改为打桩（CI 无 `.env` 必失败），语义收敛为「有凭据 + 上游回空 → 200+[]」；新增 `test_bidding_missing_credentials_not_silent`——缺凭据不得回 200+[]，否则等于把配置问题伪装成"竞价无数据"
- 本地：`pytest tests/test_kpl_fetchers.py tests/test_kpl_tools.py -m "not network"` 34 passed；`-m network -k "bidding or sentiment"` 2 passed
- 文档口径同步改正：`tools/kpl.py`（MCP 工具描述）、`api/routes/kpl.py`、`service/kpl_service.py`、`README.md` 四处"保留期极短/次日查不到"改为鉴权说明

### Fixed（期指数据，2026-12-06，qc-20261205）
- **期指交割日遇休市日顺延**（`f56a56f`）：`next_delivery_date` 经 `_CN_MARKET_HOLIDAYS + _roll_to_trading_day` 顺延到下一交易日，修正 2024/2026 三处把休市日当交割日导致剩余天数 / 年化偏小；新增 `fut_minute_points` / `idx_minute_points` 公开门面（看板 shim 不再越过接口直达私有名）
- **价差腿级原料不落未定稿当日**（`6de5624`）：`append_leg_bars` 先过 `_drop_unsettled_today`（与价差 bar 同一道闸门），盘中不落当日腿、16:00 定稿后照常落库——修盘中打开期指页触发同步把半程 OHLC 永久钉死在 append-only `spread_leg_daily`（`INSERT OR IGNORE` 无法覆盖）的问题


---

## [3.11.0] - 2026-12-01（eltdx 3.3.7 依赖升级 + 质量卫生批 + FUTBASIS 期指升贴水下沉）

### Changed（FUTB-08 文档四件套收口，2026-12-01）
- CHANGELOG `[Unreleased]` 补 FUTB-00/02/03/04/07 五块条目（措辞对照 git log，`check_changelog_claims` 29 段绿）；MCP_TOOLS / README / EXEMPTIONS / visibility docstring 计数对账全绿（MCP 195 / REST 90）；全量门 1799P/5S/42D 与 FUTB-07 基线零漂移。收口交接：Obsidian `项目-tradex-hub/交接文档/66 号`

### Changed（DEP-ELTDX-337 eltdx 升级，2026-11-30）
- **akshare 依赖声明补上限 `<1.20.41`**（安装版本仍冻结 1.20.21，升级 akshare 另案）：2026-11-30 审计发现 1.20.41-46 集中改名 273 个接口、21 个命中本项目调用面（`stock_zh_index_daily_tx`→`index_zh_daily_tx` 且 amount 语义从成交量(手)改成交额(元)，`stock_zh_a_hist_tx` 深市 volume 手改股）——原声明 `>=1.20.21` 无上限，新环境 `pip install` 会拉到 1.20.7x 当场炸 21 处；补窗口上限封死该路径
- **eltdx 3.3.2→3.3.7**（依赖下界提升，对外部用户属破坏性变更 → MINOR 3.11.0，老板 2026-11-30 裁决）：双环境落地（dev `tradex/.venv` + WorkBuddy 网关 venv，`pip install eltdx==3.3.7` 精确版本）；33 调用路径静态审计 32 存在且签名逐字一致（`transport.push_snapshot` 两版同缺，既存缺陷）；三链路真实回归 13/13（郑州节点 / 逐笔 / 竞价 176 点与审计基线一致）；3.3.7 两修复命中复验通过（`minutes.history` 指定日期不串日 / F10 名称乱码消除）；全量门零漂移（1567 passed / 5 skipped / 36 deselected 与升级前逐字一致）；akshare 冻结 1.20.21 不变（eltdx 运行时零依赖，结构上无连带升级）。tag/Release 未执行，待老板授权

### Changed（质量卫生批 #63 / #64，2026-11-30）
- **F401/F841 全仓清零**（#63）：202 处未用 import + 16 处未用局部变量清理（分 tools / data_sources / service+api / tests / legacy 五批独立 commit，单批可回滚，运行时行为零变化）；`scripts/check_pyflakes.py` 扩为 **F821 + F401/F841 三合门**（F401/F841 支持 `# noqa` 书面豁免，兼容 re-export 与故意副作用 import 不裸放过），AGENTS.md / pyproject 口径同步；附带修正 kpl 实时情绪测试的过期快照断言（原钉 2026-11-06 `==32`，实时读数必随交易日漂移，改结构与数量合法性断言）
- **QI-ARCH-22 `_code6` / `_prefixed_code` 同义收敛**（#64）：删除 `akshare_backup` 两份私有副本，统一改指 `utils/symbol.normalize_code_bare` / `normalize_code_with_prefix`（公共家单点，220 样本等价性零差异）；原 `akshare_fetchers` 兼容 re-export 同步下架，调用方全量改指；行为锁定测试 3→14 例（补 sh/sz/bj 前缀映射、ETF/可转债/北交所特例、大小写与已带前缀形态）

### Changed（FUTBASIS FUTB-00 缓存层新原语，2026-11-30）
- **缓存内存层新增 `get_stale`「过期旧值可读」旁路读**（commit 858cf87）：`TTLCache.get` 不再在过期时删除条目（保留上次有效值供旁路读，回收交 `cleanup()` 与 LRU 淘汰）；`get_stale` 条目过期也能读到上次有效值，不提升 LRU 顺序、不计 hit/miss；`get` / `get_or_set` / `invalidate` / `size` 对外语义全部不变；文件层不提供 stale 语义（本批 TTL 均 ≤60s）。新增单测 14 例。为 FUTB-03「过期先返旧值 + 后台刷新」提供唯一合法落点（D4：缓存走新原语、不走书面豁免）

### Added（FUTBASIS FUTB-01 期指升贴水下沉 hub，2026-11-30）
- **新 MCP 工具 `get_index_futures_basis(view="snapshot")`**（mcp_serve 出口，194→195）：一次返回 IF/IH/IC/IM 四品种主力连续的期货价、现货指数价、基差、升贴水率、年化与剩余天数；此前 hub 只有 `get_futures_news`（新闻），盘后复盘的「期指升贴水」长期标暂缺
- **7727 扩展行情取数层 `data_sources/cffex_fetchers.py`**：与 7709 客户端完全独立的模块级单例 + 独立互斥锁（单连接共享、协议帧不允许交错）——探活选单主机、`timeout=3s` 硬超时、判死 10s 窗口、失败重建重试 2 次；不注册 SmartRouter，失败一律返回 `None`（缺品种语义）
- **口径层 `service/index_futures_service.py`**：8 个纯函数与看板 `tradex_app/modules/futures_basis.py` 逐字等价（交割日 / 年化 / 基差 / 分位 / 序列对齐 / 状态 / 操作 / 合约类型），四品种映射与 `CFFEX_MARKET=47`（看板自定常量）随常量迁移
- 新增测试 53 例：8 个纯函数含三处边界（现货 ≤0 返回 (0,0)、交割日当天按 1 天防除零、样本 <20 分位返回 50）、7727 单例/互斥/判死/重试、2026-11-30 收盘黄金样本离线 fixture（容差 0.01）、MCP 注册轨与 view 校验、四品种真连（network 标）

### Added（FUTBASIS FUTB-05 REST 端点，2026-11-30）
- **新 REST 端点 `GET /api/v1/futures/basis?view=snapshot|trend|chain|intraday`**（serve_envelope 唯一口径），REST 89→90：hub 的 HTTP 入口也能取期指升贴水，7727 链路可直接 curl 调试
- **双入口同源（D2）**：视图枚举与派发收进 `service/index_futures_service`（`SUPPORTED_VIEWS` / `build_view`），MCP 工具与 REST 端点调的是同一个函数；REST 层只做「参数 → 派发 → 信封」，不组装、不二次取数、不另加缓存层，`data` 段与 MCP 返回体逐字段一致。分层上 routes 只依赖 service（不 import tools，避免把 `mcp.server.fastmcp` 拖进 API 层）
- **端点粒度取单路径聚合**，未照抄看板 `/api/futures/{basis,trend,chain,intraday}` 四路径：D2 验收是 REST +1（89→90），看板四路径属前端契约、由 FUTB-06 的 re-export shim 继续持有，hub 再拆一套等价路径只会多出第二处契约漂移面
- 错误语义沿硬约定 9：非法 view → 400 + 40001（ValueError 分支）/ service 其余异常 → 502 + 50001；chain 未知品种仍走 200 信封 `{ok: false, reason}`（看板 REST 契约，不在 REST 层改写成 400）
- 新增测试 16 例：四视图各命中一次对应 service 入口、MCP/REST 双入口同派发、days/product 透传与归一、400/502 错误码、chain 200 契约，以及单路径 + 只依赖 service + 无本地错误 helper + 无缓存层四道结构锁（AST 断言，不咬源码措辞）

### Added（FUTBASIS FUTB-02/03/04 视图补齐与缓存语义，2026-11-30）
- **`get_index_futures_basis` 补齐 `trend` / `chain` / `intraday` 三视图**（commits 2d2323c、ee13156）：trend = 多日日终基差率序列 + 窗口内年化与分位（days=20/60）；chain = 单品种全挂牌合约明细（rank 为上市以来全史分位，与 trend 窗口分位口径不同，docstring 标注不可互比）；intraday = 当日期货×指数分钟线按 HHMM 对齐的分时基差率（只取两侧交集，缺分钟不补齐不插值；非交易时段空序列是合法答案）。工具计数不变（单工具 195）
- **7727 取数层补齐期货日 K / 分钟线**（`fetch_futures_daily_points` / `fetch_futures_minute_points`，同一单例与互斥锁），指数侧复用既有 `eltdx_fetchers`
- **期指缓存改「过期先返旧值 + 单飞后台刷新」+ 网关启动预热**（commit 3bb0f6f）：`utils/stale_cache.py` 三档 TTL（完整 60s / 残缺 15s / 空 5s）经 `get_or_set` 动态落缓存回调表达（不手写 get/set）；同一 key 并发只触发一个后台刷新线程，刷新失败不覆盖旧值；无旧值时请求线程最多等 5s 超时返空态并继续后台拉取；`utils/warmup.py` 随 lifespan 预热快照（pytest / `TRADEX_WARMUP=0` 可跳过）——看板 2026-11-27「30 秒超时」修复成果同源下沉（D4 落地票）
- 新增测试：views 37 离线 + 2 真连（network 标）、cache 33 离线（上游挂 10s 请求线程 100ms 内返回、并发 10 请求只触发 1 次取数）、intraday 24 离线 + 1 真连（network 标）

### Added（FUTBASIS FUTB-07 双端一致性回归与黄金样本，2026-12-01）
- **`scripts/check_futures_parity.py`**：一条命令的双端回归——自起 :8021 冒烟口（跑完必停），hub 侧走真实入口 `service.build_view`（不经看板 shim，杜绝自证循环）、看板侧打 REST 四端点，剥 `cache_hit` 与 trend `products[]` 后**三类判**（键集合 / 类型 / 数值，容差 0.01）；intraday 按返回体 `source` 运行时自动分流（看板 DB 采样行是「写入时刻实时快照」，与 hub 分钟线收盘非同一测量 → 采样档改结构严比 + 数量级护栏，其余端点 0.01 严比）
- **黄金样本永久 fixture `tests/fixtures/futures_basis_golden_20261130.json`**：64 号 §1.4 人工录入 + 双端端点记录三源交叉；只用于离线 fixture（跨日必红已在 `meta` 与用例 docstring 双重声明）；`tests/test_futures_basis_regression.py` 12 例从记录序列**独立重算**分位 / 年化 / 基差率，锁口径不锁快照文本
- 新增测试 41 例（40 离线 + 1 network 端到端）；两轮真连实跑零差异（2026-11-30 收盘后 8 样本 2238 字段 / 2026-12-01 盘前 804 字段）；全量门 **1799 passed / 5 skipped / 42 deselected**

### Added（运维自检 #65，2026-11-30）
- **`scripts/check_mcp_venv.py`**：WorkBuddy 托管 venv 只读自检——pyvenv.cfg（home/executable 悬空，11-28 vendor python 挪位事故形态）/ 关键依赖 import（pypdf·akshare·eltdx·fastapi·mcp·pandas·curl_cffi）/ `tradex.__version__` vs 仓库 VERSION / editable 指向本仓库四类检查；`--probe-http` 追加网关 `/health`（版本+工具数）与 `get_official_sources` 同源 REST 行为探针。升级后四步流程（自检→补包→重启 MCP→探针）固化在脚本 docstring 与 AGENTS.md 指针

---

## [3.10.0] - 2026-11-30（OFFSRC-00 境外官方源全量 + 月度金融日历 + 文档工具链）

### Added（OFFSRC-00 P01：境外官方公告统一框架 + Fed RSS 打样）
- **新数据类型 `official_disclosure`**（聚合分发模式，与 industry_news「1 类型 12 赛道」同构）：统一字段模型 10 列（source_name/doc_type/publish_time UTC/effective_time/title/summary/url/securities/source_grade/raw_json），`data_sources/official_disclosure_fetchers.py` 纯标准库实现（urllib + xml.etree 零新依赖）；加新源只在 `OFFICIAL_SOURCES` 登记表加行，`_SOURCE_TABLE` 零扰动
- **Fed 美联储 RSS 首发打样**（`press_all.xml` 直连，2026-11-27 实测 200/2.9s）：议息决议/监管声明官方一手，断源/坏 XML/零条目/关键字段缺失全路径抛 `OfficialDisclosureSourceError`（自定义异常 + raise from，硬约定 #5/#11 合规）
- **service 层**（`official_disclosure_service.py`）：单源查询断源透传 + 全源聚合显式降级（单源失败进 `failed_sources`，全失败才抛）；UTC 存储 + 北京时间展示双标（`publish_time_cn`/`effective_time_cn`）；TTL_DAILY 对象缓存
- **MCP 工具 +2**：`get_official_disclosures` / `get_official_sources`（mcp_serve 出口），192→194
- **REST 端点 +2**：`GET /api/v1/official/disclosures` / `GET /api/v1/official/sources`（serve_envelope 唯一口径），83→85
- **网络铁律**：默认显式直连（空 ProxyHandler，不读 HTTP(S)_PROXY 环境变量）；专用变量 `OFFSRC_PROXY` 按源显式覆盖（MSCI 等 L3 源将来备用）
- 新增测试 23 例（fixture 回放真实 RSS 样本，不联网）：解析/异常/分发/service 降级/REST/MCP 出口信封

### Added（OFFSRC-00 P02–P05/P08：五源逐个接入，2026-11-28 批次）
- **P02 SEC EDGAR**（c69376f，L0 JSON）：ticker/CIK → submissions JSON → 统一模型；identifier 留空聚合默认中概 10 只（0.12s 间隔防超 10 req/s）；UA 声明身份；官方 ticker 映射进程内缓存
- **P03 MSCI**（17399ca，L2 直连静态文件）：China A 名单 PDF（pypdf 抽取 + 明细计数与首页 SUMMARY 强校验，不符即抛）/ 期次日历 ir_dates.csv（gzip，未来 8 期）/ 摘要哨兵（Announcement 枚举 + DocGet，pub_key 禁二次编码）；ST-China 子集留 TODO（明细无 CHINA 行锚点，R6 纪律）；新依赖 pypdf 三处同步
- **P04 FTSE Russell**（4739594）：公告 PDF 按 notice id 直取（列表枚举不可达——GetNotices AJAX 回 SPA 壳，id 人工从 lseg 页查询，不伪造列表）；公布/生效日英式日期解析
- **P05 HKEX 披露易**（7ceffe2）：两步查询（prefix.do → stockId → titleSearchServlet）；两层 json.loads 解码（unicode_escape 拆 UTF-8 中文，禁用）；DD/MM/YYYY 香港时区 → UTC；恒生指数 SPA 无公开端点留 TODO
- **P08 BEA/BLS**（8660041，L0 需 Key）：`OfficialDisclosureUnavailableError` 区别于断源——BEA_API_KEY/BLS_API_KEY 缺失聚合静默降级；GDP/非农/CPI 实际值+前值+参考期三件套（publish_time=参考期期末，不伪造发布时刻）；Key 由老板本人申请（主文档 §10.2 授权边界）
- **extra_params 通用透传**（7ceffe2）：service/MCP/REST 加 JSON 对象参数（hkex 的 title/日期区间走此通道），暴露层参数面收敛
- TradeX 侧 P06/P07（独立仓）：`/api/calendar/official_disclosures` + `/api/calendar/msci_review` 两端点 + 境外官方公告统一卡 + MSCI 专用卡（交易日口径倒计时 ≤5 日高亮 / 今日收盘被动调仓 / 已生效三态 + 近 4 期历史 Tab）

### Added（月度金融日历后端管线 M1–M4，2026-11-30）
- **`/news/macro-calendar` + `/news/financial-calendar`**（e895df8）：宏观日历 / 财报日历 2 REST 端点；华尔街见闻死域名迁移 `api-one-wscn.awtmt.com`，importance 四级
- **`/event/restricted-release(-detail)`**（ef4b4b1）：限售解禁 2 REST 端点（akshare）；新增数据类型 `restricted_release_summary` / `restricted_release_detail`（各 1 注册）
- **7×24 快讯同源断链修复**（320c160）：`fetch_wallstreetcn_lives` 死域名 → `api-one-wscn.awtmt.com/apiv1/content/lives`
- 批次计数：类型 116→118 / 注册 161→163 / REST 85→89（README badge/正文 + 4 处测试断言同步，03afd8e）

### Added（境外源体验与韧性）
- **Fed 公告中文类别前缀**（2026-11-28 老板「全英文看不懂」）：summary 前缀 10 类规则标签（货币政策/议息、执法行动、监管政策、消费信贷…），title 保留英文原文
- **MSCI 单次自动重试**：app2 静态域偶发 SSL/超时抖动，`_fetch_msci` 失败自动重试 1 次（P00 SSL 握手超时先例）

### Fixed（文档工具链）
- **`generate_tool_docs.py` 兼容引用注册形态**（b9f9f7b，QI-DOC-28）：识别 `@mcp.tool()` 装饰器 + `mcp.tool()(fn)` 引用 + `for _fn` 批量，MCP_TOOLS 重生成 **194/194**（修前 36），删除手工同步注记
- **BEA fetcher 参数修正**（7107c83）：NIPA 不支持 `LASTn` 关键字（改年度期次排序），修「Key 配好却取不到数」

### Changed（OFFSRC-00 后续批次计数与测试演进）
- 测试 1486 → 1511（OFFSRC 批次净增 25）→ **1553**（本版收口：月度日历批次 + 文档工具链护栏，1553P / 0F / 5 skipped / 36 deselected）
- 测试基座新增 `_stub_route(default=)` 语义（未知源默认成功/全失败可控）


- 类型 115→116 / 注册 160→161（test_v3315）/ REST 83→85（test_rest_count）/ MCP 工具 192→194（test_server + test_dashboard_mcp）/ GROUPS 26→27 组（visibility_catalog 新组「境外官方公告」）/ lean enabled 116→118
- README 六处计数 + badge 全量对齐（`check_readme_counts.py` [OK]）

### 验证（本版收口）
- `scripts/run_gate.py`：**1553 passed / 0 failed / 5 skipped / 36 deselected**（v3.9.6 基线 1463P，净增 90）
- `scripts/generate_tool_docs.py --check`：194/194 一致；`tests/test_guard_checks.py::test_mcp_tools_doc` 已挂门（MCP_TOOLS 与源码漂移即门红）

### 已知边界（老板 2026-11-30 裁决）
- FTSE 免费门户**不注册**：P04 只做公告 + 日期，逐只名单不做（不以二手冒充一手）
- BLS Key **放弃**：注册流程繁琐、投入产出比低；代码保留静默降级，不配 Key
- 恒生指数 SPA 无公开端点、MSCI ST-China 子集不解析：均留 TODO（R6 投入产出裁定）

---

## [3.9.6] - 2026-11-23（质检工单全量施工 qc-20261122 + 缓存缺陷修复）

> 依据 [[质检报告-20261122]] 十七票全量施工 + [[19-v3.9.5-质检qc20261122工单全量施工交接文档]]（老板 2026-11-23 五项「按建议」拍板）。区间 f6700a3 → 本版收口 62 commits。批次收尾门：**1463 passed / 0 failed / 5 skipped / 36 deselected**（基线 1285P，净增 178 测试）。台账逐票回写 `.scratch/qc-20261122/ledger.md`。

### Fixed（批次 C 缓存缺陷，老板拍板）
- **缓存 hit/miss 线上格式统一单编码**（QI-BUG-03，5a41b12）：16 处 `mcp_serve(dump=dict_to_json)` 对预序列化 str 双重编码、缓存命中路径单编码直返——同一工具首次调用与命中返回格式漂移。15 处改 `dump=False`（build 产出即单编码 str，缓存存取同形）；analyze_technical 迁 get_or_set 对象缓存（施工中新发现与 REST diagnostic_service 跨层共键 MCP 存 str / REST 存 dict 互踩，一并统一存 dict）。TradeX 全仓 16 工具全文件类型 grep 零消费、无兼容面（TradeX 零改动）；锁定测试 7 例（修前 7/7 红）
- **sw_industry 下载失败毒缓存修复**（QI-STD-27，cca9e18）：`_load_history` 失败路径不再写空 df 进模块全局 `_history_df`（一次失败即进程内永久假空），改为保持 None 下次重试；成功路径语义不动；测试 3 例
- **前瞻估值六字段恢复**（QI-BUG-01，0eef719）：`fetch_profit_forecast` 内 `_prefixed_code` 未定义 → NameError 被吞为 valuation_note，六字段永不产出且备源不接管；补前缀拼腾讯 URL，回归先红后绿（2 例）
- **既有 pyflakes 未定义名/未用变量 4 处清理**（QI-BUG-02，28be5af）：eltdx_fetchers `pd` / sina_fetchers `Any` 补导入，eltdx_stream 死变量删除
- **shortline 双重 dict_to_json 编码**（411545c）+ **_build 闭包参数赋值 UnboundLocalError ×6**（f658803，AST 精判续批实抓）

### Added（确定性护栏 + 契约快照）
- **验证门包装 `scripts/run_gate.py`**（QI-RETRO-04，cdf29bc）：实时落盘 / 300s 超时杀进程树 / 「总结行已出挂住」与「无总结行」双形态判定，门命令一条干净可复跑
- **pyflakes F821 挂门**（QI-RETRO-03，28be5af）+ **MCP 出口形态机械核验 `scripts/check_exit_shapes.py`**（QI-RETRO-02，ba65489）：EXEMPTIONS 表一 AST 枚举比对，漂移即门红
- **`docs/EXEMPTIONS.md` 设计内豁免单一真源**（QI-RETRO-01，97e42f3）：表一出口手写豁免 8 工具 + 表二空态豁免 3 fetcher + 表三缓存形态盘点注记
- **契约快照**：eltdx 31 工具出口逐字节快照 92 例（93b8482，先于上提写入收拢后不改仍绿）+ period 双向翻译镜像 38 例（ee05f38）+ QI-BUG-03/STD-27 锁定测试 10 例
- 全量门净增 178 测试（1285 → 1463）

### Changed（空态语义 + 缓存语义）
- **37 处已注册源静默空态改抛出**（QI-STD-26，973038d/462b5b7/f85e009）：断源 / 错码 / 凭据缺失不再折叠成空表，如实抛出让 SmartRouter 记账降级（rule 11 合规化）；37 处合法空结果保留点逐组理由书面化（ddeabad）+ 降级链验证 9 例（c60be3f）
- **缓存出口收拢 get_or_set**（QI-ARCH-10，78a1d46 试点 7 处 + d4b5ec0 全量批 6 处）：不可迁点按形态落 EXEMPTIONS 表三（A 组 df_to_json 豁免 / B 组类型依赖 / C 组 async 编排）
- **三段编排搬 service + 缓存语义统一**（QI-ARCH-14，8b02f82）：quote 维度改调 price_service（a54b826，composite async 形态不变）
- **rule 7 收紧 df_to_json 场景**（97e42f3）：df_to_json 串缓存一律豁免不迁，防「为迁而迁」错迁

### Refactor（架构深化）
- **A①A② MCP 出口收拢全量收官**（QI-ARCH-01/02，批 1–21 + 批 19 修）：全仓工具体上提模块级 + mcp_serve 单点出口，AST 账本退役改注册过程衍生
- **eltdx_data 31 工具上提**（QI-ARCH-17，批 1–6/6，15e0cb3..fdb7e00）：出口账 181 mcp_serve + 8 手写 + 3 tdx_mcp = 192（ab5b40f）
- **A⑦ 测试基座收敛 + 双树合并单 conftest**（QI-ARCH-08/12，520c4fb/bf444f4/1c1146d）：异形副本 6 份逐份核对收敛薄壳化
- **A⑧ 短线 17 端点收拢**（3f028e6）+ **A⑨ akshare_fetchers 六上游拆分**（ef81cac + 576a768 patch 目标随迁）
- **代码归一化变体收进 utils/symbol**（QI-ARCH-13，b53321c）+ 判型函数收拢公共家（QI-ARCH-11，af83790）+ 味道三清（80c870e）

### 验证
- 全量门 `scripts/run_gate.py`：**1463 passed / 0 failed / 5 skipped / 36 deselected**（`.scratch/qc-20261122/gate-final2.txt`）；第一次 1 failed 经基线 commit 检出对照实跑实证为 live 源环境级 flaky（非本批引入），重跑全绿，未改码凑绿
- 跨仓消费核查：TradeX HEAD ec0c932 全仓 16 工具零消费（精确名 + 子串模糊双查），QI-BUG-03 修复无兼容面

---

## [3.9.5] - 2026-11-19（质检整改 qc-20261117 全量处置，无人值守施工）

> 依据 [[质检报告-20261117]]（32 条全量处置，老板 2026-11-18 五拍板）+ [[无人值守施工单-tradex-hub]] v1.1。施工机 wolfjkd-9950X，基线 32070ff → 本批 16 commits。批次收尾门：**1283 passed / 0 failed / 5 skipped / 36 deselected（80.6s）**（基线 2F+1237P 全清 + 净增 46 测试）。台账 32 条逐条回写 [[质检台账-20261117]]。

### Fixed（P1 清障 + 数据正确性，Phase 1/3）
- **北交所 920 段 secid 回归修复**（QI-STD-91）：`_em_secid` 补 920→market 0 分支（首位 9 曾误判 B 股规则出 1.920xxx → 东财 data:null → fund_flow 双源全败）；回归先红后绿（60a32a0）
- **znb 载荷形状校验**（QI-STD-92）：`fetch_sina_world_index` 补 `var hq_str_znb_` 前缀 + ≥12 字段双校验，非规范响应（风控 HTML）走诚实空态不再出伪造行情值（67f419d）
- **依赖声明补齐**（QI-GATE-01）：requirements.txt 补 websocket-client + check_undeclared_imports 补 IMPORT_ALIASES 显式别名（websocket-client↔websocket 包名≠import 名映射缺口）；guard 双测试复绿（69114d7）
- **环境同步**（QI-GATE-02）：`uv sync --all-extras` 装齐声明依赖（G② 拍板 3 授权）；AGENTS.md 基线行补基线溯源注记（commit + 测试机）
- **数据正确性加固 D 组五项**（QI-STD-94~98，688ac37）：dzh 请求-响应关联按分支二「超时+断连重建」行为锁定闭合（四场景回归）；fetch_global_index_spot 频控契约代码化（模块级 60s 最小间隔节流）；中证成分股表头定位显式 RuntimeError + NaN 清洗；znb 补 time=抓取时刻 + time_semantics 标注（三源 schema 一致性测试）；交易日历两套并行缓存收拢 `_trade_dates_recent` 单点

### 护栏（确定性检查，Phase 2/3）
- **README 计数 + guard 盲区**（QI-STD-02）：六处 191→192/82→83 + check_readme_counts 补七 pattern（夹词句式/清单标题/Prometheus 注记/冒烟示例/全量口径——扩捕实测修前 9 处漂移 exit=1，85064da）
- **CHANGELOG 核验扩双向**（QI-SPEC-03）：待发版段纳入核验（区间=最新 tag..HEAD）+ verify_coverage 整段零承载→FAIL「有史实无宣称」（QI-SPEC-01 修前形态样例 selftest 实证，e26987a）
- **teardown flake 加固**（QI-GATE-03）：test_write_rest 改 `TemporaryDirectory(ignore_cleanup_errors=True)`（e26987a）
- **AGENTS.md 三处注记**（QI-STD-01 处置，8459652）：rule 5 书面豁免条款（三新 fetcher 未注册期诚实空态，拍板①）+ rule 11 注册门槛（新 fetcher 注册进 SmartRouter 前必须过空态语义检查，拍板②）+ 基线溯源注记
- **三新源 code 归一**（QI-STD-93 部分，e26987a）：sina znb 入口 strip().upper() + 大小写变体路由一致性测试；dzh obj 仅 strip（协议大小写敏感性未实测不做未验证变换）；空态语义统一挂账注册前批次

### 文档（Phase 2）
- **CHANGELOG 批次 A 史实段**（QI-SPEC-01）：补「批次 A·未发版」段（九项修复 + get_history -53 行误删-恢复事件含 TradeX CI run 实录，f3c4306）
- **待发版段补三 feat**（QI-SPEC-02）：东财全球指数 spot / 大智慧 dzh / 新浪 znb（8459652）
- **CHANGELOG 勘误**（QI-SPEC-04/05）：v3.9.4 段快照口径标注（消 191/82 vs 192/83 自相矛盾）+ C1「5 份」→「5 函数 6 份 dict」（8459652）

### Refactor（P3 味道收口，Phase 4，04392f3）
- **symbol 校验收拢**（QI-STD-03）：company/news/price/fund 9 处内联校验 → validate_symbol 单点
- **手写异常收拢**（QI-STD-04）：`_helpers` 新增 `serve_envelope_async`（唯一语义与 sync 一致）+ industry_news/diagnostic 三路由收拢
- **裸 cache.set 收拢**（QI-STD-05）：`get_or_set` 扩 store 回调 + out 标志；shortline 抽 `_serve_cached` 单点，四处信封样板收敛、裸 get/set grep 清零
- **docstring/import 清理**（QI-STD-06）：_parse_dyna 硬位次矛盾修正

### Refactor（架构深化 A 组，Phase 5——本批 6/9）
- **A①+A② MCP 出口收拢试点**（QI-ARCH-01/02，a095ade）：接口草案 `tools/_mcp_serve.py`（mcp_serve 出口接缝）+ event_driven 6 工具体上提模块级；兼容硬闸背书 = 契约快照 test_mcp_serve_compat.py 收拢前写入 12 用例（FastMCP.call_tool 真实注册路径逐字节）收拢后不改仍绿 + 行为测试 import 打桩；**AST 账本退役**（A⑥ 同步）：test_tools_total_count / check_readme_counts 计数改注册过程衍生（profile 无关全量）
- **A③ service 接缝**（QI-ARCH-05，53c57fc）：新增 service/kpl_service + industry_news_service（路由越层回硬约定#9）；kpl 400 头 ERR_INTERNAL→ERR_BAD_REQUEST 归一；语义一致性测试 6 用例（配套 4154604 mock 随迁）
- **A④ 源列名翻译下沉**（QI-ARCH-04，71cb50d）：新增 `data_sources/_column_adapter.py` 单点 + 四消费点改引（分时/OHLCV/技术指标/sina 板块）
- **A⑤ 副本收敛**（QI-ARCH-03 部分，5ccfda0）：tools/price_data 两对「完全一致」副本函数删改 import service 真身；composite route 收敛落待裁决（引入 TTL_REALTIME 缓存改变组合分析时效——保守默认保持现状）
- **A⑦/A⑧/A⑨ 落断点续跑**：conftest 基座（11 份副本逐份 diff）/ 短线 17 端点收拢（依赖 A①A② 全量）/ akshare_fetchers 六上游拆分（A④ 出口已就绪）——如实落「本批完成 6/9」

### 验证
- Phase 门 1/2/3/4/5 逐段全绿（1246→1261→1283 递进）；批次收尾门（模板 v1.8）复跑 **1283 passed / 0 failed**——红门禁提交纪律两轮实抓：kpl 502 韧性测试 mock 随迁（4154604）+ seal_times 日历用例缓存隔离（收尾配套），均当轮修复重跑全绿

---

## 待发版（2026-11-14，fund_flow 主源修复；2026-11-18 补记三新源 feat——QI-SPEC-02）

### Added
- **东财全球指数实时快照 `fetch_global_index_spot`**（df754aa）：全球指数表实时快照，韩国KOSPI 等海外指数直连东财
- **大智慧365 本地 WS 源 `dzh_fetchers`**（3a4ea3b）：127.0.0.1 回环行情直连（协议破译源自 dzh-queue 项目），韩国KOSPI 等 IX*.index 全球指数——东财 push2 限流的备份源
- **新浪全球指数 znb 族实时 fetcher `fetch_sina_world_index`**（32070ff）：`hq.sinajs.cn/list=znb_<代码>` 直连（**大写敏感**，znb_kospi 小写返回空）；znb_ 族无成交额字段（amount=0 前端隐藏行）；不含恒生科技（HSTECH 走腾讯 hk 源）；字段位次 2026-11-14 实测并与东财全球指数表/大智慧365 本地源三方交叉验证一致（KOSPI 5290.53/-0.98%）——TradeX 指数关注池海外指数在东财 push2 限流冷却期内的独立直连备源（hq.sinajs.cn 与 push2 不同限流桶）

### Fixed
- **fund_flow akshare 主源恢复命中**（此前恒降级 sina 备源）：`fetch_fund_flow` 是 v3.1.3 参数归一化的漏网者（v3.3.x 重构为 curl_cffi 直连时丢了 symbol 兼容）——`route(symbol=...)`（工具层传参方式）时 code 留空、secid="0."，东财对空 secid 返回 `{"data": null}`，而 `data.get("data", {}).get("klines")` 对「键存在但值为 null」不设防 → `NoneType` 模糊异常。修复：签名补 `symbol=`、归一与 secid 构造复用 sina_fetchers 同款 helper（同类型双源口径统一）、`data.get("data") or {}` 防御 null、空代码语义化 ValueError
- 测试 TDD 先红后绿：4 新用例（symbol 兼容 / code 防回归 / 空 code 报错 / data:null 防御），`data_null` 用例红时实际异常与生产故障逐字一致；真机 `route(symbol=000001)` / `route(code=600519)` 双双命中 akshare 源出 20 天真实资金流

---

## [3.9.4] - 2026-11-14（审计批次 D：环境护栏，无人值守施工）

> 依据 [[审计-2026-11-10-v3.9.1代码审核与架构巡检]] 复盘节（#1 护栏缺失 / #2 导航缺失 / #3 发版流程缺口）。

### 代码变更
- 仓内新增 `AGENTS.md` 一页：环境口径（venv / 回归命令 / uv）+ 11 条硬约定（依赖双处同步、计数断言护栏、跨仓消费仓 grep、network 标、`_ak()` 防御、哨兵异常、缓存边界、visibility_catalog、REST 样板、信封契约、注册表数据化）+ 文档指针（承载 TradeX 复盘项⑥）
- 确定性检查脚本三件 + 断言一件（本仓无 CI，此即 CI 替代）：
  - `scripts/check_dep_sync.py`：pyproject↔requirements 包名集合对比——**实抓并修复 `fastapi` 漏声明**（http 组其余三件都在、唯独它缺，硬违规#1 同形态真发现）
  - `scripts/check_readme_counts.py`：README 计数 vs 实跑（快照口径 MCP 191 / REST 82——脚本创建时实跑值，非长期现状；同段裁决①后即升 192/83 / 类型 115 / 注册 160）——实抓并修复 L34「114 类型/159 注册」被批次 B 甩下 + 图内 78/102 陈旧计数
  - `tests/test_rest_count.py`：REST 端点数纳入计数断言家族（OpenAPI /api/v1 路径数 == 82）
  - `scripts/check_changelog_claims.py`：版本段措辞 vs git log 史实（勘误语境识别、lockfile-only 不算代码提交），`--selftest` 内置 v3.9.1 失实样例实证报错

### 验证
- 四件检查全绿；全量回归 1227 passed / 5 skipped / 36 deselected

### 裁决执行（2026-11-11 老板四条裁决，同版本段补记）
- **① index_constituents 暴露**：新增 MCP 工具 `get_index_constituents`（192，L1 149→150）+ REST `GET /api/v1/macro/index-constituents`（83）；service/macro_service 加 get_index_constituents（get_or_set 统一边界）；visibility_catalog 归组；MCP_TOOLS.md 重生成；计数四处一体（REST 断言/工具断言/README badge+正文/MCP_TOOLS）
- **② REST 错误语义统一**：废除 B 形怪癖（ValueError→502），全仓单一 serve_envelope 语义（ValueError→400 / 其余→502 / HTTPException 穿透）；13 处 serve_envelope_400 调用归一、_helpers 单点重写、helper 测试改形
- **③ D2 挂载（老板授权 AI 定）**：四件检查核心进全量回归（pytest 内 main() 断言，见 tests/test_guard_checks.py）+ CLI 保留手动用法——每次施工验证门自动核验，零环境依赖
- **④ 发版时机**：老板自控，不再提醒（tag/Release 仍禁做，等老板自然触发）

### Issue #2 依赖审计补记（2026-11-14，ae3b8ec + 46d15d5）
- GitHub Issue #2（用户反馈 v3.1.0 漏写 fastapi/prometheus_client 坑新装用户）核实属实，主体已修（fastapi 于 v3.6.0 入 http extras / prometheus_client 2026-11-08 入核心依赖）；借反馈做「全源码顶层 import × 声明依赖」全量比对，再补两处同款传递依赖侥幸：`httpx`（registry 主链顶层 import，靠 mcp SDK 传递，下界 0.28.1）+ `curl_cffi`（东财 push2his 直连主源，靠 akshare 传递，下界 0.17.0），pyproject/requirements/uv.lock 三处同步
- 依赖护栏固化：`scripts/check_undeclared_imports.py` 三态判定（顶层裸 import=必炸形态 / 惰性未白名单=新漏网 / 白名单包顶层裸=白名单失效；白名单 baostock/mootdx/pyarrow 设计内可选依赖）挂进回归门，确定性检查四件→五件，基线 1230→1231
- 验证：反向七用例全过；全量回归两次独立 1231 passed / 5 skipped / 36 deselected；发版前数据源直连审计 proxy hits=[]，冒烟 market_overview/northbound/industry_comparison 命中真实数据 + fund_flow 降级链健康（sina 备源顶上）；Issue #2 已回复说明

---

## [3.9.3] - 2026-11-11（审计批次 C：架构深化五候选全做，无人值守施工）

> C1→C2→C3→C4→C5 严格串行（防冲突按 14 号排产内容序）。纯重构行为不变，全量回归不破为验收硬标准。

### 代码变更
- **C1** shortline 信封五抄收拢：`_serve`/`get_cycle`/`_themes_envelope`/`get_theme_rotation`/`get_history` 5 个函数共 6 份信封 dict 收拢为 `_build_envelope` 单点（shortline.history 无 compliance/cache 段原状保留；2026-11-18 勘误——原文「5 份」计数口径不准）
- **C2** registry 注册表数据化：160 条逐条 `router.register` 转模块级 `_SOURCE_TABLE` 五元组声明表，顶部手抄矩阵 docstring 删除（双份知识合一），160 条历史裁决注释随行内联；改前/改后 `_sources` 快照逐条一致（160 注册/115 类型）
- **C3** 东财 RPT_LIFT_STAGE 字段映射收敛单点 `_lockup_row`：JSON/文本版四处取值合一——顺带修复批次 A 漏改面（文本版仍读旧字段名=假 0 空壳，红回路 2 测试锁死）
- **C4（Top 候选）** 缓存序列化边界吞进 `TwoLevelCache.get_or_set`：9 个 service 文件 35 处「get→isinstance 判型 loads→compute→set」收敛（降级出口语义保留）；批次 A 的 `_TRADE_DATES_CACHE` 手工日戳并入统一边界（键含获取日期跨天/跨年自然重拉 + TTL 到午夜）；tools 层 df_to_json 字符串缓存契约不走本接口
- **C5** REST 错误样板收拢 `routes/_helpers.py`：`serve_envelope`（B 形全→502）/`serve_envelope_400`（A 形 ValueError→400）双入口，10 个 route 文件 41 处收敛、本地 helper 定义 6 份删除；kpl ERR_INTERNAL 头怪癖等特例保持 bespoke

### 验证
- C2 快照等价实证 + 路由定向 107 绿；C3 lockup 4 绿；C4/C5 后全量 1217 passed / 5 skipped / 36 deselected

---

## [批次 A·未发版] - 2026-11-10（审计 P0 清债九项修复——史实补记，代码已随 v3.9.2 起发布）

> 2026-11-18 质检 QI-SPEC-01 补记：批次 A（8124b98 收尾 + 47562d9 恢复）施工时版本号不动未发版，CHANGELOG 零承载，本段按 git log 史实补记。

### Fixed
- requirements.txt 补 prometheus_client>=0.20.0（审计硬违规#1 依赖双处失同步）
- lockup RPT_LIFT_STAGE 字段改版重映射：FREE_SHARES_TYPE / CURRENT_FREE_SHARES / FREE_SHARES 新名优先旧名兜底，history+upcoming 两处（P1 空壳假 0 根治；文本版漏改面于批次 C3 收敛单点时补齐）
- akshare_fetchers `_TRADE_DATES_CACHE` 改 `(fetched_on, days)` 按获取日戳刷新，跨天/跨年即重拉（拆 P1 跨年时间炸弹；批次 C4 并入 get_or_set 统一缓存边界）
- fetch_bond_yield_cn_backup 改走 `_ak()` 统一 set_timeout 防御
- macro_official_fetchers 新增 `ChinabondEmptyShellError` 替代「空壳 in str(e)」消息哨兵；`_chinabond_html_to_curve_df` HTML 兜底统一双 schema 归一；裸 raise 改显式 RuntimeError 带真因链（from json_exc）

### Changed
- CHANGELOG v3.9.1 段勘误：原「零代码维护版」失实，补 6 代码提交清单与计数口径；README badge/计数同步勘误（REST 81→82、注册 158→159、端点 77→82）；docs/MCP_TOOLS.md 版本戳 v3.9.0→v3.9.1
- 测试补强：新增 test_lockup_fields / test_trade_dates_cache（P1 双修复红回路）；test_bond_yield_backup +83（备源降级链与 HTML 归一覆盖）；test_pmi_returns_envelope 补 network 标（真连统计局源 502 非契约失败实证）

### 事件（get_history 误删-恢复，47562d9）
- 批次 A 将 shortline_service.get_history 判「零调用死代码」删除（-53 行），后证实系漏判**跨仓调用方**（TradeX emotion_review.get_history:211 在调）→ TradeX 情绪历史页签运行时 AttributeError + 其 CI 连带红灯（run 42778447115 实录）→ 按 8124b98^ 原文恢复 53 行并补 docstring 跨仓调用方警示（本仓内行为零变更）

---

## [3.9.2] - 2026-11-11（审计批次 B：防御加固，无人值守施工）

### 代码变更
- `news_data`/stock_news_em ArrowInvalid 转调防御：捕获 akshare 库内 `\u3000` 转义 bug（pyarrow 环境）自动转调 `em_news_direct` 同 schema 兜底（红回路 monkeypatch 4 测试）
- `index_constituents` 复活：中证官网 OSS cons 文件（`oss-ch.csindex.com.cn`，与 fetch_index_valuation 同模式 requests+trust_env=False）；三坑逐个处理——①404 转译标注仅中证系覆盖（国证 399 实测 404）②`engine="calamine"` 防 pandas4 移除 xlrd（新增 python-calamine 0.9.1，依赖三处同步 pyproject/uv.lock/requirements）③双语表头子串定位；数值代码 zfill(6)；真机验收 000300 实拉 300 行非空（network 标）
- 依赖补声明：requirements.txt 补 python-calamine（uv add 同步 pyproject/uv.lock）

### 计数
- 注册 159→160、类型 114→115（+index_constituents csindex_official 主源，test_v3314/v3315 断言同步）

### 验证
- 全量回归 1199 passed / 5 skipped / 36 deselected（基线 1188 + 新增 11）

---

## [3.9.1] - 2026-11-09（发版说明 2026-11-10 勘误：原「零代码维护版」与版本区间不符）

> **勘误**：版本区间 v3.9.0..v3.9.1 实含 6 个代码提交（`f1cea7a`..`ec07154`），并非零代码——原说明把「vibe 全量复刻批次 hub 零改动」误写成了「版本零改动」。口径：MCP 190→191 / REST 81→82 / 类型 113→114 / 注册 157→159。
> TradeX 完成 vibe-astock 全量复刻（12 笔提交 CI 12 连绿），全程进程内消费 hub 能力。

### 代码变更（随本版发布）
- `index_valuation` 复活：中证官方 OSS 一手估值文件（`f1cea7a`）
- 中债 yield_main 改版空壳假数据拦截 + 东财国债备源降级链（`b5477da`）
- prev_zt 封板时间注入 + 涨停池日期污染修复（`2926a24`）
- akshare `_ak()` set_timeout getattr 防御（`fa90e37`）
- shortline 晋级率三档分档 + 定稿历史增强（`b7103b5`）
- 移除误提交的仓库根 uv.lock（`ec07154`）

### 发现（待下批修复）
- `news_data` akshare 路径 `ArrowInvalid: invalid escape sequence` 转义错误（SmartRouter 自动降级 P999 `em_news_direct` 正常出数）
- `get_lockup_expiry`（东财 datacenter-zlsj）2026-09-23 起 P999 且实测 0 条，建议换实现或标注退役
- `index_constituents` 路由自 2026-09-28 zealink DNS 失效后不可用；TradeX 已降级 akshare 直连中证/国证官网（`candidates.load_index_members`），可上移 hub 重建

### 验证
- 短线全家族 / K线 / 新闻 / 公告 / 宏观日历 / 业绩预告 / 龙虎榜 / 板块资金流 / 两融 / 估值 / 国债 被 TradeX 新增 6 页全量消费，接口签名零变更
- 全量回归 1194 passed / 0 failed（11-08 清偿批次实测）；652 为 TradeX 复刻消费验证时的内层子集基线

## [3.9.0] - 2026-11-08（数据源扩容 + MCP 工具治理）

### Added
- 新增开盘啦（KPL）数据源四类型：涨停复盘（实时/历史，PidType 板位）、市场情绪（涨停跌停/炸板率/情绪值/连板高度）、精选板块（801xxx 强度）、竞价涨停委买额；免鉴权直连，字段位映射表 + 冒烟断言
- 新增问财 WAP 通道自建实现：定位缺失 `rsh` 根因，单请求行数 10→2000，涨停归因全量化；Web 端点 TLS 指纹风控结论文档化
- 新增 MCP 工具可见性 profile：`config/mcp_tool_profile.json` 黑名单，FastMCP 注册后摘除，仅影响 MCP 暴露层
- 新增三入口一键启停：CLI `scripts/mcp_profile.py`（26 中文分组）、TradeX 看板设置页 tab、本数据看板面板——三方读写同一配置天然同步
- 新增共享 IO 层 `tradex/tools/mcp_profile_io.py`（写 profile/杀网关/等健康）
- 新增 KPL MCP 工具 4 个与 REST 端点 4 个（`/api/v1/kpl/*`）
- pywencai 正式加入依赖（hexin-v token 生成，node 子进程）

### Changed
- MCP 工具数 186→190，REST 端点 77→81；数据源矩阵 113 类型 / 157 注册
- 问财涨停归因升级合并制：问财全量优先、同花顺补缺（原「非空即成功」会因锁页丢归因）
- `fetch_wencai_query` 翻页循环保留 row_count 终止 + 重复页指纹检测
- docs/MCP_TOOLS.md 重生成（MODULE_GROUPS 登记新模块），README 重装修（190/81/113/157 口径）

### Fixed
- supervisor 单实例锁 TOCTOU 竞态（同秒双启双实例并存）：改 O_EXCL 原子创建 + 写后回读
- pywencai 默认 Web 端点 403 导致问财源开箱不可用：自建 WAP 通道为主路

### Security
- 无

---

## [3.8.7] - 2026-11-06（短线数据底座 · vibe-astock 借鉴批次 7 张工单）

### Added
- **H1 声明式元数据层**：17 个短线端点统一登记 id / 口径 / 缓存 TTL / 适用阶段 /
  合规分级 / 计算函数 / 产出字段；CATALOG 三通道（MCP `get_shortline_catalog`、
  REST `/api/v1/shortline/catalog`、`docs/SHORTLINE_ENDPOINTS.md`），生成脚本幂等；
  缓存策略由元数据解析（closed_long / live_15s / partial 不缓存）。
- **H4 大市值名单**：`get_shortline_bigcaps`，新浪 bigcaps 主源（按总市值降序翻页）
  + 东财全市场快照兜底；门槛可配（默认 500 亿）、1 小时缓存、停牌/缺市值不丢整只并写原因。
- **H5 全市场成交额榜**：`get_shortline_turnover_top`，解析通达信官网盘后包 g4day
  （.cod 150B / .md1 512B，约 2.7MB，17:00 后发布），A 股过滤 + 元→亿元；
  包未发布/下载失败自动降级实时成交额榜并标 `kind=realtime` / 「此刻榜」。
- **H2 四池基础读数**：emotion / cycle / daily / settled / live / ladder /
  board_ladder / structure 八端点，统一返回 `result + text + computation`；
  炸板率、晋级率、连板溢价、1进2、封板率、梯队断层口径全部落单测。
- **H3 收盘定稿落库**：幂等 `shortline_close_fetch` + `get_shortline_history`；
  按日 `data/shortline/close/YYYYMMDD.json` 落盘（schema_version=2）、原子写 + 按日锁、
  partial 不覆盖 final、缺数写 `missing_reason`、写失败 ERROR 留痕 + health 可查。
- **H6 题材四件套**：themes（问财优先、缺 key/失败自动切同花顺并标 source）、
  firstboard（按首封时间排序 + 反包单标）、facts（封板质量 / 亏钱效应 / 反馈矩阵）、
  theme_rotation（近 N 日只数/名次/连续/回流，缺天画「—」不当 0）。
- **H7 数据源韧性**：四池字段漂移检测（新增/消失列 + 语义别名缺口 + 可疑 0 清单）；
  行业资金新增新浪第三独立上游（`metric=amount_change`，口径差异写明）；
  数据源健康看板接入 `store.health()` + `field_drift`。
- 新增 8 个测试文件（shortline 元数据/口径/服务/落库/题材/韧性 + 大市值 + 成交额榜），
  另补 akshare 行业资金列名漂移回归 3 例。

### Changed
- MCP 工具 **168 → 186**；REST `/api/v1` 路径 **58 → 77**（其中 `/shortline/*` 19 条）。
- 数据源注册 **149 → 153**：新增 bigcaps（sina_bigcaps P1 / akshare_em P100）、
  tdx_daily_package（tdx_official）、industry_comparison（sina_industry P300）；
  数据类型 **107 → 109**。
- `fetch_limit_up_board` 信封新增 `fields`（上游原始列名，向后兼容），供
  structure 端点与 H7 字段漂移使用。

### Fixed
- 复核修复三处一致性隐患：① 大市值/成交额榜缓存被首次 `limit` 截断 → 改为缓存
  全量副本；② 实时榜二次更大 `limit` 拿不到全量 → 取数/排名统一 500 条；
  ③ 旧 schema 的 final 记录会永久卡住历史 → schema 升级时允许 final 自动重算升级。
- **行业资金 akshare 主源列名漂移（发布冒烟发现）**：akshare 1.20.21 把
  「板块/涨跌幅/领涨股票」改成「名称/今日涨跌幅/今日主力净流入最大股」，旧映射
  把所有行业读成 `"" / 0.0`（典型的假 0）→ 改为别名兜底；别名全不匹配时显式抛错，
  由 SmartRouter 降级到 ths_flow / sina_industry，不再把空数据交给下游。

### 验证
- `pytest -m "not network"`：**1115 passed / 5 skipped / 7 deselected / 0 failed**
  （v3.8.0 基线 977 passed，净增 138 项）。
- 真实联网冒烟（WorkBuddy 运行时 venv）：market_overview akshare 562 行
  （上证 3649.1774）；涨停池 32 家（002578 闽发铝业 5 连板）；通达信盘后包 52569 行
  （上证指数 close 3689.9109）；行业资金修复后返回 公用事业 +0.55% / 长江电力；
  短线每日读数与落库一致；大市值 344 只（建设银行 31156.61 亿）。
- 直连审计：数据源 socket 层 `proxy hits: []`（无流量绕行 Clash）。
- 网关重启后 `/health` 返回 `tools=186`，19 条 `/shortline/*` 路由实测 200。

---

## [3.8.0] - 2026-11-01（依赖基线收口 · 运行时语义对齐）

### Changed
- **依赖下界提升（破坏性）**：`pandas>=2.0.0` → `>=2.2.2`（akshare 1.20.8 起硬要求）、
  `akshare>=1.19.1` → `>=1.20.21`、`eltdx>=3.2.3` → `>=3.3.2`；声明四方
  （pyproject / requirements / uv.lock / venv 实装）对齐生产值——此前 uv.lock 锁死
  1.18.97/3.2.2（低于 pyproject 下界），按 lock 重装会无感回退两个 minor。
- akshare 全局超时显式化：`_ak()` 统一 `ak.set_timeout((10, 30))`（连接 10s / 读取 30s），
  不再被动继承 1.20.4+ 隐含默认 (10, 60)；走 SmartRouter 的调用仍由 12s 路由超时先行掐断，
  30s 主要保护 fetcher 内部 fallback 等非路由直调场景。
- SmartRouter 失败分级：`RateLimitError` 类限流轻罚 -2 且不推进连败、永不触发拉黑
  （原逻辑任何失败 -20×连败系数，东财限流连吃 3 次即把好源打进黑名单长期降权）；
  超时类 -5 计入连败（连吃 5 次仍归零）；其余硬失败保持原重罚。日志措辞区分
  RATE-LIMITED / UPSTREAM TIMEOUT / FAILED，运维可一眼分辨临时限流与接口失效。
- `eltdx_get_finance_batch` 改用 `on_missing="skip"`：批量财务查询个别代码主站无数据
  （停牌/退市/新上市/非 A 股）不再整批失败，缺失码 WARNING 留痕，全批无数据仍显式报错。
- 启动探针（`start_dashboard.bat`）探测顺序：candidate 1 改为 `tradex\.venv`（uv 默认
  项目环境，与 uv.lock 同步），仓库根 `.venv` 降为 candidate 1b（保留给按 README pip
  安装的用户），消除双环境漂移。

### Fixed
- `eltdx_stream.health()` 调用不存在的 `transport.push_snapshot()`（3.2.x/3.3.x 均无
  此方法，被 try/except 静默吞掉致推送统计恒空）→ 改为自适应读取 3.3.x 实际暴露的
  `push_queue_size` / `push_queue_bytes` / `push_dropped`。

### Added
- 新增 15 例测试：路由失败分级 11 例（限流不拉黑 / 三档惩罚数值 / 限流→降级→备源路径）
  + 批量财务缺失策略 4 例（全部有效 / 部分缺失 / 全部缺失 / 缺失告警留痕）。
- 新增 `.gitattributes`：`*.bat` / `*.cmd` 强制 `eol=crlf` 例外。

### 验证
- pytest -m "not network"：**977 passed / 5 skipped**（v3.7.0 基线同规模全绿）；
  akshare 1.20.21 升级后复跑 976 passed / 1 failed——两次失败集不重叠且单跑复验通过，
  根因为本机 DNS 对 cninfo 间歇解析失败（既存环境问题 + 真实网络测试未标 network 的
  既有分类债），非升级引入。
- 真实联网冒烟：market_overview（akshare 562 行）/ northbound（ths_hsgt 4 行）/
  industry_comparison 正常；eltdx 批量财务 0.1s 返回、交易日历 MCP 链路全通。
  fund_flow 冒烟临时失败，直调底层接口归因为东财 push2 对本机 IP 临时限流
  （`Push2RateLimitError`，发版当日高频测试自造，非版本问题）——限流立即抛错、
  秒级降级恰为本版新语义的实际表现。8000 网关重启加载新代码，守护 10s 内自动重拉。

---

## [3.7.0] - 2026-10-30（数据正确性专项 · 已知问题清单闭环）

### Added
- `get_historical_price` 支持带交易所前缀的指数代码（`sh000001` 上证、`sz399001` 深成、
  `sz399006` 创业板、`sh000300`/`sh000688`/`sh000905`、`sz399852`），返回体新增 `is_index` 标识。
- `get_historical_price` 新增 `start_date` / `end_date` 的**真实裁剪**：按「最近 N 根」语义
  估算 `count` 后精确截取，非法格式与颠倒区间显式报错。
- `get_board_sentiment` 新增可选 `date` 参数，缺省自动回退到最近有数据的交易日；
  情绪指标改由涨停四池现算（炸板率 / 连板梯队 / 晋级率 / 平均溢价 / 热门题材）。
- `get_trading_calendar` 新增 sina 交易日清单备源（`akshare_sina`），深交所官方源失效时自动接管；
  按月缓存，覆盖性按月份判定。
- `get_realtime_quote` 补齐 `市盈率` / `市净率`：主源无估值字段时由腾讯一次 HTTP 补取，按日缓存。
- `formatter` 新增 `json_safe_value` / `df_to_records` / `to_json_safe`，作为工具响应的统一出口。

### Changed
- **`search_news` / `get_stock_news` 输出结构变更**：由各子源宽表（40+ 列、含大量 NaN）
  统一为固定 5 字段 `标题 / 时间 / 来源 / 链接 / 摘要`。下游若按旧列名取值需同步调整。
- `limit_up_board` 路由返回统一信封 `{board_type, date, count, data}`（原为裸 list）。
- 财务/成长/每股指标改取**最近 N 期**（此前数据源按报告期升序，`head(n)` 实际取到上市初期）。
- 腾讯行情适配器补 `市净率` 映射（字段 46）。

### Fixed
- `get_historical_price` 传指数代码时**静默返回同号个股**（`sh000001` → 平安银行数据）。
- `get_valuation_metrics` 对任意股票必崩：`'<' not supported between datetime.date and str`。
  根因为请求了数据源不支持的 `市销率(TTM)` → 降级到结构无关的备源 → 「列数==2 就改名」兜底
  拼出混类型列。现只请求真实支持的指标，并在结构不符时显式跳过。
- `search_news` / `get_financial_indicators` 序列化崩溃（`Object of type Timestamp/date is not
  JSON serializable`）。
- `get_board_sentiment` schema 与底层 `date` 必填约束互锁，调用方无解。

### Security
- 无

## [3.6.1] - 2026-10-18

### Fixed
- `fetch_sina_fund_flow` 增加新浪 MoneyFlow 降级路径：东财 `push2his` 的 `fflow/daykline`
  接口已被风控封禁（直连返回 curl(56) 连接重置，akshare 同源接口一并失效），主路径失败时
  改走新增的 `_sina_moneyflow_snapshot`（新浪 MoneyFlow 当日快照，字段口径与主路径同构），
  保证「资金流向」至少有当日数据。**限制**：该备源仅提供当日单日快照，多日历史仍不可得。

## [3.6.0] - 2026-09-29（数据源大扩充 + 全项目代码审计 + 死源剥离）

**三个批次合并发版**：① 2026-09-23/25 数据源大扩充（当时已合入 master）；② 2026-09-28 全项目
代码审计（4 路并行扫描：孤儿模块 / 数据源层 / 工具与 REST 层 / 冗余，修复 14 项真 bug）；
③ 2026-09-29 死源剥离（老板拍板：上游已死的 10 个数据类型全链路移除）。
发布基线：**166 MCP 工具 / 58 REST 端点 / 145 源实例 / 105 数据类型**。

**核心目标**：参考 simonlin1212/investment-news 与 simonlin1212/a-stock-data 两个项目，
把 tradex-hub 的数据源覆盖度从"够用"升级到"全市场覆盖 + 一主一备 + 独立上游交叉验证"。

### Added — 数据源基础设施（12 个新 fetcher 模块，36 个新源）

- **新浪财经（独立于东财）**：研报列表 / 日度资金流 / ETF 期权 T 型报价 / ETF 期权希腊字母（4 个 fetcher）。
- **百度股市通（独立第四备源）**：带 MA5/10/20/30 的 K 线（1 个 fetcher）。
- **baostock（TCP 协议独立通道）**：估值历史 / 退市日期 / ST 名单（3 个 fetcher，可选依赖优雅降级）。
- **沪深交易所官方（独立于东财聚合）**：上交所龙虎榜 / 深交所龙虎榜 / 两所融资融券 / 深交所交易日历 / 深交所公告（5 个 fetcher）。
- **东财 datacenter 事件驱动**：业绩预告 / 机构调研 / 股东增减持 / 股票回购 / 股权质押 / 新股日历（6 个 fetcher）。
- **指数官方成分**：中证指数 + 国证指数的成分股 / 权重 / 估值（5 个 fetcher）。
- **人行 / 统计局 / 中债 / 中国货币网宏观**：社融 / PMI / 收益率曲线 / 回购定盘 / LPR（5 个 fetcher）。
- **互动易 + 上证 e 互动**：深沪两市投资者问答（2 个 fetcher）。
- **华尔街见闻 + 央视新闻联播**：全球快讯 + 宏观日历 + 央视联播（3 个 fetcher）。
- **申万行业变迁史**：含内存缓存 + threading.Lock，避免未来函数（2 个 fetcher）。
- **产业链资讯（106 源冻结版）**：12 赛道 / 106 个海外英文 RSS 直连（OpenAI/DeepMind/arXiv 等），
  对应 A 股 12 板块，纯 Python 标准库抓取，零第三方依赖，合规过滤剔除博彩/加密货币/色情。

### Added — 服务与端点（7 service + 22 REST + 33 MCP 工具）

- **7 个新 service 模块**：option / event / index / macro / interaction / global_news / sw_industry。
- **6 个 REST 路由文件**：option / event / index / macro / interaction / industry_news，共 **22 个新 REST 端点**。
- **10 个新 MCP 工具模块**：etf_option / event_driven / index_tracking / macro_official /
  investor_interaction / global_market_news / sw_industry_history / backup_source_tools /
  exchange_official / industry_news，共 **33 个新 MCP 工具**。

### Changed

- **SmartRouter 注册表**：数据类型从 78 增至 **103**（+25 新类型），源实例从 102 增至 **138**（+36 新源）。
- **MCP 工具总数**：从 132 增至 **165**（+33 新工具，无重名冲突）。
- **已有类型加备源**：historical_kline / research_report / fund_flow / valuation /
  dragon_tiger / cninfo_announcement / margin_trading 共 7 类新增独立上游备源。
- **REST 工具数断言**：测试 `test_server.py` 中 132 → 165 同步更新。

### Fixed

- **industry_news_fetchers.py 拼写错误**：`_SOURCES_PATH` 在加载处误写成 `_sources_PATH`，导致 sources.json 加载失败 → 修复后正常加载 106 源。
- **9 处工具调用错误**：`df_to_json(df, source=src)` 误传不存在的关键字参数（formatter 无 source 参数）→ 改为 `df_to_json(df)`。

### Test Coverage

- **新增 5 个测试文件 / 110 个新测试用例**（全部通过）：
  - `test_new_sources_registration.py`（9 用例）：数据类型与源实例完整性 + 备源链。
  - `test_fetchers_smoke.py`（61 用例，含参数化）：每个 fetcher 的 import / 签名 / `**kwargs` 检查。
  - `test_new_tools_contract.py`（6 用例）：33 个新工具全部注册到 mcp + 工具契约（mock）。
  - `test_smart_router_failover.py`（8 用例）：源 tuple 结构 + 优先级排序 + 降级可用性。
  - `test_new_routes_rest.py`（25 用例）：22 个新 REST 端点契约 + 参数校验 + 真实数据源连通性。
- **回归测试**：379 通过 / 5 跳过（network mark）/ 2 已修正（工具数断言同步）。

### Added — 审计批次（2026-09-28/29）

- **SmartRouter 固定源路由**：`route()` 新增 `source_name` 参数——指定源时不参与健康过滤、
  失败不降级、参数不泄漏给 fetch_fn。修复「上交所龙虎榜」等 8 个工具的指定源假透传
  （此前可能拿到深交所/东财数据）。
- **SDK 2.0.0**：`generate_sdk.py` 改路径确定性命名（`/api/v1/price/quote` → `price_quote`），
  修复旧 operationId 命名下 company.search / news.stock 被同名方法遮蔽不可达的碰撞；
  非 GET 方法加动词前缀防同路径覆盖；生成客户端补 `trust_env=False` 直连；
  实测起服务重新生成，59 端点全覆盖。
- **统计局 PMI 动态化**：从硬编码 2024-02 发布稿改为「最新发布列表页 → 最新发布稿」两跳抓取
  （实测返回 2026-08 数据）。

### Changed — 审计批次

- **失败语义统一（系统性修复）**：13+ 个 fetcher 模块约 47 处「异常吞成空 DataFrame」改为
  抛出（与 v3.3.15 确立的约定对齐）——此前失败被记为成功：不降级备源、健康分虚高、
  死源伪装 200 假绿。
- **国内接口直连化 8 处**：腾讯/新浪/同花顺主源、tdx_mcp httpx、互动信号模块等此前默认读
  HTTP(S)_PROXY（违反直连铁律），统一 `trust_env=False` / 空 ProxyHandler。
- **em_client 限流改取号制**：锁内预约时段、锁外发请求（同 anti_ban_client 模式）——
  此前慢请求占锁 20s+ 会把整个东财 datacenter 家族连锁误判超时。
- **SmartRouter 健康分记账加锁**：record_success/record_failure 的读-改-写此前在锁外，
  并发下惩罚/恢复加分互相覆盖。
- **eltdx_stream 断线自愈**：poll/snapshot 异常时重置连接并清游标，下次调用自动重建——
  此前断线后五档看板永久静默无数据。
- **rate_limit 加固**：带参路径归一化（防换 sid 扫库绕过限流）+ 桶字典 LRU 上限淘汰
  （防内存被刷爆）。
- **BOLL 对齐通达信口径**：标准差从总体（÷N）改样本（÷N-1），上/下轨此前系统性窄约 2.5%。
- **绩效指标口径统一**：Sharpe/Sortino/Calmar 贯通调用方 `trading_days` 参数（此前内部硬编码
  252）；年化收益分母从权益点数 N 改为收益区间数 N-1。
- **signal_generation 文档对齐实现**：评分权重描述从失真的 30/25/20/15/10% 改为实际加减分制。
- **测试计数锁对齐审计基线**：工具数 132（master 上本已失真）→ 166，源/类型锁同步；
  根 pyproject 补 `asyncio_mode="auto"`（两套测试合并运行时 async 用例此前全部报错）。

### Removed — 死源剥离（2026-09-29 老板拍板，上游已死且无备源）

- **新浪 ETF 期权**（tquote/greeks）：上游 OptionService 已下线（实测 Service not found）。
- **指数官方追踪 3 件套**（index_constituents/index_weights/index_valuation）：中证 zealink
  域名全球 DNS 失效 + 国证 API 404，双源齐挂。
- **人行社融 / 货币网回购定盘 / LPR**：上游页面与静态 json 均 404（AGS 接口语义不符不可替代）。
- **互动易 / 上证 e 互动**：接口层 500 / 404（主站存活）。
- 以上合计移除 **10 个数据类型 / 12 个注册点 / 10 个 MCP 工具 / 10 个 REST 端点**，
  对应 fetcher 模块、service、route 全链路清除；复启需接新上游（registry 已留注释位）。
- **孤儿代码清理**：`api/deps.py`（未接线占位）、astock_signals 的 fund_flow/concept/industry
  三个 push2 时代死模块（子包 1.1.1 → **2.0.0**）、6 个零消费死 fetcher 函数、
  ToolRegistry 装饰器轨（静默丢工具的已知陷阱）等，净删约 2100 行。

### Fixed — 审计批次

- **腾讯 realtime_quote 单位错标（P0）**：成交额漏 ×1e4（万元当元，差 1 万倍）、
  总市值/流通市值漏 ×1e8（亿当元）——上次仅修指数行情，个股行情漏网；北交所代码
  前缀误归 sz 致腾讯备源静默丢弃北交所，实测补 bj 前缀。
- **解禁日历吞错误**：lockup 双查询全败时伪装「无解禁」（独占源无降级，风险提示整体失真），
  改为双边全败抛出、单边失败保留部分数据 + 错误键。
- **anti_ban_client JSON 解析失败**：`return []` 伪装无数据 → 抛出。
- **baostock 登录失败/错误码**：伪装空表 → 抛出（北交所不支持等合法空表保留）。
- **access_log response_code 恒 0**：从 JSONResponse.body 提取业务码，审计列恢复价值。
- **NaN 穿透产出非法 JSON**：formatter.dict_to_json 递归清洗 NaN/Inf → null（此前
  `nan or 0` 拦不住 truthy 的 NaN，序列化出裸 `NaN`）。
- **generate_sdk 命名碰撞 / health_check 脚本过期 / pyproject http extra 缺 fastapi /
  README 引用不存在的 requirements.txt**：随审计修正。

### 升级指引（v3.6.0）

- **有破坏性变更**：10 个 MCP 工具 / 10 个 REST 端点已移除（清单见 Removed），依赖这些
  能力的调用方需迁移（期权/指数/互动/社融/LPR 等）；SDK 客户端方法名由 operationId
  命名改为路径命名（2.0.0），升级 SDK 后需按新方法名调用。
- 数据源行为变更：失败不再返回空结果而是报错/降级——下游如有「空表=正常」的判断需复核。
- 重启 WorkBuddy 托管的 MCP 进程与 HTTP 网关后生效。

---

## [3.5.2] - 2026-09-28

### Fixed

- `fetch_market_overview_tencent`（腾讯指数行情兜底源）成交额错标修复：腾讯字段 37 单位为万元
  （2026-09-28 实证 sh000001：80454370 万 = 8045.4 亿），原样标「成交额(元)」导致下游数值差 1 万倍。
  现 ×1e4 换算为真实元值出口，与本文件 `fetch_category_quotes_tencent` 的 `amount_wan*1e4` 口径对齐。

## [3.5.1] - 2026-09-22

**Bug fix**：修复 stdio 模式 MCP 启动崩溃。

### Fixed

- `__main__.py` 在 stdio 模式无条件 import `http_server`（其依赖 fastapi，属 http 可选依赖），
  该环境未安装 fastapi 导致 `ModuleNotFoundError`、MCP server 一启动即崩。
  现将 `parse_allowed_hosts` 的导入延迟到 `--http` 分支内加载，stdio 模式不再触碰 http 依赖。

---

## [3.5.0] - 2026-09-19

**正式发版**：REST API 阶段一（工单 01-13）+ 阶段二（工单 14-23）合并发版。
两阶段以 commit + push 到 master 保住成果（v3.4.0 阶段一、阶段二无独立版本号），本次合并一次性升 MINOR 到 v3.5.0 正式发版。

### Added — REST API 阶段一（双协议架构 + 44 端点）

- **双协议并存（Direction B）**：新增 44 个 `/api/v1/*` REST 端点 + 129 个 MCP 工具零回归，两者共享同一 service 层（契约一致）。
- **11 个 service 模块**（按业务领域抽纯函数层）：market / fund / price / company / financial / news / industry / indicator / diagnostic / write / metrics；MCP 工具改为薄包装（`json.dumps(service_result)`），REST 路由也薄包装（`envelope_ok(service_result)`）。
- **统一响应包裹** `{code, data, msg}`；错误码 40001/40401/50001/50002/50003；FastAPI 422 自动映射到 40001；新增 502 数据源不可达映射。
- **Pydantic 入参校验**：symbol 6 位 isdigit；period 枚举；look_back_days 范围。
- **REST 端点分布**：行情 4 + 资金 2 + 价格 3 + 公司 4 + 财务 8 + 新闻 3 + 板块 5 + 指标 4 + 诊断 3 + 写操作 7 + 指标导出 2。
- **Prometheus 指标**（10 项）：requests_total / request_duration_seconds(Histogram) / errors_total / data_source_health / data_source_latency_seconds / slow_queries_total / gateway_uptime_seconds / tools_registered / cache_hits_total / cache_misses_total。
  - FastAPI 中间件自动计数（每次请求记录 method/path/code/duration；超 `TRADEX_SLOW_QUERY_MS` 阈值写慢查询日志）。
- **监控看板**（`GET /dashboard` HTML）：商务风格、暗色模式、响应式、手机竖屏友好；JS 每 30s fetch `/api/v1/metrics/json` 更新 DOM；fetch 失败顶部 banner 报错。
- **写操作**（本地文件存储，阶段一不引入数据库）：策略 `data/written/strategies/{毫秒id}.json` 原子写；自选股 `data/written/watchlist.json` 原子替换、去重。

### Added — REST API 阶段二（可观测性 + 并发安全 + 接入友好）

- **数据源健康指标实时化**（工单 14）：SmartRouter 每次路由成功/超时/异常自动上报 `record_data_source()` 到 Prometheus；埋点失败安全（异常不影响路由）。
- **慢查询日志读取端点** `GET /api/v1/metrics/slow-queries`（工单 15）：结构化数组；边界处理（文件不存在返空、超 10MB 只读尾部 100KB、非法行静默跳过）。
- **端点性能聚合 QPS/P50/P95/P99**（工单 16）：内存滑动窗口（默认 1000 条）+ 纯 Python 最近秩线性插值（不依赖 numpy）；`/api/v1/metrics/json` 新增 `endpoint_breakdown`；Dashboard 新增端点性能表。
- **访问日志查询端点** `GET /api/v1/access-log`（工单 19）：支持 `limit` / `path` 前缀过滤；数据源是中间件双写的 SQLite `access_log` 表。
- **访问日志中间件（双写）** `AccessLogMiddleware`（工单 19）：每个请求同时写 SQLite（结构化查询）+ 文件 JSON Lines 审计；建 `access_log` 表 + 2 索引；中间件注册顺序保证被限流请求仍经访问日志。
- **令牌桶三层限流**（工单 20）：全局 600 / 单 IP 60 / 单端点 120 req/min；超阈值返 HTTP 429 + envelope `code=42901` + `Retry-After` header；本机回环白名单。
- **TypeScript + Python 双语言 SDK**（工单 21+22，降级方案）：精简生成器 `scripts/generate_sdk.py` 从 `/openapi.json` 解析端点自动生成；降级原因：本机无 Java/Docker，openapi-generator-cli 跑不起来。

### Changed

- **写操作存储从 JSON 切换为 SQLite（WAL 模式）**（工单 17+18）：
  - 表 `strategies` / `watchlist`，主键 `{毫秒时间戳}-{线程ID}-{随机4位}` 杜绝高并发冲突。
  - 写入用 `BEGIN IMMEDIATE`；连接管理改用 `_cursor()` 上下文管理器显式 close。
  - **首次启动自动迁移**：发现旧 JSON 文件自动导入 SQLite，原文件改名 `.migrated`，写 `data/migration.log`（幂等）。
- **Prometheus `record_endpoint_call()` 与中间件集成**（工单 16）：`_collect_metrics` 中间件每次请求都调；错误码 `record_request` 也记录 429。
- **`_bootstrap()` 改为惰性 + 模块级锁 + 标志位**：避免模块加载时污染真实数据（测试 fixture 可重置）。

### Fixed

- **Windows 临时目录清理 PermissionError**（工单 18）：sqlite3 `with conn` 只 commit 不 close，导致 WAL 文件被占用；新增 `_cursor()` contextmanager 显式 close + `gc.collect()`。
- **SQLite "database is locked"**（工单 18）：`init_schema()` 内执行 PRAGMA 会并发争锁；改为独立 `setup_conn` 一次性设置。
- **迁移 "no such table: watchlist"**（工单 18）：`migrate_from_json` 漏调 `init_schema()`；改为先建表再迁移。
- **并发 UNIQUE 冲突**（工单 18）：毫秒时间戳同毫秒撞主键；ID 加 `-{threading.get_ident()}-{random.randint(0,9999)}` 后缀解决。
- **TS SDK README f-string 花括号误解析**（工单 21）：`{ TradexClient }` 被 Python f-string 当表达式；改字符串拼接 parts 列表。

### Architecture Decisions

- **Direction B 双协议并存**：MCP 和 REST 共存，共享 service 层（而非独立 REST 服务）。
- **MCP 零回归红线**：129 个 MCP 工具行为不变，每个工单完成后都验证 `tools=129` 不变。
- **service 层薄抽取策略**：数据获取类直接抽纯函数；编排器类复用 tools 顶层辅助函数（避免大改引入回归）；指标类底层已是模块级纯函数直接调用。

### Testing

- 阶段一共 12 个测试文件约 150 用例；阶段二新增约 70 用例（数据源指标 6 + 慢查询 5 + 端点性能 8 + 写操作 12 + 迁移 3 + 并发 5 + 访问日志 7 + 限流 13 + SDK 15），全通过。
- 全量回归 **703 passed / 3 failed（test_industry_rest 联网波动，单独跑全过）/ 7 skipped**。
- 契约一致性：每个工单用 curl 抽查对应 REST 端点返回真实数据 + MCP 工具无回归。

### 升级指引

- 无破坏性变更；既有 MCP 配置无需修改。
- REST 端点默认开放（与 MCP 同端口）；如需关闭可用反向代理白名单 `/api/v1/*`。
- `data/written/` 已在 `.gitignore` 的 `data/` 下覆盖。
- 写操作存储已升级为 SQLite WAL，首次启动自动从旧 JSON 迁移。

---

## [3.3.18] - 2026-09-18

### Fixed — 根因修复 MCP 频繁断连（P0）

- eltdx 3.x Rust 内核（pyo3 native）panic 抛出 `PanicException`（继承 `BaseException`，不被 `except Exception` 捕获），穿透 `SmartRouter.route()` 与 `_safe_call` 杀穿 anyio 事件循环导致 MCP server 干净退出，WorkBuddy 报 `-32000 Connection closed` 且永不重连。触发条件为 v3.3.2 的 8 线程池并发 × v3.3.13 的 eltdx Rust 内核单例（native 非线程安全间歇 panic）。

### Changed — 三层防御（不降级 eltdx）

- **L1** `smart_router.route()`：新增 `except BaseException` 统一兜底按源失败降级；`KeyboardInterrupt`/`SystemExit`/`asyncio.CancelledError` 放行（不吞进程/协程取消语义）。
- **L2** `eltdx_fetchers._NativePanicShield`：全局互斥锁序列化所有 native 调用 + `BaseException→RuntimeError`；`_get_client()` 返回代理，40+ 调用点零改动。
- **L2b** `eltdx_stream`：常驻流第二裸 client 同包盾（共享互斥锁）。
- **L3** `composite_analysis._safe_call`：`except BaseException` 双保险。

### Added

- `tests/test_baseexception_shield.py` 14 条回归测试（先红后绿）。

### 验证

- `pytest -m "not network"`：471 passed / 0 failed。
- 真实 eltdx 10 线程并发零 panic 逃逸；stdio 启动压测 5/5。
- 端到端 `analyze_stock_comprehensive(600519)` 1.6s 完整返回。

---

## [3.3.16–3.3.17] - 2026-09-15（合并批次：依赖约束 + 数据正确性修复）

> 两次同日 PATCH 发版合并。

### Fixed（v3.3.17 依赖与稳定性）

- **`mcp>=1.0.0` 无上限约束（P0，新环境安装必炸）**：mcp 2.x 已移除 `mcp.server.fastmcp.FastMCP`；改为 `mcp>=1.0.0,<2`（pyproject + requirements 两处）。
- **`WS_PORT` 非数字在 import 期崩服务**：改用 `_get_env` 容错转换。
- **requirements.txt 缺 3 个运行时依赖**：`requests`/`stockstats`/`python-dotenv` 补齐。
- **pytest 未来兼容**：class-scoped fixture 由类内实例方法迁至模块级。
- 降级链吞错加日志（10 处）：单源失败属设计预期，debug 级不刷屏但留痕。

### Fixed（v3.3.16 数据正确性修复）

- **机构持仓列错位（影响复盘「机构持仓」章节）**：akshare `stock_report_fund_hold` 按位置硬编码列名，上游东财字段顺序改版导致每列语义全错；改用 `fetch_fund_hold_direct` 绕开 akshare 直取上游 datacenter 按字段名映射；加列错位守卫（`股票代码` 必须全 6 位数字否则抛错）。
- **`get_fund_hold()` 无参调用稳定超时（P1）**：基金持仓 5311 行 ≈ 17s 超过默认单源超时 12s；新增 `_FUND_HOLD_ROUTE_TIMEOUT = 40.0` 单独放宽。
- **退役已永久失效的 `index_news_sentiment` 旧主源**：chinascope 上游已死（返回 HTML 非 JSON），每次调用白失败污染健康分；改用乐咕乐股 `legu_activity` 主源 + 同花顺涨跌分布 `ths_distribution` 备源。

### Changed

- 数据源矩阵规模 101 → 102（新增 `em_zlsj_direct`）；MCP 工具数 129 不变。
- `fund_hold` 由单源升为双源；`fund_hold` 的 `hold` 分支直接 raise 不再兜底返错标数据。

### 验证

- `pytest -m "not network"`：457 passed / 0 failed。
- `get_fund_hold(symbol="基金持仓")` 实测 5311 行、`股票代码` 列 5311/5311 全 6 位数字、0 错位。

---

## [3.3.13–3.3.15] - 2026-09-14（合并批次：上游升级 + 数据源健壮性 + 列错位前置修复）

> 三次同日连续 PATCH 发版，按「合并临近日期的连续发版」原则合并。

### Changed（v3.3.13 上游依赖跨大版本升级）

- **eltdx 2.0.2 → 3.2.2（major，Rust 重写内核）**：3.x 改为 Rust 强类型 + `cp310-abi3` native wheel；tradex 用到的接口面实测无差异。
- **akshare 1.18.91 → 1.18.94（patch）**。
- 数据源看板确认 90 个数据源全健康，两依赖 `has_update=false`。

### Fixed（v3.3.13 兼容性）

- eltdx 3.x 移除 `client.bars.all()`：`fetch_full_kline` 迁移至 `client.bars.get(..., all_pages=True)`。
- eltdx 3.x 移除 `client.helpers.adjusted_kline()`：`fetch_adjusted_kline` 迁移至 `client.bars.get(..., adjust="qfq"/"hfq")`。
- **`fetch_full_kline` 跨页乱序**：分页顺序「最近→更早」，直接拼接使 6389 根 K 线全局乱序；按 `time.timestamp()` 重排。
- **`start_dashboard.bat` 两处缺陷**：解释器探测错误（命中裸解释器未装 tradex）+ 端口未传递；修复后按「项目 .venv → WorkBuddy 托管 → PATH」顺序探测，导出 `TRADEX_DASHBOARD_PORT`。

### Added（v3.3.14 单源类型独立备源）

- 4 个单源类型补独立备源（均选**非东财**厂商）：`company_info` ← 巨潮资讯、`financial_stmt` ← 新浪财经、`valuation` ← eltdx F10、`industry_data` ← 同花顺。
- 数据源矩阵规模 90 → 94；MCP 工具数 129 不变。

### Fixed（v3.3.14 降级链修复）

- **akshare 备源 period 未归一化导致降级链断裂**：eltdx 认 `day/week/month`，akshare 认 `daily/weekly/monthly`；新增 `_normalize_ak_period()` 反向归一化。
- **`HTTP_PROXY=""` 拦不住系统代理**：`requests.getproxies()` 空环境变量会回退读 Windows 注册表代理，国内数据源被 Clash 拦截；显式设 `NO_PROXY=*` 短路注册表读取。
- **`_bar_sort_key` 静默降级污染回测首行**：收窄异常捕获，命中返 `float('inf')` 排末尾 + 记 warning 日志。

### Added（v3.3.15 补 7 个独立备源）

- 7 个类型补独立备源（避免同生共死）：`baidu_economic_calendar` / `baidu_trade_notify` / `hot_rank` / `hot_search` / `xueqiu_hot` / `index_news_sentiment` / `industry_comparison`。
- 数据源矩阵规模 94 → 101；数据类型 78 不变；MCP 工具数 129 不变。

### Fixed（v3.3.15 静默数据丢失）

- **`fetch_fund_hold_data` 默认日期恒空表**：Q2/Q3 算出 `20260631` 这类不存在日期；改用 `_prev_quarter_end()` 真实月末（实测修复后返 5311 行）。
- **8 个 fetch_fn 静默吞异常**：`except Exception: return pd.DataFrame()` 让 SmartRouter 把「上游挂了」判定为「成功返空表」—— 既不降级也不计健康度；改为 `raise`。
- **`fetch_index_news_sentiment` 的 SSL 兜底从未生效**：原 patch urllib 但 akshare 内部走 requests；改 requests 层注入后发现上游已永久失效，故改用乐咕乐股（v3.3.16 完成迁移）。
- **`industry_comparison` 同生共死**：主源 `em_push2` 与备源 akshare 同属东财 push2 族同时死；补同花顺 `ths_flow` 作跨上游备源。

### 验证

- `pytest -m "not network"`：450 passed / 0 failed（基线 418 + 新增 32）。
- 联网冒烟实测：`fund_hold` 5311 行（修复前恒空）、`index_news_sentiment` 降级 legu_activity 12 行、`industry_comparison` 降级 ths_flow 20 行（主备双源同时失败被救回）。

---

## [3.3.12] - 2026-09-08

### Added — HTTP 网关原生支持（免 supergateway）

- **`python -m tradex --http` 统一 HTTP 网关**：单端口同时提供三种端点：
  - `POST /mcp` — Streamable HTTP 主端点（MCP 2025 新标准传输，新版 Dify / LangChain / Claude 远程客户端首选），基于 mcp SDK 原生 `streamable_http_app()`。
  - `GET /sse` + `POST /messages/` — legacy SSE 兼容端点。
  - `GET /health` — 轻量健康检查，不触发数据源网络探测。
- **Host 校验可配（DNS rebinding 防护）**：新增 `apply_transport_security()` + CLI `--allowed-hosts` / env `MCP_ALLOWED_HOSTS`。

### Fixed

- docker-compose healthcheck 探测 `/mcp` 在 SSE transport 下必 404 → 改探测 `/health`。

### 验证

- 手工 E2E：官方 mcp Python client 完整会话（initialize → list_tools=129 → 真实调用 health_check）。
- 新增 `tests/test_http_server.py`；全量 398 passed / 0 failed。

---

## [3.3.10–3.3.11] - 2026-09-07（合并批次：双源合一 + P2 技术债全清）

> 两次同日发版合并。

### Changed（v3.3.11 P2 技术债全清）

- **指标算法单一实现收敛**：MACD/KDJ/RSI/BOLL/ATR/MA/EMA 收敛到 `technical_indicators.py` 模块级函数，`signal_generation.py` 删 4 组重复实现改复用同一实现。
- **EMA 种子对齐通达信**：递归首值改 X[0]，输出自首根起全有效。
- **K 线缓冲真正保留**：`_load_ohlcv` 与 `get_technical_indicator` 不再截断预热缓冲（look_back_days+60）。
- **eltdx period 归一化**：`daily/weekly/monthly → day/week/month`，消除命名不符导致主源静默降级 akshare。
- **eltdx_stream 代理清理改连接级**；**版本比较语义化**（数字元组比较）；**市场代码识别鲁棒**（含北交所 920）；**删死代码** `utils/fallback.py`。

### Changed（v3.3.10 双源合一 + 深度体检修复）

- **astock_signals 双源合一**：独立仓 `Claw/astock_signals/` 退役，`tradex/src/astock_signals/` 成为唯一主源 v1.1.1。
- **P0 计算修复**：`_downside_volatility` 改用标准下行偏差算法（原 Sortino 分母系统性算错）；全正收益策略 Sortino 返回 inf。
- **P1 修复**：可转债/ETF/北交所交易所判定、逐笔方向（eltdx 真实字段 `side` 替代不存在的 `buy_or_sell`）、SmartRouter 故障源半开探测自愈、东财限流加锁。
- **仓库卫生**：删根 `src/` 空壳、`cn-financial-mcp/` 僵尸目录、串仓测试；修复 pytest ImportPathMismatchError。
- 全量 357 passed / 0 failed；工具数断言 127→129。

---

## [3.3.9] - 2026-08-18

### Added — 数据源扩充 + 本地数据 + 全局直连

- **全局直连**：`__init__.py` import 时清代理环境变量，国内数据源一律直连。
- **东财限流防封**：新增 `em_client.py` 统一请求入口（间隔≥1s + 随机抖动 + 会话复用）。
- **东财 slist 板块归属**、**同花顺数据源**（4 个零鉴权接口）、**通达信本地数据**（读 vipdoc .day/.lc5 二进制）。
- 新增 `get_local_kline` / `get_local_minute` MCP 工具（读本地日线/分钟线）。
- 工具数 127 → 129。

---

## [3.3.7–3.3.8] - 2026-08-14（合并批次：eltdx 2.0 大规模接入）

> eltdx 2.0 第一梯队（S+A 级）+ 第二梯队（B 级）两次同日发版合并。

### Added（v3.3.7 第一梯队 S+A 级，19 个工具）

- **S 级（推送/盘口）**：新增 `eltdx_stream.py` 常驻连接管理器；`eltdx_get_depth`（五档盘口快照）、`eltdx_stream_health`。
- **A 级（9 个数据域）**：`eltdx_get_security_codes` / `eltdx_get_minute_history` / `eltdx_get_buy_sell_strength` / `eltdx_get_today_ticks` / `eltdx_get_opening_match` / `eltdx_get_full_kline` / `eltdx_get_adjusted_kline` / `eltdx_get_stock_profile` / `eltdx_get_shortline_indicators` / `eltdx_get_finance_batch` / `eltdx_get_special_limits` / `eltdx_get_finance_report` / `eltdx_get_dividend_financing` / `eltdx_get_company_news` / `eltdx_get_northbound_holding` / `eltdx_get_stock_topics` / `eltdx_get_topic_stocks` / `eltdx_get_auction_data`。
- 工具数 101 → 121。

### Added（v3.3.8 第二梯队 B 级，6 个工具）

- `eltdx_get_category_quotes`（分类行情涨幅/成交额/封单榜）、`eltdx_get_trading_day`、`eltdx_get_opening_match_history`、`eltdx_get_capital_changes`、`eltdx_get_special_limits_scan`、`eltdx_get_f10_extra`（F10 通用入口覆盖估值/题材/盈利预测等）。
- 工具数 121 → 127。

### 决策

- C 级（服务器文件/连接心跳/旧接口/底层万能口）按老板指示不接入。

---

## [3.3.6] - 2026-08-14

### Changed — 上游依赖升级

- **eltdx 1.2.0 → 2.0.2（major breaking change）**：2.0 移除旧式 `client.get_quote()` 等接口，统一为模块化 API；`fetch_realtime_quote` 迁移至 `client.helpers.full_quotes()`。
- **akshare 1.18.81 → 1.18.91**。

---

## [3.3.3–3.3.5] - 2026-08-13–14（合并批次：盘后复盘数据缺失根因修复 + 量能对比）

> 三次连续 PATCH 发版合并。

### Added（v3.3.4 量能对比）

- 新增 `get_index_volume_compare(days=6)` MCP 工具：返回三指数近 N 日成交额序列（亿元），供盘后复盘量能对比柱状图。
- 新增数据源 `fetch_index_daily_amount`（腾讯接口含成交额字段）。

### Fixed（v3.3.5 量能对比成交额为 null）

- `get_index_volume_compare` 主源走腾讯只返成交量无成交额；改主源为东财 push2his 历史K线直连（字段 f57=成交额），腾讯降级为备源。

### Changed（v3.3.3 撤销逐笔方案 + 提示词去逐笔）

- 撤销 D(P1) 逐笔盘后数据方案：eltdx 收盘后服务器关闭数据窗口、本地无缓存、盘中录制会占资源影响实盘。
- `eltdx_fetchers.fetch_tick_data` 回退至纯实时取数；盘后复盘提示词 v3.6 去逐笔要求。

### Fixed（v3.3.2 盘后复盘「多个数据缺失」根因修复，5 类）

- **A(P0) 指数代码解析错乱**：`utils/symbol.py` 新增指数代码白名单，`sh000001` 等不再误判成股票。
- **C(P0) 慢源挂起卡死 MCP**：SmartRouter `route()` 新增 timeout（默认 12s）线程池包裹；`composite_analysis._safe_call` 同步函数改 `run_in_executor + asyncio.wait_for(30s)`。
- **B(P1) 北向资金停更**：`get_northbound_flow_json` 新增「多日数值一致」检测，冻结值标 `discontinued` 并提示「已停止披露」。
- **E(P2) 自动化配置漂移**：盘后复盘自动化 prompt 从 v3.5 模板改为引用 v3.6。

---

## [3.3.0–3.3.1] - 2026-08-03（合并批次：新闻资讯大扩充 + 代理穿透修复）

> 两次同日发版合并。

### Added（v3.3.0 新闻资讯数据源扩充，9 个新源 + 9 个新工具，工具数 90→99）

- 百度经济日历 / 百度交易提醒 / 指数新闻情绪 / 期货新闻 / 新浪财经 / 百度热搜 / 东财人气榜 / 雪球热度 / 机构持仓。
- 同花顺问财可选依赖（pywencai + IWENCAI_API_KEY）。
- 数据类型从 27 增至 38 个。

### Fixed（v3.3.1 代理穿透修复，P0）

- 4 只股票 `get_money_flow` 用 curl_cffi 直连绕过系统代理，修复 ProxyError。
- `get_realtime_quote` 外围行情代理失败 P0 修复：腾讯接口强制直连。
- `get_company_announcements` 公告过滤 P0 修复：`_resolve_org_id` 兼容带 SH 前缀的代码。
- `get_financial_calendar` date 过滤失效修复。
- **astock_signals 合并**：独立包源码合并到本仓库 `tradex/src/astock_signals/`，统一版本管理。

---

## [3.2.0] - 2026-08-03

### Added — 新闻资讯增强：3 个直连数据源

- `em_news_direct`（东财 search-api-web JSONP 直连）、`cls_telegraph`（财联社实时电报）、`cninfo_direct`（巨潮官方全量公告）。
- 新增 `get_telegraph_news`（第 90 个工具）— 全市场实时财经快讯。
- 数据类型从 25 增至 27。

---

## [3.1.0–3.1.4] - 2026-08-02（合并批次：改名重构 + SmartRouter 主源修复 + 死代码清理）

> 五次同日连续发版合并（含 3.1.0 重大改名重构）。

### BREAKING CHANGES（v3.1.0）

- 项目改名：`trader-finance-hub` → `tradex-hub`，Python 包 `cn_financial_mcp` → `tradex`，GitHub 仓库名同步。
- astock_signals 独立成包：从 `tradex-hub/src/astock_signals/` 独立为 `trae_projects/astock_signals/`。
- 所有 L1 工具走 SmartRouter（不再直接 import akshare/eltdx）。
- eltdx 升为行情类第一主源（实时/历史K线/分时），akshare 降为备用。
- MCP 工具入口 `python -m cn_financial_mcp` → `python -m tradex`。

### Added（v3.1.0）

- 数据源看板 `get_data_source_dashboard`（JSON + HTML 单页）。
- SmartRouter 独占源标记 `exclusive=True`（集合竞价/逐笔/F10/涨停归因等 6 个独占源不降级）。
- data_sources 数据源层：25 数据类型 34 源注册。
- HTTP 防封参数环境变量化：EM_RATE_LIMIT_INTERVAL / EM_JITTER_MIN / EM_JITTER_MAX / EM_MAX_RETRY。
- 工具数 88 → 89（+1 看板工具）。

### Fixed（v3.1.3 P0 SmartRouter 主源永远失败）

- **根因**：`SmartRouter.route(**kwargs)` 原样转发参数，但 eltdx 用 `code=`、akshare/http 用 `symbol=`，传 `symbol=` 时 eltdx 收到 `code=""` 失败，SmartRouter 一直降级到 akshare 全量快照（14s vs eltdx 200ms）。所有 fetcher 同时接受 `symbol` 和 `code` 内部归一化。
- **eltdx KlineBar 字段映射错误**：`date` 实际是 `time`、`volume` 实际是 `volume_lots`。

### Fixed（v3.1.4 P1）

- eltdx realtime_quote 语义不完整：改用 `client.get_quote()` 获取真正 `QuoteSnapshot`（含涨跌幅/涨跌额/昨收/内外盘/现手）。
- 装饰器注册机制死代码导致 `health_check`/`list_all_tools` 误报：改为从 `mcp.list_tools()` 取工具列表。
- architecture.md 文档与代码不符：改为实际 4 个 fetchers 模块结构。
- `_client_lock` 线程安全：布尔值改 `threading.Lock()` 双重检查。

### Removed（v3.1.2）

- 删除 `src/` 目录（v2.x 遗留死代码）：`src/__init__.py` 链式依赖已删的 `eltdx_provider`；`src/data_manager.py` / `src/market_analyzer.py` 功能已被 tradex 包替代。
- 删除所有 `sys.path.insert` hack（8 个文件）。

---

## [3.0.0] - 2026-08-01

### BREAKING CHANGES — 三层架构确立

- 版本号统一：tradex v2.5.1 → v3.0.0，astock_signals v0.4.0 → v1.0.0，新增 VERSION 文件作为单一事实来源。
- 模块激活：smart_router / tick_store / ws_server 从"独立僵尸"变为"主流程组件"。
- 代码重复消除：删 `utils/em_client.py`，统一用 `astock_signals.anti_ban_client`。
- 文件拆分：signal_data.py 拆分为 5 个子模块。
- 安全默认值：MCP_HOST 默认 0.0.0.0 → 127.0.0.1（防公网暴露）。

### Added

- **L2 计算引擎层**：technical_indicators（6 工具）、performance_metrics（2 工具）。
- **L3 决策支持层**：signal_generation（3）、factor_analysis（2）、stock_screening（2）、diagnostics（4）、composite_analysis（3）、analysis_engine（1）。
- smart_router 接入数据源自动选择；tick_store 接入 eltdx_get_ticks 落盘；ws_server 可选推送。

### Fixed

- em_client.py 与 anti_ban_client.py 代码重复导致节流计数分裂。
- anti_ban_client.em_get 锁内 sleep 高并发阻塞。
- MCP_HOST 默认 0.0.0.0 公网暴露风险。
- architecture.md 严重过时（v2.3.0）；README 工具数不一致（80 vs 实际 88）。

---

## [2.5.0–2.5.1] - 2026-07-26 ~ 08-01（合并批次：智能决策中台升级 + eltdx K线接入）

### Added（v2.5.0 智能决策中台，15 个新工具，工具数 65→80）

- **P0 技术指标计算模块**（6 个）：calculate_ma_ema / calculate_macd / calculate_kdj / calculate_rsi / calculate_boll / calculate_atr。
- **P0 绩效指标计算模块**（2 个）：calculate_performance（21 项指标）、list_performance_metrics。
- **P1 信号生成模块**（3 个）：generate_trading_signal（5 级信号 + 评分 + 多指标组合）、scan_stocks_for_signals、validate_signal_quality。
- **P2 因子分析模块**（2 个）：calculate_factor_score（5 类 22 因子 Z-Score 标准化）、get_factor_catalog。
- **P2 条件选股模块**（2 个）：screen_stocks（5 类 30+ 条件 AND 组合）、get_screening_conditions。
- 定位升级：从「数据中台」升级为「智能决策中台」；新增 L2 计算引擎层和 L3 决策支持层。

### Added（v2.5.1 eltdx K线接入）

- 新增 `KlineBar` / `KlineData` 数据类 + `get_kline()` 方法（通达信 TCP 协议直连）。

---

## [2.4.0] - 2026-07-23

### Fixed — 6 个核心接口失败修复

- get_money_flow：改用东财 push2 直连 API，保留 AKShare 兜底。
- get_market_overview：改用新浪财经主源，东财兜底。
- get_sector_fund_flow：增加同花顺作为备用数据源。
- get_technical_indicator：K 线数据源增加腾讯备用。
- get_north_bound_flow：添加日期排序确保最新数据在前。
- get_margin_trading：增加东财市场汇总接口作为主源。
- 新增 `em_client.py` 东财防封客户端；工具数 61 → 65（+3 涨停板工具）。

---

## [2.3.0–2.3.2] - 2026-06-24 ~ 29（合并批次：ETF/可转债/智能路由 + 文档修复）

### Added（v2.3.0 三大模块 + 智能路由，工具数 57→61）

- **ETF 数据模块** `astock_signals/etf.py`：实时行情 / 历史 K 线 / ETF 列表。
- **可转债数据模块** `astock_signals/convertible_bond.py`：实时行情 / 价值分析 / 比价表 / 详情。
- **智能路由引擎** `astock_signals/smart_router.py`：健康评分 / 自动降级 / 延迟感知 / 故障隔离。
- **Tick 存储** `astock_signals/tick_store.py`：SQLite WAL 模式 / 分表 / 去重。
- **WebSocket 推送** `astock_signals/ws_server.py`：行情/异动/tick 按代码订阅。
- 新增 4 个 MCP 工具：`get_etf_realtime_data` / `get_etf_kline_data` / `get_cb_realtime_data` / `get_cb_value_analysis_data`。
- Router 新增 3 个 CLI 命令：`etf` / `cb` / `tickstore`；69 个 pytest 用例全过。

### Fixed（v2.3.1 文档与代码不一致）

- README 版本/工具数与代码不一致（57→61）；architecture.md 严重过时全面更新；signal_data.py 注释不一致；astock_signals 模块清单不全（11→14）；测试用例更新。

### Changed（v2.3.2）

- 清理 workbuddy 遗留路径；删除 `.workbuddy/` 目录；更新 `config/mcp-servers.json`；新增 `limit_up_board.py` 涨停板分析模块。

---

## [2.1.0–2.2.0] - 2026-06-22 ~ 23（合并批次：信号数据模块移植）

> 两次相邻日期发版合并。

### Added（v2.2.0 4 个信号模块，工具数 53→57）

- `astock_signals/northbound.py` 北向资金流向（同花顺 hsgtApi + 本地 CSV 缓存）。
- `astock_signals/fund_flow.py` 个股资金流向（东财 push2 实时 + push2his 历史 20 天）。
- `astock_signals/dragon_tiger.py` 龙虎榜席位明细（东财 datacenter + 机构动向）。
- `astock_signals/industry.py` 行业横向对比（东财 push2 行业排名）。
- 新增 4 个 MCP 工具；一主一备架构落地（AKShare 主力源，astock_signals 东财直连备用）。

### Added（v2.1.0 astock_signals 移植 + 6 工具，工具数 47→53）

- `anti_ban_client.py` 东财 HTTP 防封限流（Session 复用 + 串行限流 + 随机抖动）。
- `hot_money.py` 涨停归因（同花顺 editorial，含主题频次）。
- `lockup.py` 限售解禁日历（东财 datacenter）。
- `concept.py` 个股概念/行业/地域板块归属。
- `indicators.py` 13 种技术指标（MACD/RSI/Boll/ATR/KDJ/MFI 等，stockstats 引擎）。
- 新增 6 个 MCP 工具：`get_hot_stocks` / `get_lockup_expiry` / `get_concept_attribution` / `get_profit_forecast` / `get_technical_indicator` / `list_technical_indicators`。

### Fixed

- `get_profit_forecast` 从 `pd.read_html`（JS 渲染失败）改为正则精准匹配 `<thead>/<tbody>`。

---

## [2.0.0] - 2026-06-01

### Added — eltdx 通达信行情协议集成

- 集成 eltdx 通达信行情协议，提供独有数据源（集合竞价 / 逐笔成交 / F10 资料）。
- 新增开盘前分析模块、资金流向分析模块、个股筛选模块。
- 更新数据源矩阵和 CLI 命令。
- eltdx 集成版本 1.0.2；竞价数据延迟 ~114ms、逐笔 ~150ms、F10 ~200ms。

### Changed

- 智能路由策略：独有数据类型（竞价/逐笔/F10）固定使用 eltdx。
- 数据源评分模型考虑独有数据源不可替代性。

---

## [1.0.0] - 2026-05-01

### Added — 初始版本发布

- 多源 MCP 数据聚合平台架构；智能路由系统（trader-data-router）。
- 本地知识库（SQLite + 语义搜索）；定时任务系统；统一 MCP 协议层。
- 支持通达信 MCP、Wind MCP、东财 MCP、腾讯接口。
- 全市场综合分析引擎（market_analyzer.py）；新闻聚合引擎（4 源聚合）。
- 同花顺数据集成（29 个 THS 函数）。
- 分析模型：四象限、信息熵、情绪时钟。
- CLI 命令行工具；完整项目文档和使用示例。
- Apache-2.0 开源许可证。
- Python 3.10+ 兼容；MCP 协议 1.0 支持。
