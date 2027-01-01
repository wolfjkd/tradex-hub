<div align="center">

# tradex-hub

**AI 金融智能决策中台**

为 AI Agent 提供统一的 **A 股数据 + 量化计算 + 决策支持** 接口

</div>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13+-blue.svg" alt="Python"/>
  <img src="https://img.shields.io/badge/MCP-1.0-green.svg" alt="MCP"/>
  <img src="https://img.shields.io/badge/REST-90-blue.svg" alt="REST"/>
  <img src="https://img.shields.io/badge/Tools-202-orange.svg" alt="MCP Tools"/>
  <img src="https://img.shields.io/badge/Endpoints-90-blue.svg" alt="REST Endpoints"/>
  <img src="https://img.shields.io/badge/License-Apache--2.0-yellow.svg" alt="License"/>
  <img src="https://img.shields.io/badge/Version-3.13.0-blue.svg" alt="Version"/>
</p>

---

## 项目介绍

tradex-hub 是一个**本地运行的金融数据中台**，把分散在多个数据源（通达信、腾讯财经、东方财富、同花顺、新浪、巨潮、财联社、AKShare 等）的 A 股数据，统一封装成 **202 个 MCP 工具** + **90 个 REST 端点**（2026-11-30 实跑对齐），供 AI Agent（WorkBuddy / Claude Code / Cursor / Dify / LangChain）和前端看板（TradeX）一站式调用。

**核心定位**：让 AI Agent **不用关心数据从哪儿来、怎么反爬、怎么降级** —— 只管调一个统一接口，tradex-hub 自动选最优数据源、自动健康检查、自动故障隔离。

### 核心能力

| 能力 | 说明 |
|------|------|
| **统一接入** | 一套接口同时服务 MCP 客户端（AI Agent）和 HTTP 客户端（看板/前端），共享同一业务逻辑层 |
| **多源融合** | 125 个数据类型，170 个数据源注册（80+ 上游），按封禁风险分梯队，自动降级 |
| **量化计算** | 技术指标（MACD/KDJ/RSI/BOLL）、绩效指标、多因子分析、条件选股 |
| **决策支持** | 交易信号生成、综合诊断（个股/市场/技术）、龙虎榜、涨停揭秘 |
| **实时盯盘** | eltdx 通达信协议常驻连接，五档盘口准实时推送 |
| **可观测性** | Prometheus 指标、监控看板、数据源健康表、端点 P95 性能、慢查询日志 |
| **短线数据底座** | 开盘啦 KPL（涨停复盘/情绪/板块/竞价，免鉴权直连）+ 东财四池 + 15:35 收盘定稿落库 + 题材轮动 |
| **问财自然语言** | 同花顺问财 WAP 通道（自建，rsh 解锁单请求 2000 行），涨停归因/条件筛选 |
| **MCP 工具治理** | 工具可见性 profile（黑名单），CLI / hub 数据看板 / TradeX 看板三入口一键启停，三方同源 |
| **接入友好** | 三层令牌桶限流 + 访问日志双写 + TypeScript / Python 双语言 SDK |

### 三层能力模型

```
┌────────────────────────────────────────────────────────────────┐
│  外部调用方                                                     │
│  ┌────────────────┐  ┌────────────────┐  ┌────────────────┐    │
│  │ MCP 客户端     │  │ REST 客户端    │  │ 浏览器看板     │    │
│  │ (AI Agent)     │  │ (前端/外部)    │  │ (/dashboard)   │    │
│  └────────┬───────┘  └────────┬───────┘  └────────┬───────┘    │
│           │                   │                   │             │
└───────────┼───────────────────┼───────────────────┼─────────────┘
            │                   │                   │
            ▼                   ▼                   ▼
┌────────────────────────────────────────────────────────────────┐
│  协议层（双协议并存）                                            │
│  ┌─────────────────────┐    ┌─────────────────────────────┐    │
│  │  MCP Server         │    │  FastAPI REST               │    │
│  │  202 个工具         │    │  90 个端点（/api/v1/*）      │    │
│  └──────────┬──────────┘    └──────────────┬──────────────┘    │
│             │                              │                    │
│             └──────────┬───────────────────┘                    │
│                        ▼                                        │
└────────────────────────┼────────────────────────────────────────┘
                         │
                         ▼
┌────────────────────────────────────────────────────────────────┐
│  Service 层（共享业务逻辑）                                      │
│  ┌──────┬──────┬──────┬──────┬──────┬──────┬──────┬──────┐     │
│  │market│price │fund  │compny│financ│news  │indstr│write │     │
│  └──┬───└──┬───└──┬───└──┬───└──┬───└──┬───└──┬───└──┬───┘     │
│     └──────┴──────┴──────┴──────┴──────┴──────┴──────┘         │
│                        │                                        │
└────────────────────────┼────────────────────────────────────────┘
                         ▼
┌────────────────────────────────────────────────────────────────┐
│  SmartRouter 全量路由层                                          │
│  ┌────────────────────────────────────────────────────────┐    │
│  │  对每个数据类型按梯队选最优源、健康评分、自动降级        │    │
│  └────────────────────────────────────────────────────────┘    │
│                                                                 │
│  数据源梯队                                                     │
│  ┌───────────────┐  ┌───────────────┐  ┌───────────────┐       │
│  │ 第一梯队      │  │ 第二梯队      │  │ 第三梯队      │       │
│  │ (不封 IP)     │  │ (低风险)      │  │ (限流防封)    │       │
│  │ eltdx / 腾讯  │  │ 同花顺 / 新浪 │  │ 东财 push2    │       │
│  │ 本地 vipdoc   │  │ 巨潮 / 财联社 │  │ push2ex       │       │
│  └───────────────┘  └───────────────┘  └───────────────┘       │
└────────────────────────────────────────────────────────────────┘
```

