# 开盘啦（KPL）接口地图

> 更新时间：2026-12-03。所有结论来自本机实测（curl + fetcher 直跑），非二手文档。
> 用途：TradeX / tradex-hub 接 KPL 时的唯一查表口径；接入现状与缺口在此逐条标明。

---

## 一、三个 App 面板 → 接口（老板 2026-12-03 截图对应的实现）

| App 面板 | 字段（截图实值） | 接口 | 本仓工具 |
|---|---|---|---|
| **市场量能** | 沪深京实际量能 **10455.71 亿** | `a=MarketCapacity&c=HomeDingPan&Type=4` | `get_kpl_market_capacity` |
| | 预测量能 **16575亿(-9.67%,缩量1774亿)** | 同上 `info.ycln` / `yclnstr` | 同上 |
| | 昨日总量能 18350 亿 | 同上 `info.s_zrtj`（万元） | 同上 |
| | 分时预测曲线（每点带预测） | 同上 `info.trends` 第 6 位 | 同上 |
| **涨跌统计** | 11 档 **78/19/40/552/3435/158/1130/148/15/1/0** | `a=MarketZDTJ&c=HomeDingPan&FBJS=1` | `get_kpl_market_breadth` |
| | 实际涨跌停 **75 : 0**（过滤ST） | 同上 `SJZT`/`SJDT`（另 `STZT`/`STDT` 单列） | 同上 |
| | 涨 **4124** 家 / 跌 **1294** 家 | 同上 `SZJS`/`XDJS` | 同上 |
| | 综合强度 **70** | `a=ChangeStatistics&c=HomeDingPan&st=10` → `strong` | `get_kpl_sentiment`（既有） |
| **涨停表现** | 涨停板 **75 / 85**（今日/昨日） | 今日 `MarketStockZDNum.SJZT`，昨日 `HisZhangFuDetail.SJZT` | `get_kpl_limit_up_perf` |
| | 封板率 **85% / 75%** | `100 − ZhangTingPoBan.TZB`（交叉验证 `HisDaBanHeadInfo.tFengBan`） | 同上 |
| | 跌停板 **0 / 0** | 今日 `MarketStockZDNum.SJDT`，昨日 `HisZhangFuDetail.SJDT` | 同上 |
| | 天梯 **62/10/1/0/2** | `a=DailyLimitIndex&c=HomeDingPan`（盘中）/ `&c=HisHomeDingPan&Day=` | 同上（**盘中可得**） |
| | 连板率 **14/17/0/40%** | `a=ZhangTingExpression&c=HisHomeDingPan&Day=` | 同上（**仅收盘后**） |
| | 今日涨停破板率 **14.77%(低)** | `a=ZhangTingPoBan&c=HomeDingPan` → `TZB` | 同上（盘中可得） |
| | 破板率下钻（逐票） | `a=DailyLimitPerformance2&Type=5&Order=1` | `get_kpl_broken_board`（盘中可得） |
| | 昨日涨停/连板/破板今表现 **2.30/2.15/0.76%** | `ZhangTingExpression` 第 11/12/13 位 | 同上（**仅收盘后**） |

---

## 二、三条硬事实（照抄会踩坑，逐条实测过）

1. **历史域查「当日」恒回 `errcode=1020`**。1020 不是参数错，是「当日数据尚未发布」
   —— 盘中查今天的历史必然 1020，写成 `KplBusinessError`，不要计入源故障。
2. **盘中打 `ZhangTingExpression` / `DaBanHeadInfo` 回反爬占位串**：`list` 里全是
   `"longhuvip.com"`（约 14 个元素）。受影响的是**连板晋级率与昨日涨停/连板/破板今表现**；
   **天梯不受影响**——它有独立接口 `a=DailyLimitIndex`，盘中直返 `[62,10,1,0,2]`
   （2026-12-03 12:0x 实测，与 App 面板逐格一致），历史与实时均可用。
   此处曾误判为「天梯也要 socket」，是只试了 `ZhangTingExpression` 一条路径导致的结论过宽；
   由 ken196502 仓库 `DailyLimitIndex` 调用点反查后纠正。
3. **日期参数名两族不统一**：量能族用 `Date=YYYYMMDD`，涨跌统计/涨停表现族用
   `Day=YYYY-MM-DD`。传错一律 1020（不是缺参，是参数名不认）。

补充口径：
- 成交额字段单位是**万元**（`last=104557071` → 10455.71 亿）；
- `Type` 枚举 0=沪深 1=上证 2=创业板 3=北证 4=沪深京 5=科创板（实测自洽：上证 4586 + 深证 = 沪深 10349，+北证 107 = 沪深京 10456）；
- 三个域名 `apphq` / `apphwshhq` / `apphis` 分工见 `kpl_fetchers.py` 头部；实时面板 `apphq` 与 `apphwshhq` 实测同值。
- 破板股列表行数比破板率分母略少（12-02：27 行 vs `PBS`=29），因为该表只列**当前仍破板**的票，
  `PBS` 统计的是「当日曾破板」，已回封的不在表内——对账时不是数据错误。