---

## 双协议并存架构

tradex-hub 同时暴露两个协议接口，**共享同一套业务逻辑**，调用方按需选择：

```mermaid
flowchart LR
    subgraph Caller["调用方"]
        A1["AI Agent<br/>(WorkBuddy / Claude)"]
        A2["前端看板<br/>(TradeX)"]
        A3["外部系统<br/>(Dify / LangChain)"]
    end

    subgraph Gateway["tradex-hub 网关 (端口 8000)"]
        B1["MCP Server<br/>202 个工具<br/>JSON-RPC over HTTP"]
        B2["FastAPI REST<br/>90 个端点<br/>统一包裹响应"]
        B3["监控看板<br/>/dashboard<br/>Prometheus /metrics"]
        B1 -.共享.- B2
        B2 -.共享.- B3
    end

    subgraph Service["Service 层（业务逻辑）"]
        C1["11 个领域模块<br/>market / price / fund /<br/>company / financial / news /<br/>industry / indicator /<br/>diagnostic / write / metrics"]
    end

    subgraph Router["SmartRouter"]
        D1["全量路由<br/>125 类型 / 170 源<br/>三梯队降级"]
    end

    A1 -->|tools/call| B1
    A2 -->|HTTP GET/POST| B2
    A3 -->|HTTP GET/POST| B2
    B1 --> C1
    B2 --> C1
    B3 --> C1
    C1 --> D1
```

| 协议 | 适用场景 | 接口形态 |
|------|----------|----------|
| **MCP** | AI Agent 对话式调用（工具描述可被 LLM 理解） | JSON-RPC over HTTP，202 个工具 |
| **REST** | 看板 / 外部系统 / 自定义脚本 | 标准 HTTP + JSON，90 端点，包裹响应 `{code, data, msg}` |

两个协议返回的数据**完全一致**（仅序列化差异：MCP 返 JSON 字符串、REST 返包裹 dict），契约严格对齐。

---

## SmartRouter 全量路由原理

SmartRouter 是 tradex-hub 的核心 —— 它让上层无需关心数据从哪个源来：

```mermaid
flowchart TD
    Q["业务层发起数据请求<br/>(如 get_realtime_quote)"] --> SR{"SmartRouter.route()"}
    SR --> Sel["按数据类型查路由表<br/>取出该类型的候选源列表（按梯队排序）"]
    Sel --> Try["尝试第一梯队源"]
    Try --> Health{"健康检查<br/>(近期成功率)"}
    Health -->|健康| Call["调用数据源"]
    Health -->|不健康| Next1["跳过，尝试下一候选"]
    Next1 --> Try2["尝试第二梯队"]
    Call --> Resp{"返回数据<br/>是否合法?"}
    Resp -->|合法| OK["✅ 返回数据<br/>上报健康 + 延迟"]
    Resp -->|异常/空| Fail["❌ 标记本次失败<br/>降级下一源"]
    Fail --> Try2
    Try2 --> Try3["尝试第三梯队<br/>(限流防封)"]
    Try3 --> Resp2{"成功?"}
    Resp2 -->|成功| OK
    Resp2 -->|失败| Err["抛出最后错误"]

    style OK fill:#90ee90
    style Err fill:#ffcccc
```

**梯队划分**（按封禁风险从低到高）：

| 梯队 | 数据源 | 特征 |
|------|--------|------|
| **第一梯队** | eltdx（通达信协议） / **tdx_mcp（通达信官方 MCP，可选）** / **tq（通达信 TQ 本地源，需客户端运行）** / 腾讯财经 HTTP / 本地 vipdoc | 不封 IP，可高频调用 |
| **第二梯队** | 同花顺 / 新浪 / 巨潮 / 财联社 | 低风险，正常调用即可 |
| **第三梯队** | 东财 push2 / push2ex / slist | 高封禁风险，仅用于独有数据，自动限流（间隔 ≥1s + 随机抖动） |

---

## 安装

### 环境要求

- Python 3.13+
- 网络可访问国内 A 股数据源（eltdx 协议、HTTP 接口；代理仅给 GitHub 用，国内数据源必须直连）

### 快速开始

```bash
git clone https://github.com/wolfjkd/tradex-hub.git
cd tradex-hub

# 创建虚拟环境
python -m venv .venv
.venv\Scripts\activate    # Windows
# source .venv/bin/activate  # Linux/macOS

# 安装依赖（可编辑安装，含 http 网关 extras）
pip install -e "tradex[http]"

# 启动网关（HTTP 模式，默认 8000 端口）
python -m tradex --http
```

启动后访问：
- 监控看板：http://127.0.0.1:8000/dashboard
- REST 接口文档：http://127.0.0.1:8000/docs
- Prometheus 指标：http://127.0.0.1:8000/metrics
- 健康检查：http://127.0.0.1:8000/health

### 可选：通达信官方 MCP（tdx_mcp）

`tdx_mcp` 与 eltdx 同属第一梯队、互为备份、互为兜底，提供 eltdx 没有的**纯增量能力**：
自然语言条件选股（`natural_lang_screener`）、券商研报（`research_report`）、
宏观数据增强（`query_macro_indicator`）。

它**可选**：不配置 `TDX_MCP_TOKEN` 也能正常运行——缺 token 时该源自动标记不可用，
`realtime_quote` / `historical_kline` 无缝回落到 eltdx（健康分互备，用户无感）。

配置（复制 `tradex/.env.example` 为 `.env`）：

```bash
# 在通达信官方 MCP 控制台获取访问 token，填入
TDX_MCP_TOKEN=你的token
# 端点与限流（通常无需改动）
TDX_MCP_ENDPOINT=https://txmcp.tdx.com.cn:3001/txmcp
TDX_MCP_MIN_INTERVAL=0.8
```

> ⚠️ 开源分发时请勿提交真实 token。token 冲突、泄漏或失效都只会让该源降级到
> eltdx，不会导致服务不可用——这正是"平级互备"的设计意图。

### 可选：通达信 TQ 本地源（tq）

`tq` 是通达信客户端本地暴露的 JSON-RPC 通道（`http://127.0.0.1:17709/`），
与 eltdx / tdx_mcp 同属第一梯队，`realtime_quote` 互为备份（本地直连 ~11ms，不封 IP），
并提供两个**独占增量工具**：

- `get_l2_stats(code)`：当日 L2 统计（逐笔委托数 / 逐笔成交数 / 买撤单额 / 卖撤单额）
- `run_tdx_formula(formula, codes)`：通达信内置公式批量计算（公式生态桥）

**零配置**：无需任何 env。通达信客户端（含 Python 插件支持的版本）运行中即自动可用；
未运行时该源自动降级（DEBUG 日志，不影响其他源）。可用 env `TQ_ENDPOINT` / `TQ_TIMEOUT`
覆盖默认端点与超时。

---

## MCP 工具清单（202 个）

完整工具清单详见 [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md)（由 `scripts/generate_tool_docs.py` 从源码 AST 生成，含每个工具的说明）。按业务领域分组：

| 领域 | 工具数 | 代表工具 |
|------|--------|----------|
| 公司信息 | 4 | `get_company_info` / `get_company_profile` / `search_stock` / `get_competitors` |
| 价格行情 | 5 | `get_realtime_quote` / `get_historical_price` / `get_intraday_data` / `get_market_capitalization` |
| 板块行业 | 5 | `get_industry_list` / `get_industry_stocks` / `get_concept_list` / `get_industry_pe` |
| 财务数据 | 8 | `get_income_statement` / `get_balance_sheet` / `get_cash_flow_statement` / `get_financial_indicators` |
| 估值与持仓 | 4 | `get_valuation_metrics` / `get_dividend_data` / `get_institutional_holdings` |
| 新闻公告 | 14 | `get_stock_news` / `get_company_announcements` / `search_news` / `get_telegraph_news` |
| 市场总览与资金 | 7 | `get_market_overview` / `get_money_flow` / `get_north_bound_flow` / `get_dragon_tiger` |
| 宏观与两融 | 10 | `get_macro_gdp` / `get_macro_cpi` / `get_macro_pmi` / `get_bond_yield_curve_official` |
| 期指升贴水 | 1 | `get_index_futures_basis`（IF/IH/IC/IM 四品种，snapshot/trend/chain/intraday 四视图，7727 独立链路） |
| 信号数据 | 17 | `get_limit_up_board` / `get_limit_up_insight` / `get_fund_flow_signal` / `get_cb_realtime_data` |
| eltdx 专有 | 31 | 五档盘口 / 集合竞价 / 逐笔 / 分时 / F10 / 短线指标 / 题材 / 分类行情 等 |
| 本地数据 | 2 | `get_local_kline` / `get_local_minute`（通达信盘后文件） |
| 通达信官方 MCP | 3 | `natural_lang_screener` / `research_report` / `query_macro_indicator` |
| 通达信 TQ（独占） | 2 | `get_l2_stats` / `run_tdx_formula`（L2 统计 / 公式生态桥，需客户端运行中） |
| 独立备源 | 4 | `get_sina_fund_flow` / `get_baidu_kline` / `get_baostock_valuation` |
| 交易所与巨潮官方 | 4 | `get_sse_dragon_tiger` / `get_szse_dragon_tiger` / `get_cninfo_announcement_backup` |
| 事件驱动 | 17 | `get_earnings_forecast` / `get_institution_survey` / `get_holder_trades` / `get_share_buyback` |
| 全球资讯 | 3 | `get_wallstreetcn_lives` / `get_cctv_news` / `get_macro_calendar` |
| 产业链资讯 | 2 | `get_industry_news` / `list_industry_tracks`（106 源） |
| 申万行业历史 | 2 | `get_sw_industry_history` / `get_sw_industry_as_of` |
| 技术指标与绩效 | 8 | `calculate_macd` / `calculate_kdj` / `calculate_rsi` / `calculate_boll` / `calculate_performance` |
| 决策支持 | 11 | `generate_trading_signal` / `analyze_stock_comprehensive` / `screen_stocks` / `calculate_factor_score` |
| 开盘啦 KPL | 4 | `get_kpl_limit_up` / `get_kpl_sentiment` / `get_kpl_boards` / `get_kpl_bidding`（免鉴权直连） |
| 短线读数与落库 | 18 | `get_shortline_emotion` / `get_shortline_themes` / `get_shortline_ladder` / `shortline_close_fetch` 等 |
| 诊断 | 5 | `health_check` / `get_data_source_health` / `get_data_source_dashboard` |

---

## REST API

90 个 REST 端点统一挂在 `/api/v1/*` 路径下，与 MCP 工具共享同一 service 层。

### 快速上手

```bash
# 行情
curl http://127.0.0.1:8000/api/v1/market/overview
curl "http://127.0.0.1:8000/api/v1/price/quote?symbol=600519"

# 期指升贴水（IF/IH/IC/IM；view=snapshot|trend|chain|intraday）
curl "http://127.0.0.1:8000/api/v1/futures/basis?view=snapshot"
curl "http://127.0.0.1:8000/api/v1/futures/basis?view=chain&product=IC"

# 技术指标（自动取 K 线）
curl "http://127.0.0.1:8000/api/v1/indicator/macd?symbol=600519"

# 综合诊断
curl "http://127.0.0.1:8000/api/v1/diagnostic/stock?symbol=600519"

# 写操作（策略持久化）
curl -X POST http://127.0.0.1:8000/api/v1/write/strategy \
  -H "Content-Type: application/json" \
  -d '{"name":"双均线策略","content":"MA5 上穿 MA20 买入","tags":["momentum"]}'

# 访问日志查询
curl "http://127.0.0.1:8000/api/v1/access-log?limit=10&path=/api/v1/price"
```