---

## 三、八个开源仓库盘点（老板提供的清单）

| 仓库 | 贡献 | 判读 |
|---|---|---|
| **zensu357/KPL-post** | **最有价值**：66 个接口的完整抓包文档（URL/域名/a/c/参数表），本仓接口地图的主要底稿 | 参数级可用；缺情绪页天梯那几个（v6.x 新增） |
| **jinhao2003/kaipanla-crawler** | 历史域日频数据（`HisZhangFuDetail` 涨跌统计、`GetZsReal` 指数、`ZhangTingExpression` 连板、`SharpWithdrawal` 回撤）、板块分时、板块强度历史 | 提示「POST + Day」写法；实际 GET 亦通 |
| **LowellLee/kpl** | 涨停/竞价/龙虎榜/大单的字段逐位注释（本仓 `KPL_LIMIT_UP_FIELDS` 即源于此） | 字段语义最细 |
| **Rainynitesky/kaipanla-data-parser** | 板块 K 线/分时/盘口（`ZhiShuKLine`、`ZhiShuL2Data`、`SonPlate_Info`、`BKFenShiZhiBo`） | 板块维度补充，本轮未接 |
| **ViYine/stock_view** | 龙虎榜网页版展示 | 无新接口 |
| **hssqz/plate-rotation-skill** | 板块轮动 Skill（双源对照：同花顺/开盘啦） | 无新接口，思路参考 |
| **awam-skills/stock-hots-skill** | 多平台热榜聚合（开盘啦只是其一） | 无新接口 |
| **ken196502/kaipanla** | 涨停/板块监控 + 日 K 抓取 + 前端看板 | 与 jinhao2003 高度重叠，但补出两个关键接口：`DailyLimitIndex`（连板梯队，盘中可取）、`DailyLimitPerformance2`（破板个股 18 字段）——本仓破板股下钻即源于此 |

**结论：「市场量能」有**，而且不是客户端算的 —— `MarketCapacity.ycln` 是服务端直出的预测量能，
另附每分钟的历史预测值（`trends` 第 6 位），可以做预测曲线的复盘。

---

## 四、接入现状

### 已接入（本轮新增 6 个，共 10 个 KPL 工具）

| 工具 | 数据 | 实时 | 历史 |
|---|---|---|---|
| `get_kpl_market_capacity` | 市场量能 + 预测量能 + 分时预测 | ✅ | ✅ |
| `get_kpl_market_breadth` | 涨跌统计 11 档 + 实际涨跌停 | ✅ | ✅ |
| `get_kpl_limit_up_perf` | 涨停表现（涨停板/封板率/天梯/破板率/昨日表现） | 除连板率与昨日表现外均可 | ✅ |
| `get_kpl_sentiment_history` | 综合强度/涨停家数/连板高度/跌停家数 | — | ✅ |
| `get_kpl_break_rate_history` | 破板率 + 破板家数序列 | — | ✅ |
| `get_kpl_money_effect` | 赚钱效应（成功率/盈利率） | — | ✅ |
| `get_kpl_broken_board` | 破板（炸板）个股明细（破板率下钻） | ✅ | ✅ |

既有 4 个：`get_kpl_limit_up`（涨停复盘）、`get_kpl_sentiment`（情绪读数）、`get_kpl_boards`（精选板块）、`get_kpl_bidding`（竞价榜）。

### 未接入及理由（避免重复造源）

| 接口族 | 例子 | 不接理由 |
|---|---|---|
| F10 / 财务 / 股东 | `GetValuation`、`GetMainIndicators`、`GetGuDong` | hub 已有 akshare/eltdx 更全的同名能力 |
| 公告 / 新闻 | `CompanyNotice.GetList`、`GetContentNew` | 已有 `official_disclosure`、`news_data` |
| 全球指数 | `GlobalIndex.AllGlobaIndex` | 已有三新全球指数源（含豁免登记） |
| 商品现货 | `XianHuoData.*` | 非交易链路需求 |
| 板块 K 线 / 分时 | `ZhiShuKLine.*`、`GetTrendIncremental` | 与 `shortline` 体系重叠，需要时再单独立项 |
| 龙虎榜 | `LongHuBang.GetStockList` | 已有 `get_dragon_tiger*` 四件套 |

---

## 五、自查命令

```bash
# 面板级冒烟（会真连网）
python -c "from tradex.data_sources.kpl_fetchers import *; \
print(fetch_kpl_market_capacity()['predict_text']); \
print(fetch_kpl_market_breadth()['buckets']); \
print(fetch_kpl_limit_up_perf()['seal_rate_today'])"
```