Python SDK 调用：

```python
from tradex_client import TradexClient

client = TradexClient("http://127.0.0.1:8000")
resp = client.quote(query={"symbol": "600519"})
if resp["code"] == 0:
    print(resp["data"]["name"], resp["data"]["price"])
```

### 统一响应包裹

所有 `/api/v1/*` 端点返回标准包裹格式：

```json
{"code": 0, "data": <业务对象>, "msg": "ok"}
```

错误码定义：

| code | HTTP | 含义 |
|------|------|------|
| 0 | 200 | 成功 |
| 40001 | 400/422 | 参数错误（含 Pydantic 校验失败） |
| 40401 | 404 | 资源不存在 |
| 42901 | 429 | 限流触发（请求过快，参见 `Retry-After` header） |
| 50001 | 502 | 数据源不可达（所有梯队都失败） |
| 50002 | 502 | 数据源返回异常 |
| 50003 | 500 | 网关内部错误 |

### 端点清单

| 类别 | 端点 |
|------|------|
| **行情** | `GET /market/overview`、`/market/global`、`/market/limit-up-down`、`/market/dragon-tiger` |
| **资金** | `GET /fund/flow`、`/fund/northbound` |
| **价格** | `GET /price/quote`、`/price/kline`、`/price/intraday` |
| **公司** | `GET /company/search`、`/company/info`、`/company/profile`、`/company/competitors` |
| **财务** | `GET /financial/income`、`/balance`、`/cashflow`、`/line-item`、`/indicators`、`/growth`、`/per-share`、`/segments` |
| **新闻** | `GET /news/stock`、`/news/announcements`、`/news/search` |
| **板块** | `GET /industry/list`、`/industry/stocks`、`/industry/concepts`、`/industry/fund-flow`、`/industry/pe` |
| **指标** | `GET /indicator/macd`、`/indicator/kdj`、`/indicator/rsi`、`/indicator/boll` |
| **诊断** | `GET /diagnostic/stock`、`/diagnostic/market`、`/diagnostic/technical` |
| **写操作** | `POST /write/strategy`、`GET /write/strategy/list`、`GET/DELETE /write/strategy/{id}`、`POST /write/watchlist`、`GET /write/watchlist/list`、`DELETE /write/watchlist/{symbol}` |
| **监控** | `GET /metrics`（Prometheus 文本）、`GET /api/v1/metrics/json`（JSON 快照含端点性能）、`GET /api/v1/metrics/slow-queries`（慢查询日志）、`GET /api/v1/access-log`（访问日志查询） |
| **看板** | `GET /dashboard`（HTML 监控看板，30 秒自动刷新） |

完整的 OpenAPI 交互式文档启动网关后访问 http://127.0.0.1:8000/docs。

---

## 监控与可观测性

### Prometheus 指标

`GET /metrics` 输出标准 Prometheus 文本格式，含 10+ 个指标：

| 指标 | 类型 | 说明 |
|------|------|------|
| `tradex_requests_total{method, path, code}` | Counter | REST 请求总数 |
| `tradex_request_duration_seconds` | Histogram | 请求耗时分布 |
| `tradex_data_source_health{source}` | Gauge | 数据源健康度（1=健康，0=不健康） |
| `tradex_data_source_latency_seconds{source}` | Gauge | 数据源最近响应延迟（秒） |
| `tradex_slow_queries_total` | Counter | 慢查询总数（超过 `TRADEX_SLOW_QUERY_MS` 默认 800ms） |
| `tradex_gateway_uptime_seconds` | Gauge | 网关运行时长 |
| `tradex_tools_registered` | Gauge | 已注册 MCP 工具数（202，随工具可见性 profile 变化） |
| `tradex_cache_hits_total` / `cache_misses_total` | Counter | 缓存命中 / 未命中 |

### Dashboard 监控看板

`GET /dashboard` 是商务风格暗色看板，30 秒自动刷新，包含五个区域：

| 区域 | 内容 |
|------|------|
| **网关总览** | 运行时长 / 工具数 / 缓存命中率 / 慢查询阈值 |
| **数据源健康表** | 每个数据源的健康度 + 延迟（实时） |
| **端点性能表** | 按端点聚合 QPS / P50 / P95 / P99 / 错误率（按 P95 降序） |
| **慢查询日志** | 最近 N 条慢查询（按耗时分级 badge） |
| **请求计数** | 按 method/path/code 维度的请求次数 |

### 访问日志（双写）

每个 REST 请求被中间件同时写到两处：

| 存储 | 路径 | 用途 |
|------|------|------|
| SQLite 表 | `data/written.db` 的 `access_log` 表（含 2 个索引） | 结构化查询、聚合统计 |
| 文件 | `logs/access-YYYY-MM-DD.log`（JSON Lines 格式） | 审计归档、外部工具消费 |

`GET /api/v1/access-log?limit=50&path=/api/v1/price` 查询最近访问记录，支持按路径前缀过滤。

### 限流（令牌桶三层）

| 桶 | 阈值 | 说明 |
|----|------|------|
| 全局 | 600 req/min | 整个网关总闸 |
| 单 IP | 60 req/min | 按 client_ip 聚合 |
| 单端点 | 120 req/min | 按 path 聚合 |

超阈值返回 HTTP 429 + envelope `code=42901` + `Retry-After` header。**本机回环白名单**（127.0.0.1 / ::1）不受限流，保证本地 AI Agent 与监控探针不被误伤。

---

## 写操作持久化

策略和自选股支持本地持久化 CRUD，底层用 SQLite（WAL 模式）：

| 存储 | 路径 | 表 |
|------|------|-----|
| 主库 | `data/written.db` | `strategies`（策略）、`watchlist`（自选股） |

**首次启动自动迁移**：发现旧 JSON 文件（`data/written/strategies/*.json`、`data/written/watchlist.json`）时自动导入 SQLite，原文件改名 `.migrated` 留底，迁移过程写 `data/written/migration.log`。迁移幂等。

**并发安全**：写入用 `BEGIN IMMEDIATE` 立即获取写锁，主键格式 `{毫秒时间戳}-{线程ID}-{随机4位}` 杜绝并发冲突，WAL 模式保证读写不互斥。

---

## 客户端 SDK

为方便第三方快速接入，提供 **TypeScript 与 Python 双语言 SDK**，由 `scripts/generate_sdk.py` 从 `/openapi.json` 自动生成：

```
sdk/
├── typescript/index.ts        # TypeScript 客户端（基于 fetch）
├── python/tradex_client/      # Python 客户端（基于 requests）
└── README.md                  # 双语言对照、安装、示例
```

快速示例：

```python
# Python
from tradex_client import TradexClient
client = TradexClient("http://127.0.0.1:8000")
quote = client.quote(query={"symbol": "600519"})
```

```typescript
// TypeScript
import { TradexClient } from "./typescript";
const client = new TradexClient("http://127.0.0.1:8000");
const quote = await client.quote({ query: { symbol: "600519" } });
```

修改端点后重新生成：`python scripts/generate_sdk.py`

---

## 配置到 AI Agent

### WorkBuddy / Claude Code / Cursor

编辑 MCP 配置文件（如 `~/.workbuddy/mcp.json`）：

```json
{
  "mcpServers": {
    "tradex": {
      "command": "python",
      "args": ["-m", "tradex", "--http"],
      "env": {
        "TRADER_HUB_MODE": "http"
      }
    }
  }
}
```

### 外部 HTTP 客户端

直接用 HTTP 调用 REST 端点，无需 MCP 客户端：

```bash
curl http://your-host:8000/api/v1/market/overview
```

---

## 验证

启动后快速验证：

```bash
# 健康检查
curl http://127.0.0.1:8000/health
# 期望: {"status":"ok","service":"tradex-mcp","tools":202}

# REST 端点
curl http://127.0.0.1:8000/api/v1/ping
# 期望: {"code":0,"data":{"pong":true},"msg":"ok"}

# MCP 工具（通过网关 HTTP 模式）
curl http://127.0.0.1:8000/mcp -X POST \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

---

## 已知限制

| 限制 | 说明 |
|------|------|
| 数据源延迟 | eltdx 通达信协议约 100ms 延迟；早盘 9:25-9:35 集合竞价期间部分接口可能延迟 5-8 分钟（数据源侧现象，非 tradex-hub 问题） |
| 北向资金停更 | 2024-08-19 起沪深港通不再公开披露实时北向资金数据，相关接口返回历史数据或停更标记 |
| eltdx 内核 | eltdx 3.x 为 Rust 重写内核（native wheel，cp310-abi3），曾出现 pyo3 PanicException 穿透问题，v3.3.18 已加 BaseException 兜底修复 |
| 本地部署 | 默认本地运行，不提供云服务；代理仅给 GitHub 用，国内 A 股数据源必须直连 |
| 限流阈值 | 三层令牌桶阈值适用于通用场景；如需调整可通过环境变量 `TRADEX_RATE_LIMIT_GLOBAL` / `TRADEX_RATE_LIMIT_PER_IP` / `TRADEX_RATE_LIMIT_PER_ENDPOINT` 修改 |
| 问财接入形态 | Web 端点被 TLS 指纹风控（浏览器环境校验），自建 WAP 通道 + hexin-v token（pywencai bundle.js 现生成）；单请求上限 2000 行 |
| KPL 竞价榜 | 竞价涨停委买额（`MorningBiddingList`）上游**强制鉴权**：需 `KPL_TOKEN`/`KPL_USER_ID`，缺失或过期时上游回 `errcode=0` 但 `info=[]`（静默空，非"竞价无数据"）。历史可回溯数个交易日 |
| 工具可见性 | `config/mcp_tool_profile.json`（黑名单）可精简 MCP 暴露数量；文件不入 git，缺失 = 全量 202 |

---

## 如何确认当前版本（纯本地，不联网）

只看本地文件夹即可判断版本，无需访问 GitHub：

```bash
python scripts/version.py      # 一次输出全部信号并做一致性比对
git describe --tags --dirty    # 最精确：当前代码在哪个 tag 之后第几个提交
cat VERSION                    # 最简：发布版本号单一真源
```

| 信号 | 位置 | 含义 | 可靠性 |
|------|------|------|--------|
| `VERSION` | 仓库根 | 发布版本号，发版时四处同步的源头 | 权威 |
| `git describe` | `.git/` | 形如 `v3.7.0-2-gabc1234`：v3.7.0 之后还有 2 个未发布提交 | 权威 |
| `tradex/pyproject.toml` | `project.version` | 打包版本号，应与 VERSION 一致 | 权威 |
| `CHANGELOG.md` | 顶部条目 | 最近一次发布记录 | 展示层 |
| `README` 徽章 | 文件头 | 易滞后，`version.py` 会指出漂移 | 展示层 |
| `GET /health` | 运行实例 | 反映**进程**版本，可能是旧进程 | 运行时 |

**两个易错点**：

- 版本号相同不代表代码相同 —— `VERSION` 只在发版时变更，tag 之后的提交仍属该版本号。要看代码新旧，看 `git describe` 的提交数。
- `origin/master` 是**上次 `git fetch` 的快照**，不是实时远端状态。完全不联网时，脚本只能告诉你"相对上次拉取有无差异"，远端是否又更新需 `git fetch` 后才能判断。

---

## 版本历史

| 版本 | 日期 | 关键里程碑 |
|------|------|-----------|
| **v3.13.0** | 2027-01-01 | **akshare 1.20.21→1.21.6**（DEP-AKSHARE-121，依赖下界提升，MINOR 破坏性变更）：声明三处同步 `akshare>=1.21.6,<1.22`（`88793fe`）+ `requires-python >=3.11`→`>=3.11.5` + 双环境落地（dev venv + WorkBuddy 网关 venv）；**21 个接口改名适配**（上游 1.20.41–46 集中改名，26 处调用点 / 20 函数 / 5 文件 + 10 测试 mock 文件，`43618eb`）+ TradeX 跨仓 1 处（`0eaf116`）；**口径归一为「手」**：腾讯日 K 备源（`index_zh_daily_tx` 1.21.6 起 8 列 / `stock_zh_a_hist_tx`）volume 上游统一为股，本仓统一 `/100` 回手对齐东财主源（eltdx 独立源交叉核对 ratio=1.0，请勿改回 ×100），`index_daily_amount` 的 amount 由「仅东财源有」变为「腾讯源也有（元，标 `_amount_source="tx"`）」；`stock_notice_report` 默认公告窗口 2022-05-11→近端（上游 1.20.57 默认日期刷新）；`bond_china_yield` 修复显式空串既存隐患（改吃上游默认窗口，实测 726 行）；**静态护栏挂门**（`scripts/check_akshare_names.py`：21 旧名零引用 + 动态名字表 hasattr 校验）+ 网络探针 `scripts/probe_akshare_surface.py`（仅 CLI）；全量门 1973→**1982 passed** / 8 skipped / 43 deselected 零漂移；legu 主源实测被乐咕 WAF/登录墙拦截未转正（`index_news_sentiment` 注册不变，链路降级备源 ths_distribution 取数正常）；雪球热榜两版均 NetworkError，升级不解决。tag/Release 待授权 |
| **v3.12.0** | 2026-12-31 | ① **KPL 市场情绪页三面板 + 情绪序列**：7 个新数据类型 + 7 个新 MCP 工具（MCP **195→202**，类型 118→125，注册 163→170）——市场量能 / 涨跌统计 / 涨停表现 / 情绪历史 / 破板率历史 / 赚钱效应 / 破板下钻，口径纯函数化 + `docs/KPL_API_MAP.md`。② **KPL 竞价榜鉴权与权限位诊断**：`fetch_kpl_bidding` 补 `Token`/`UserID` 鉴权（缺凭据显式抛业务异常，不再静默空表）+ `fetch_kpl_bidding_payload` 保留 `status` 权限位 + `scripts/check_kpl_credential.py` 凭据/权限位双检 + `data_sources/kpl_auth.py` 自有账号登录与 `scripts/kpl_login.py`。③ **eltdx 3.3.7→3.4.3**（DEP-ELTDX-343，依赖下界提升，MINOR）：三处声明与锁定同步（`88fa6a7`）+ 双环境落地（dev venv + WorkBuddy 网关 venv）+ 33 调用路径签名零变更 + 双版本取值对照 49 项全部 PASS + 三链路真实回归 + 全量门零漂移 **1973 passed / 8 skipped / 43 deselected**；**行为变化：指数代码 K 线「成交量」列为旧值 ×100**（上游 3.4.2 修正单位，旧值偏小 100 倍），个股 / ETF 不变；akshare 冻结 1.20.21。tag/Release 待授权 |
| **v3.11.0** | 2026-12-01 | eltdx 3.3.2→3.3.7 依赖下界提升（DEP-ELTDX-337，MINOR 破坏性变更）：双环境落地 + 33 调用面审计零签名变更 + 三链路 13/13 真实回归；akshare 冻结 1.20.21（声明补 `<1.20.41` 上限）。② **质量卫生批 #63/#64**：F401/F841 全仓清零 + pyflakes 三合门 + `_code6` 同义收敛。③ **FUTBASIS 期指升贴水下沉 hub**（老板方案 B）：新 MCP 工具 `get_index_futures_basis`（**194→195**，IF/IH/IC/IM 四品种 snapshot/trend/chain/intraday 四视图）+ 新 REST `/api/v1/futures/basis`（**89→90**，双入口同源）+ 7727 独立取数层 + 缓存「过期先返旧值 + 单飞后台刷新 + 启动预热」+ `get_stale` 新原语；双端一致性回归脚本 + 黄金样本 fixture 永久保留，两轮真连零差异。全量门 1567→**1799 passed**；看板侧 FUTB-06 改 re-export shim（TradeX 仓 `515be36`，前端零改动） |
| **v3.10.0** | 2026-11-30 | 境外官方公告源 OFFSRC-00 全量完工 + 月度金融日历：① **七源接入** Fed/SEC EDGAR/MSCI/FTSE/HKEX/BEA（BLS 代码保留、老板 2026-11-30 裁决放弃 Key），MCP 192→194 / REST 83→85 / 类型 115→116；② **月度金融日历 4 REST 端点**（宏观日历 / 财报日历 + 限售解禁 2 端点），REST 85→89 / 类型 116→118 / 注册 161→163；③ 7×24 快讯死域名迁移 awtmt + BEA NIPA 参数修正；④ Fed 公告摘要中文类别前缀 + MSCI 单次自动重试；⑤ **QI-DOC-28** 生成器兼容引用注册（194/194）并挂门。测试 1463→1553 |
| **v3.9.6** | 2026-11-23 | 质检工单全量施工（qc-20261122 十七票）+ 缓存缺陷修复：① **A①A② MCP 出口收拢全量收官**（全仓工具体上提 + mcp_serve 单点，AST 账本退役）；② eltdx_data 31 工具上提（出口账 181+8+3=192）；③ **37 处已注册源静默空态改抛出**（rule 11 合规化 + 37 处合法空保留点书面化）；④ 缓存出口收拢 get_or_set（试点 7 + 全量 6）+ 三段编排搬 service；⑤ 三新护栏：`run_gate.py` 验证门包装 / pyflakes F821 挂门 / MCP 出口形态机械核验 + `docs/EXEMPTIONS.md` 单一真源；⑥ **QI-BUG-03** 16 处缓存 hit/miss 线上格式统一单编码（TradeX 零消费实证）+ **QI-STD-27** sw_industry 毒缓存修复；⑦ A⑦测试基座收敛 + 双树合并 + A⑧短线 17 端点收拢 + A⑨ akshare 六上游拆分。测试 1285→1463 |
| **v3.9.5** | 2026-11-19 | 质检整改 qc-20261117 全量处置（32 条，16 commits，1283 passed）：北交所 920 段 secid 回归修复 + znb 载荷形状校验 + 数据正确性 D 组五项（dzh 契约 / 全球指数频控 / 中证成分表头 / 交易日历缓存收拢）+ 护栏三件（README 计数扩捕 / CHANGELOG 双向核验 / teardown flake）+ 架构深化 A 组 6/9（MCP 出口收拢试点 / service 接缝 / 列名翻译下沉 / 副本收敛）。当时 tag/Release 未触发，随 v3.9.6 补发 |
| **v3.9.4** | 2026-11-14 | 审计批次 D 环境护栏（D2 挂载进回归门自动核验）：确定性检查五件套（依赖双处对比——实抓修复 fastapi 漏声明 / README 计数对齐 / REST 端点计数断言 / CHANGELOG 措辞 vs git log 核验 / import×声明比对护栏）；Issue #2 依赖审计补记：httpx+curl_cffi 补双处声明（传递依赖侥幸防线），基线 1231 |
| **v3.9.3** | 2026-11-11 | 审计批次 C 架构深化五候选全做（纯重构行为不变）：shortline 信封收拢单点 / registry 注册表数据化（160 注册快照等价）/ lockup 字段映射单点（文本版假 0 顺带修复）/ 缓存序列化边界 get_or_set（Top，9 文件 35 处收敛 + 交易日缓存并入）/ REST 错误样板 _helpers 双入口（41 处收敛） |
| **v3.9.2** | 2026-11-11 | 审计批次 B 防御加固：news_data ArrowInvalid 转调兜底（akshare 库内 bug × pyarrow 环境）+ index_constituents 复活（中证 OSS cons 文件，calamine 引擎，三坑处理，真机 000300 300 行验收）；注册 159→160、类型 114→115 |
| **v3.9.1** | 2026-11-09 | 接手清偿发版（原说明「零代码」已于 2026-11-10 勘误）：index_valuation 复活 + 中债空壳拦截/东财国债备源降级链 + prev_zt 封板时间注入 + shortline 晋级率分档 + akshare set_timeout 防御；MCP 190→191、REST 81→82、注册 157→159；另记录 TradeX vibe 全量复刻消费验证与数据源健康发现三项 |
| **v3.9.0** | 2026-11-08 | 数据源扩容 + 工具治理：① **开盘啦 KPL 数据源**（涨停复盘/情绪/精选板块/竞价四类型，免鉴权直连，PidType 板位语义，字段位映射表 + 冒烟断言）；② **问财锁页破解**——定位缺失 `rsh` 根因，单请求 10→2000 行（涨停归因全量化）；③ KPL MCP 暴露 186→190、REST 77→81；④ **MCP 工具治理三入口**——工具可见性 profile（黑名单）+ CLI `mcp_profile.py` + TradeX 看板设置页 tab + 本数据看板面板，三方读写同一配置天然同步；⑤ 问财归因合并制（问财全量 + 同花顺补缺）；⑥ pywencai 正式入依赖；⑦ supervisor 单实例锁 O_EXCL 竞态修复。回归 1172 passed / 0 failed |
| **v3.8.7** | 2026-11-06 | 短线数据底座（vibe-astock 借鉴批次 7 张工单）：① H1 声明式元数据（17 端点，CATALOG 三通道，缓存策略元数据驱动）；② H4 大市值名单（新浪主源+东财兜底，1h 缓存）；③ H5 全市场成交额榜（通达信盘后包 g4day 解析+实时降级）；④ H2 四池读数 8 端点（result/text/computation，口径全单测）；⑤ H3 收盘定稿落库（幂等/防覆盖/schema=2/历史回读，对抗东财约一个月保留期）；⑥ H6 题材/首板/盘面事实/题材轮动（问财→同花顺兜底）；⑦ H7 字段漂移 + 行业资金新浪第三上游 + 健康看板接入。MCP 168→186、REST 58→77 |
| **v3.8.0** | 2026-11-01 | 依赖基线收口 + 运行时语义对齐：① 依赖下界提升（pandas≥2.2.2 / akshare≥1.20.21 / eltdx≥3.3.2），声明四方对齐生产值，uv.lock 失效雷拆除；② akshare 全局超时显式化 `set_timeout((10,30))`；③ SmartRouter 失败分级——限流轻罚不拉黑，日志区分限流/超时/硬失败；④ `eltdx_get_finance_batch` 缺失码跳过不再整批失败；⑤ 修复 `eltdx_stream.health()` 调用不存在的 `push_snapshot` 致推送统计恒空；⑥ 启动探针统一到 `tradex\.venv` 消除双环境漂移 |
| **v3.7.0** | 2026-10-30 | 数据正确性专项：① `get_historical_price` 支持带前缀指数代码（`sh000001` 不再静默返回平安银行）并真正遵循 `start_date`/`end_date`；② `get_valuation_metrics` 修复全股票必崩（剔除非法指标名 + 删除猜测式改名兜底）；③ `get_realtime_quote` 补齐市盈率/市净率；④ `get_board_sentiment` 解除 schema 死锁，改由四池现算炸板率/连板梯队/晋级率；⑤ `get_trading_calendar` 补 sina 备源（深交所 404 时自动接管）；⑥ 新闻工具统一输出 5 字段、序列化护栏收敛到 `formatter.df_to_records`；⑦ 财务/成长/每股指标改为取最近 N 期 |
| **v3.6.1** | 2026-10-18 | `fetch_sina_fund_flow` 增加新浪 MoneyFlow 降级：东财 `push2his` 的 `fflow/daykline` 接口已被风控封禁（直连 curl 56、akshare 同源一并失效），主路径失败时改走新浪 MoneyFlow 当日快照（`_sina_moneyflow_snapshot`，字段口径与主路径同构），保住「资金流向」当日数据。**限制**：备源仅提供当日单日快照，多日历史仍不可得 |
| **v3.6.0** | 2026-09-29 | 全项目代码审计（修复 47+ 处「异常吞成空表」、腾讯行情单位错标 P0、限流/代理直连化/健康分锁等 14 项）+ 死源剥离（上游已死的期权/指数/社融/LPR/互动 10 类型全链路移除，工具 176→166、端点 58）+ SDK 2.0.0（修命名碰撞、路径化方法名、59 端点重生成） |
| **v3.5.2** | 2026-09-28 | 修复 fetch_market_overview_tencent 腾讯指数成交额错标：字段 37（万元）原样标「成交额(元)」，下游拿到数值差 1 万倍；现 ×1e4 换算为真元，与分类榜 amount_wan*1e4 口径对齐（实证 sh000001 → 8045.4 亿） |
| **v3.5.1** | 2026-09-22 | 修复 stdio 模式 MCP 启动崩溃：`parse_allowed_hosts` 的 http 依赖延迟到 `--http` 分支加载，无 fastapi 也可正常启动 |
| **v3.5.0** | 2026-09-19 | REST API 阶段二：可观测性（数据源健康实时埋点 + 端点 QPS/P95 + 慢查询日志）+ 并发安全（写操作切 SQLite + WAL + 自动迁移）+ 接入友好（三层限流 + 双语言 SDK + 访问日志双写） |
| **v3.4.0** | 2026-09-19 | REST API 上线：双协议并存（44 端点 + 129 MCP 工具），11 个 service 模块抽出共享业务逻辑，Prometheus 指标 + 监控看板，统一响应包裹 `{code, data, msg}` |
| **v3.3.18** | 2026-09-18 | 根因修复 MCP 频繁断连（pyo3 PanicException 穿透杀进程） |
| **v3.3.16** | 2026-09-15 | 机构持仓列错位修复 + fund_hold 超时放宽 + 退役失效情绪源 |
| **v3.3.15** | 2026-09-14 | 静默数据丢失修复 + 降级链伪装修复 + 7 个类型独立备源 |
| **v3.3.14** | 2026-09-14 | 备源降级链与代理误路由修复 + 4 个单源类型独立备源 |
| **v3.3.12** | 2026-09-08 | HTTP 远程模式上线（网关架构），WS_PORT 容错 |
| **v3.3.9** | 2026-08-18 | 全局直连（清代理环境变量）+ 新增数据源（同花顺/东财 slist/通达信本地）+ 工具数 127→129 |
| **v3.3.6** | 2026-08-14 | ETF 行情接口修复 + 数据源健康检查完善 |
| **v3.3.0** | 2026-08-03 | astock_signals 信号模块整合，涨停板 / 龙虎榜 / 题材归因上线 |
| **v3.2.0** | 2026-08-03 | 可转债接口完善 + 估值指标接口 |
| **v3.1.0** | 2026-08-02 | eltdx 通达信协议集成（行情第一主源），WebSocket 实时推送 |
| **v3.0.0** | 2026-08-01 | 架构重构：SmartRouter 全量路由 + 三梯队降级 + 数据源健康评分 |
| **v2.5.0** | 2026-07-26 | 多因子分析 + 条件选股引擎 |
| **v2.4.0** | 2026-07-23 | 技术指标计算引擎（MACD/KDJ/RSI/BOLL/ATR） |
| **v2.3.0** | 2026-06-24 | 综合诊断模块（个股 / 市场 / 技术 三维度） |
| **v2.2.0** | 2026-06-23 | 资金流与游资追踪（moneyflow / hotmoney） |
| **v2.0.0** | 2026-06-01 | MCP 协议支持，从 CLI 工具升级为 AI Agent 接口 |
| **v1.0.0** | 2026-05-01 | 初版：基础行情查询 CLI |

完整变更记录详见 [CHANGELOG.md](CHANGELOG.md)。

---

## 许可

[Apache License 2.0](LICENSE)

---

## 作者

**郭良勇** · A 股日内交易员 / 量化转型中

- GitHub: [@wolfjkd](https://github.com/wolfjkd)

_本项目的初衷是为 A 股交易员提供可信赖的本地化金融数据中台。所有数据接口均指向公开数据源，不涉及任何违规数据获取。_
