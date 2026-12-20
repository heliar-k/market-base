# market-base — 项目指南

> 站名「观澜台」（中美宏观与跨市场研究工作台）：网页品牌与页面 title 已统一为观澜台，仓库名仍为 market-base。

金融数据管道 + 技术分析工具箱。每日自动拉取美股/指数/宏观/期权/期货数据，支持 K 线技术指标计算、GEX 分析、TUI 双模式应用（技术分析 + 宏观）。

---

> **uv 项目** — 所有 Python 脚本必须用 `uv run` 执行，如 `uv run python -m src.analyze`、`uv run python src/compute_gex.py`。不要直接用 `python`。
> **可安装包** — pyproject.toml 已配置 build-system（hatchling），`uv run` 自动 editable install，`import src.*` 在直接跑脚本 / `-m` / 任意 cwd 下均可用。**禁止** `sys.path.insert` / PYTHONPATH 等路径 hack（import 报错先检查是否用 `uv run`）。
> 数据拉取脚本在 `bin/` 下有 shell 包装（内部已用 `uv run`），直接执行 `./bin/fetch_*` 即可。

## 项目结构

```
market-base/
├── AGENTS.md                     ← 本项目文件
├── pyproject.toml                ← uv 项目配置（>=Python 3.13）
├── .pre-commit-config.yaml       ← ruff + pre-commit hooks
├── .env                          ← FRED_API_KEY（不提交 git）
├── .gitignore
├──
├── src/                         ← Python 源码
│   ├── config.py                 ← 统一配置（FRED 系列、IBKR 品种、yfinance 标的）
│   ├── indicators.py             ← 技术指标计算（MA/RSI/MACD/Bollinger/ADX/Stoch/SuperTrend 等）
│   ├── analyze.py                ← 技术分析诊断引擎（analyze + detect_cdl_hits），CLI 输出 JSON
│   ├── analysis_utils.py         ← 分析层共享工具（read_csv_or_empty / chg_prev / chg_pct / zone / 分位口径）
│   ├── intraday_levels.py        ← 分时价位分析（触及次数/量能分布/插针判定，单日 5m 报告）
│   ├── stock_snapshot.py         ← 盘前实时价 + OI 墙快照（yfinance）
│   ├── volatility_dashboard.py   ← 波动率全景仪表盘分析层（30 指数 + 风险矩阵 + Trade Map + 7 段叙事，规则引擎 + LLM 预留）
│   ├── compute_gex.py            ← Gamma Exposure 与期权墙计算（IBKR + yfinance）
│   ├── cache.py                  ← 指标缓存层（parquet + mtime & 列完整性失效，TUI/Web 加速）
│   ├── macro.py                  ← 宏观派生指标（2s10s / 净流动性 / BEI / SOFR-IORB）
│   ├── bill_share.py             ← 日频 Bill 占比（MSPD 锚 + 拍卖净发行派生）
│   ├── pricing.py                ← 定价收敛点（compute_gex / sell_put / hedge_planner 三处重复的 BS 定价收敛）
│   ├── options_structure.py      ← 期权结构快照分析（GEX/DEX/Vanna/Charm 22 标的面板）
│   ├── cross_asset.py            ← 跨资产相关性面板数据（22 标的 30 日矩阵 + 4 结构报警对，派生，依赖资产快照）
│   ├── sell_put.py               ← Sell Put 选点位（期权墙 + 技术面交叉）
│   ├── live_wheel.py             ← 盘前/盘中实时 Wheel（实时现价 + 现场重算期权结构，规则同一套）
│   ├── hedge_planner.py          ← 下跌保护结构报价器（put / 价差 / 领口）
│   ├── server.py                 ← FastAPI Web 后端（组合根：import 全部分析层）
│   ├── export_pages.py           ← 静态站点导出（API JSON 预渲染 → frontend/public/api/）
│   ├── *_analysis.py             ← 专题分析引擎（9 个，规则引擎生成叙事，只读 CSV 不写盘）：
│   │     rates / credit / inflation / labor / treasury / fed / volatility /
│   │     assets / liquidity —— 读 CSV 统一走 src/analysis_utils.py
│   ├── run_fetch.sh              ← 每日全量数据拉取 cron 入口（依次调用所有 ./bin/fetch_*）
│   ├── __init__.py
│   ├── fetchers/
│   │   ├── __init__.py
│   │   ├── quality.py            ← DataPoint / QAStatus 数据质量追踪
│   │   ├── _io.py                ← CSV 保存工具（save_daily_csv 快照 + upsert_timeseries 全量）
│   │   ├── _symbol_fetch.py      ← 股票/指数日线拉取统一编排（IBKR 优先，yfinance 回退）
│   │   ├── _wiki.py              ← Wikipedia 成分股表解析（NDX / S&P 500 共用）
│   │   ├── ibkr_fetcher.py       ← IBKR 日线 OHLCV（股票 + 指数）
│   │   ├── fred_fetcher.py       ← FRED API 宏观指标（91 个系列，13 分类）
│   │   ├── yfinance_fetcher.py   ← yfinance 资产价格（需 SOCKS5 代理）
│   │   ├── cboe_fetcher.py       ← CBOE 波动率（OVX、VIX 期限结构）
│   │   ├── cboe_options_fetcher.py ← CBOE delayed quotes 期权链（live_wheel 的保底源，含 OI/IV/bid-ask）
│   │   ├── fsi_fetcher.py        ← OFR 金融压力指数（官方 CSV 全量）
│   │   ├── srf_fetcher.py        ← SRF 使用量（NY Fed Markets API）
│   │   ├── tsy_fetcher.py        ← Treasury 公开市场操作明细（RMP/POMO）
│   │   ├── cfets_fetcher.py      ← CFETS 外汇掉期点（chinamoney）+ Barchart 远期点 + Yahoo
│   │   ├── barchart_client.py    ← Barchart core-api 客户端（直连失败自动降级无头浏览器过 AWS WAF）
│   │   ├── barchart_futures_fetcher.py ← Barchart 期货期限结构（10 品种全合约，IBKR 替代源）
│   │   ├── barchart_options_fetcher.py ← Barchart 期权链（真实 gamma，GEX 降级源）
│   │   ├── barchart_vol_fetcher.py ← Barchart 波动率 30 指数快照（timsun dashboard 对齐源）
│   │   ├── cot_fetcher.py        ← CFTC COT 持仓报告（官方 disaggregated + TFF）
│   │   ├── fed_fetcher.py        ← FOMC 声明 + 官员演讲（federalreserve.gov，增量）
│   │   ├── commodities_fetcher.py← IBKR 商品期货日线（9 个品种，整条曲线）
│   │   ├── options_fetcher.py    ← IBKR 期权链参数
│   │   ├── breadth_fetcher.py    ← 市场广度 ABV（SPX 成分股在均线上方占比，Wikipedia 成分）
│   │   ├── dts_fetcher.py        ← Treasury Daily Statement（DTS 现金流，Fiscal Data API）
│   │   ├── finra_fetcher.py      ← FINRA Reg SHO 日度卖空量
│   │   ├── insider_fetcher.py    ← SEC Form 4 内部人交易（EDGAR）
│   │   ├── analyst_fetcher.py    ← Nasdaq 100 分析师目标价快照（Wikipedia 成分 + yfinance）
│   │   ├── sec_fetcher.py        ← SEC 10-K/10-Q 原文（EDGAR 增量）
│   │   ├── etf_fetcher.py        ← ETF 数据管线（全量清单 + 精选池日线，timsun 源）
│   │   ├── fx_fetcher.py         ← 外汇对日线 16 对宽表（timsun /assets/fx）
│   │   ├── acm_fetcher.py        ← NY Fed ACM 10Y 期限溢价（合并进 rates.csv）
│   │   ├── bgcr_fetcher.py       ← BGCR 利率（NY Fed Markets API）
│   │   ├── cgb_fetcher.py        ← 中国国债 10Y/30Y（chinamoney）
│   │   ├── cme_futures_fetcher.py  ← CME BTC 期货仓位快照（官方 Settlements API）
│   │   ├── coinglass_fetcher.py  ← Coinglass 全市场聚合快照（Cloudflare Browser Run 渲染）
│   │   ├── crypto_basis_fetcher.py ← CME BTC 基差日序列（Yahoo BTC=F）
│   │   ├── crypto_derivatives_fetcher.py ← 加密衍生品快照（OKX + Deribit + CME）
│   │   ├── etf_flows_fetcher.py  ← BTC 现货 ETF 资金流（Farside 直连 HTML 表）
│   │   ├── compute_fetcher.py    ← GPU 算力价格（Ornn 指数 / Vast 盘口 / Kalshi 远期 / AWS+Azure 挂牌价 / GetDeploying 周频）
│   │   ├── financials_fetcher.py ← 财报三张表（yfinance 季度+年度）
│   │   ├── news_fetcher.py       ← Yahoo Finance 个股新闻（curl_cffi 直连 NCP）
│   │   ├── rate_expectations_fetcher.py ← FOMC 概率（ZQ 期货隐含）
│   │   ├── refunding_fetcher.py  ← Treasury 季度再融资声明 + QRA 估算
│   │   └── treasury_fetcher.py   ← 国债拍卖 + 债务数据（Treasury Fiscal Data API）
│   └── tui/                      ← TUI 应用（Textual 双模式）
│       ├── app.py                ← KlineApp 主入口（技术分析 / 宏观双模式 + Tab 切换）
│       ├── state.py              ← TUI 状态管理（模式、当前标的、回看光标）
│       ├── screens.py            ← 屏幕组装（三栏布局 + 模式切换）
│       └── widgets/              ← 可复用组件（kline_chart / diag_sidebar / macro_chart / _plot_common）
│
├── tests/                        ← pytest 测试套件（1517 个测试，tmp_path 隔离 + autouse 清缓存）
│
├── docs/adr/                     ← 架构决策记录（0001 回看交互、0002 重命名 code→src）
│
│
├── bin/                          ← 可执行入口
│   ├── fetch_ibkr
│   ├── fetch_fred
│   ├── fetch_yfinance
│   ├── fetch_cboe
│   ├── fetch_shapiro
│   ├── fetch_sce
│   ├── fetch_fsi
│   ├── fetch_srf
│   ├── fetch_commodities
│   ├── fetch_options
│   ├── fetch_barchart_futures
│   ├── fetch_barchart_vol                ← Barchart 波动率 30 指数快照（timsun dashboard 对齐源）
│   ├── fetch_cot
│   ├── fetch_financials                ← 财报三张表（yfinance 季度+年度，Actions 每日）
│   ├── fetch_sec                       ← SEC 10-K/10-Q/20-F 原文（EDGAR 增量，Actions 每日）
│   ├── fetch_fed                      ← FOMC 声明 + 官员演讲（增量，Actions 每日）
│   ├── fetch_treasury                  ← 国债拍卖（Treasury Fiscal Data API）
│   ├── fetch_bgcr                      ← BGCR 利率（NY Fed Markets API，FRED 无此系列）
│   ├── fetch_acm                       ← NY Fed ACM 10Y 期限溢价（合并进 rates.csv）
│   ├── fetch_refunding                 ← Treasury 季度再融资声明 + QRA 估算（增量）
│   ├── fetch_cgb                       ← 中国国债收益率 10Y/30Y（chinamoney，FRED 无）
│   ├── fetch_euro_sovereign            ← 欧元区 10Y 主权利率（德/法/意/西，CNBC 日频 3 年）
│   ├── fetch_fx                        ← 外汇对日线 16 对（timsun /assets/fx 数据源）
│   ├── fetch_etf                       ← ETF 全量清单 + 精选池 37 只日线（timsun /assets/etfs）
│   ├── fetch_options_structure         ← 30 标的期权结构快照（GEX/DEX/Vanna/Charm，次日回补 OI）
│   ├── fetch_crypto_derivatives        ← 加密衍生品快照（OKX + Deribit + CME 基差）
│   ├── fetch_crypto_basis               ← CME BTC 基差日序列（Yahoo BTC=F，timsun V1 治理）
│   ├── fetch_coinglass                  ← Coinglass 全市场聚合快照（Browser Run 渲染，每 6 小时）
│   ├── fetch_cme_futures               ← CME BTC 期货仓位快照（Settlements API，curl_cffi/Firecrawl）
│   ├── fetch_polymarket                 ← Polymarket 预测市场监测（gamma-api 直连免 key）
│   ├── fetch_compute                    ← GPU 算力价格（五个公开源，免 key）
│   ├── fetch_etf_flows                 ← BTC 现货 ETF 资金流（Farside 直连 HTML 表）
│   ├── fetch_breadth                   ← 市场广度 ABV（SPX 成分股在均线上方占比）
│   ├── fetch_dts                       ← Treasury Daily Statement 现金流（Fiscal Data API）
│   ├── fetch_finra                     ← FINRA Reg SHO 日度卖空量
│   ├── fetch_insider                   ← SEC Form 4 内部人交易（EDGAR）
│   ├── fetch_analyst                    ← Nasdaq 100 分析师目标价（Wikipedia 成分 + yfinance）
│   ├── fetch_index                     ← 指数日线（_symbol_fetch 统一编排）
│   ├── fetch_stock                     ← 股票日线（_symbol_fetch 统一编排）
│   ├── fetch_rate_expectations         ← FOMC 概率 + ZQ 快照（每日；`--backfill-history` 按历史结算价回补）
│   └── fetch_news                      ← Yahoo Finance 个股新闻（curl_cffi 直连 NCP，不走 yfinance）
│   └── live_wheel                      ← 盘前/盘中实时 Wheel（yfinance 优先 ~7s/标的，IBKR 真实盘口可后台补）
│
├── data/                         ← 数据存储（增量 CSV / JSON）
│   ├── fred/{category}/{category}.csv  ← 13 分类 FRED 数据（观测日 upsert；tic= TIC 美债持仓/净买入）
│   ├── cboe/volatility.csv             ← CBOE 波动率（VIX1D, OVX, VIX9D, VIX, VIX3M/6M/1Y, SKEW, VIX_TERM_SLOPE）
│   ├── shapiro/shapiro.csv             ← Shapiro 供需 PCE 分解（观测日 upsert）
│   ├── ofr/fsi.csv                     ← OFR 金融压力指数（观测日 upsert）
│   ├── fred/liquidity/srf.csv          ← SRF 使用量（观测日 upsert）
│   ├── fred/liquidity/tsy_operations.csv ← Treasury 公开市场操作明细（RMP/POMO，覆盖写）
│   ├── fred/liquidity/cfets_swap_points.csv ← CFETS 外汇掉期点（观测日 upsert）
│   ├── sce/sce.csv                     ← NY Fed SCE 通胀预期（观测日 upsert）
│   ├── stocks/{SYMBOL}.csv             ← 10 只股票日线 OHLCV
│   ├── indices/{SYMBOL}.csv            ← 4 个指数日线 OHLCV
│   ├── options/{SYMBOL}_chain.json     ← 期权链参数
│   ├── options/{SYMBOL}_grid.csv       ← 到期日×行权价网格
│   ├── commodities/{SYMBOL}/{SYMBOL}_{YYYYMM}.csv  ← 期货日线
│   ├── commodities/etf_holdings.csv  ← 贵金属 ETF 持仓（GLD/SLV 官方日度）
│   ├── gex/{SYMBOL}_greeks_YYYYMMDD.csv  ← Greeks 当日快照（--reuse-greeks 复用）
│   ├── gex/{SYMBOL}_gex_YYYYMMDD_HHMM.csv ← GEX 逐合约明细（每次运行留存）
│   ├── barchart/futures/{ROOT}.csv        ← Barchart 期货全合约曲线（观测日 upsert 宽表）
│   ├── barchart/volatility_snapshot.csv   ← Barchart 波动率 30 指数快照（价格 + 1D/5D/1M/1Y 变化）
│   ├── barchart/commodities/ZQ/ZQ_{YYYYMM}.csv ← Barchart ZQ 合约（rate_expectations 降级）
│   ├── cot/cot.csv                        ← CFTC COT 持仓报告（周频，观测日 upsert）
│   ├── treasury/auction_results.csv       ← 国债拍卖结果全量（~11k 场，覆盖写）
│   ├── treasury/upcoming_auctions.csv     ← 未来拍卖日历（覆盖写）
│   ├── treasury/mspd.csv                  ← 月度未偿债务结构 + Bill 占比（覆盖写）
│   ├── treasury/bill_share_daily.csv      ← 日频 Bill 占比（派生：MSPD 锚+拍卖净发行）
│   ├── treasury/refunding.csv             ← 季度再融资声明 + QRA 融资估算（增量）
│   ├── rate_expectations/                 ← FOMC 概率 + ZQ 快照（每日）
│   ├── financials/{SYMBOL}/              ← 财报三张表 × 年度/季度（period end upsert）
│   ├── sec/{SYMBOL}/{FORM}_{date}.txt.gz ← SEC 10-K/10-Q 原文纯文本（增量，近 2 年）
│   ├── fed/                                ← FOMC 声明 + 官员演讲（federalreserve.gov）
│   │   ├── statements.csv                  ← 声明/纪要/SEP（kind 分类，2020 起，纪要 2021 起）
│   │   └── speeches.csv                    ← 官员演讲（近 2 年）
│   ├── fx/fx_pairs.csv                  ← 外汇对日线宽表 16 对（timsun /assets/fx）
│   ├── etf/universe.csv                 ← Nasdaq Trader 全量 ETF 清单（~5600 只）+ 分类
│   ├── etf/pool_prices.csv              ← 精选池 37 只 ETF 日线（timsun /assets/etfs）
│   ├── options_structure/{date}.json    ← 30 标的期权结构收盘快照（含 OI 回补状态）
│   ├── options_structure/raw_{sym}_{date}.csv ← 期权链逐合约明细（选点必需，入库最近 3 天）
│   ├── wheel/{date}.json               ← Wheel 看板快照（daily-full 落盘，导出端只读）
│   ├── crypto_derivatives/{date}.json   ← 加密衍生品快照（OKX/Deribit/CME）
│   ├── crypto_basis/basis.csv          ← CME BTC 基差日序列（观测日 upsert，治理后 ~35% 完整）
│   ├── coinglass/{date}.json           ← Coinglass 全市场聚合快照（OI/清算/交易所分布）
│   ├── cme_futures/{date}.json         ← CME BTC 期货仓位快照（全月份 OI + 期限结构）
│   ├── etf_flows/etf_flows.csv         ← BTC 现货 ETF 资金流（Farside，12 ETF + Total，M USD）
│   ├── compute/ornn_index.csv          ← Ornn 算力指数逐日现货（宽表 7 卡，观测日 upsert）
│   ├── compute/quotes.csv              ← Vast.ai 撮合盘口分布（每日快照）
│   ├── compute/market_weekly.csv       ← GetDeploying 周频算力中位（billing_type 原样）
│   ├── compute/forward_curve.csv       ← Kalshi 算力合约行权价阶梯（仅 status=active；合约集体结算时保留旧快照）
│   ├── compute/list_prices.csv         ← AWS / Azure GPU 挂牌价（每卡每小时）
│   ├── notes/{filename}.md             ← 伴读抽屉「存笔记」（个人内容，已在 .gitignore）
│   └── cache/{SYMBOL}_indicators.parquet ← 指标缓存（派生产物，mtime 失效）
│   └── cache/option_conid.json          ← 期权合约 conId 缓存（免 qualify）
│   └── cache/wheel_ibkr_quotes.json     ← live_wheel 后台拉的 IBKR 真实盘口（当日有效）
│
├── functions/                    ← Cloudflare Pages Functions（伴读抽屉 /api/chat · /api/models · /api/notes）
├── frontend/                     ← Web 前端（Astro，ADR-0003：34 专题页已全迁 .astro，迁移完成）
│   ├── src/
│   │   ├── layouts/TopicLayout.astro ← 专题页通用骨架（head 样板/左侧树+窄屏抽屉/页头/主题等运行时行为）
│   │   └── pages/                ← 34 个专题页 .astro（liquidity 8 / rates 4 / 单页族 9 / assets 13）
│   ├── public/                   ← SPA 壳 + 共享资源（原 static/ 搬入，Astro publicDir 原样拷贝）
│   │   ├── app/index.html        ← 工具 SPA 壳（技术/关联两视图，vanilla，不迁；/app/ 访问）
│   │   ├── js/                   ← 共享 JS（site-nav / echarts-theme / rates-common / ai-context 等，不进打包管线）
│   │   └── css/ vendor/ api/ favicon.svg _redirects
│   ├── astro.config.mjs          ← Astro 配置（output static，publicDir/outDir 用默认）
│   ├── package.json              ← npm 依赖（仅 astro）
│   └── .nvmrc                    ← Node 22 LTS
│
└── docs/
    ├── DATA_CATALOG.md           ← 数据目录文档
    ├── TUI_K线分析工具_技术调研.md ← Textual TUI 选型调研
    ├── web-refactor-plan.md      ← Web 重构计划
    ├── ai-chat-backend.md        ← 伴读抽屉后端通道（/api/chat · /api/models · /api/notes）
    └── adr/                      ← 架构决策记录（0001 回看交互、0002 重命名 code→src）
```

---

## 常用命令

### 数据更新方式（重要）

**每日自动（无需本地操作）**：GitHub Actions `daily-full` workflow 每天
北京时间 05:00 自动拉取**不依赖 IBKR/TWS** 的数据源并 commit + push，本地 `git pull` 即得：
`fred` / `cboe` / `ofr` / `srf` / `tsy` / `cfets` / `shapiro` / `sce` / `treasury` / `yfinance`（17 品种资产快照）
`barchart_futures` / `barchart_vol` / `cot` / `rate_expectations` / `fed`（Barchart 期货曲线、Barchart 波动率 30 指数快照、CFTC COT、FOMC 概率、FOMC 声明+演讲）
`financials` / `sec`（财报三张表 + SEC 10-K/10-Q 原文）
`minute_bars`（全部股票+指数 1d 日线 + 5m/15m/1h/4h 分钟线，yfinance 原始价与 IBKR 一致；1d 全量历史，5m/15m 深度 60 天、1h/4h 2 年）。

> 部分数据源失败时：成功的数据照常 commit，失败列表写进当日 commit message 的「失败:」段
> （`git log -1` 即见），job 标红，Pages 照常部署。不用再 grep Actions 日志找 `FAIL`。

> **五个 cron**（2026-10 改为自解释名，旧名对照：daily-fetch→**daily-full**、
> fetch-refresh→**evening-late**、fast-refresh→**intraday-refresh**、crypto-refresh→**crypto-hourly**）：
>
> | workflow | 频率 | 拉什么 | 定位 |
> |---|---|---|---|
> | `daily-full` | 北京 05:00，周末也跑 | **其余全部 38 个 fetcher** + TSM 6-K + 分钟线（yfinance 1d/5m/15m/1h/4h）+ 派生指标（cross_asset / options_structure / bill_share / consensus / **wheel 看板** / LPI 快照）+ 时效断言 | **兜底主跑**：含三个加速班次的所有源，加速班次挂了/漏了，次日 05:00 必补齐 |
> | `asia-close` | 工作日北京 18:12（UTC 10:12） | 中国侧 9 源（`fetch_cn_equity` / `fetch_cgb` / `fetch_cn_money` / `fetch_pbc_credit` / `fetch_cn_macro` / `fetch_nbs_monthly` / `fetch_nbs_household` / `fetch_cfets` / `fetch_fx`）+ 跨资产相关性 + 中国两卡共识定稿 + 中国时效断言 | 亚太收盘班次，复用 CF Worker 每小时触发器在工作日 UTC 10:12 追加派发，单次收齐 A/港股、17:00 社融与 17:30 中债全曲线 |
> | `evening-late` | 北京 23:15 | 仅 3 个「下午才发布昨日观测」的源：`fetch_fred` / `fetch_cboe` / `fetch_fsi`（~3min） | 让宏观/信用/通胀/波动率页当晚就看到 T-1，不等次日主跑 |
> | `intraday-refresh` | 工作日 UTC 13-21 每 15 分钟 | 盘中价量 5 源：`fetch_yfinance` / `fetch_cboe` / `fetch_barchart_vol` / `fetch_rate_expectations` / `fetch_polymarket`；FRED 仅 UTC 13-14 班次；UTC 14:52 后回补上一收盘快照 OI 并重建 Wheel | 盘中新鲜度；尾班（21:52 UTC）确认指数收盘价入库；不拉分钟线与其他派生指标 |
> | `cboe-retry` | UTC 周二到周六 02:30（北京 10:30） | 仅 `fetch_cboe`（补齐 VIX / SKEW / VXTH 三份慢文件） | 北京白天看到完整收盘数据；daily-full 缺列时仍按需 dispatch 同一 workflow |
> | `crypto-hourly` | 每小时 7×24 | 加密两源每小时：`fetch_crypto_derivatives` / `fetch_etf_flows`；`fetch_coinglass` 每 6 小时（UTC 小时 % 6 = 0） | 加密市场全天候；coinglass 要渲染整页（Browser Run 免费档每天 10 分钟浏览器时间），每班都跑没意义；daily-full 仍兜底跑同三源 |
>
> 重叠是故意的：三个加速班次覆盖的源在 daily-full 里都有同源兜底（upsert 幂等，同日重复拉零风险）。
>
> **`cboe-retry`**：cdn.cboe.com 的 daily_prices 各指数文件分批更新，VIX / SKEW / VXTH
> 三份比同批其它 23 份晚 3~4 小时（2026-11-05 实测：其余 22:31 GMT 就位，这三份
> 02:10~02:20 GMT 才更新）；daily-full 的 fetch_cboe 跑在 UTC 21:00，当日行的
> VIX / SKEW / VXTH / VIX_TERM_SLOPE 会留空。两条路都进同一个 job：schedule 每天
> UTC 02:30 必跑一次；daily-full 收尾另用 `cboe_fetcher --check-latest` 查最新观测日，
> 缺列也 `gh workflow run cboe-retry.yml`（覆盖排班漂移）。仍缺则每 10 分钟重试 6 轮，
> 补齐才 commit。VIX 与 VXTH 在 05:00 那批已由 `barchart_vol` 提供
> （`data/barchart/volatility_snapshot.csv` 两源逐日数值一致），CBOE 归档实际缺的是
> SKEW 与随 VIX 派生的 VIX_TERM_SLOPE。
>
> 触发精度：GitHub schedule 实测延迟/丢班严重（daily-full 曾延迟 3-12h；2026-10-18~25 七天实测：
> intraday 应跑 ~160 班只 schedule 到 14 班、crypto-hourly 应跑 ~168 只到 40），
> **数据时效性实际靠 Cloudflare Worker cron，不靠 GitHub。**
> 已由 Cloudflare Worker cron（免费版）走 workflow_dispatch 精准触发（见 `cf-cron-dispatch/`），
> 同一周实测 dispatch 补上了 180（intraday）/ 178（crypto）班 —— 这条通道才是命脉，别动它。
> YAML schedule 保留兜底（双触发幂等，data-fetch 并发组会合并撞车班次）。
> dispatch PAT 过期 Worker 报 401、当天班次失效，兜底仍在；续期见该目录 README。
> 不在 Actions 跑的：依赖 IBKR 的 ibkr/options/commodities/index/stock（本地 cron）。
> 加新 fetcher 的归属：默认进 daily-full 循环列表；「盘中就变」的价量源另进 intraday-refresh，
> 「下午才发布」的进 evening-late，加密 7×24 源进 crypto-hourly。
> upsert 幂等，无新数据即不 commit。
> 数据 commit 用 PAT（secret `DATA_PUSH_TOKEN`，fine-grained，仅本仓 contents:write）push，
> **但 push 本身不触发部署**：无论 GITHUB_TOKEN 还是 PAT，Actions 里的 push 都认证为
> `github-actions[bot]`（App 身份），GitHub 递归保护不为其创建 workflow run
> （实测 262 个 data commit 只触发过 1 次部署，且那次是本地手动 push）。
> 所以四个数据 workflow 在 commit 后都显式跑 `gh workflow run deploy-pages.yml --ref main`
> （job 需 `permissions: actions: write`）；无新数据 → 不 commit → 不 dispatch，空跑归零。
> PAT 到期后数据 push 会失败标红，需续期。
> 部署已切到 Cloudflare Pages 单目标（https://market-base.pages.dev ，根路径）。
> 部署链（ADR-0003，工单 #11/#12）：`export_pages`（JSON 落
> frontend/public/api/）→ `astro build`（public/ 拷贝 + .astro 编译 → frontend/dist）
> → `wrangler pages deploy frontend/dist`（**直传，不是 `wrangler deploy`**），内容哈希增量
> 上传；secrets：`CLOUDFLARE_API_TOKEN` / `CLOUDFLARE_ACCOUNT_ID`，token 需 Pages Edit
> + User→Memberships Read，cloudflare/wrangler-action v3 参数名是驼峰 `apiToken`。
> GitHub Pages 已下线，原站 heliar-k.github.io/market-base 停在最后一次部署作冻结备份。
>
> **两套 CF 计量别搞混**（2026-10 踩过）：① Pages `builds/月` 500 —— **只计 Git-connected
> 构建，`wrangler pages deploy` 直传不计入**，本站每天几十次部署也撞不到；② **Workers
> Builds `build-minutes` 3,000/月** —— 计的是「Worker 连了 GitHub 仓库后每次 push 触发的
> build」，**失败也照计分钟**。当时根目录 `wrangler.jsonc` 把 `market-base` 代理 Worker
> 连了仓库，1,187 个 commit 每天打卡，10-21 烧穿额度后 247 个 commit 全挂红 check。
> 处置：删 Worker + 在 GitHub 卸载「Cloudflare Workers and Pages」App（**删 Worker 不解绑，
> 必须卸 App**）。现账号下只剩 `gh-cron-dispatch`（cron 触发器，与本仓部署无关）。
> 部署链不依赖任何 Worker —— 删完后 `deploy-pages` 实测仍 `completed/success`。
> 以后要 workers.dev 入口走「Pages 自定义域名」，别再建一个连仓库的代理 Worker。

> **时效断言 ≠ 退出码**：`uv run python -m src.data_freshness`（77 个数据集，预算表在文件内）
> 两个 workflow 收尾都会跑，超预算则记入 FAILED_LIST 标红。加新 fetcher 时在那张表补一行。

**本地手动（先启动 TWS 或 IB Gateway，端口 4001 实盘 / 4002 模拟）**：只有依赖 IBKR 的才需要本地跑：
`ibkr`（日线，可选——Actions yfinance 已覆盖，IBKR 用于权威覆盖与更深回溯）/ `options` / `commodities` / `index` / `stock` / `rate_expectations`（ZQ 期货来自 commodities）。
日线/分钟线均已由 Actions 用 yfinance 覆盖；本地 IBKR 拉取（`--bar-size all`）只用于补深。

> 别一上来就全部本地拉取——纯 API 部分 Actions 已经跑过了，本地只补 IBKR 部分。
> 手动触发 Actions：`gh workflow run daily-full.yml` 或 GitHub Actions 页面点 Run workflow。

```bash
# 数据拉取（bin/ 下的 shell 脚本内部已用 uv run，直接执行即可）
./bin/fetch_ibkr                    # 全部股票 + 指数日线
./bin/fetch_ibkr --symbols SPX,AAPL # 指定品种
./bin/fetch_ibkr --days 365         # 拉取近 365 天
./bin/fetch_fred                    # 全部 FRED 系列（默认 upsert，漏跑自动补）
./bin/fetch_fred --backfill         # 全量覆盖（清旧格式 junk）
./bin/fetch_cboe                    # CBOE 波动率（VIX1D/OVX/VIX9D/VIX/VIX3M/6M/1Y/SKEW/期限结构）
./bin/fetch_shapiro                 # Shapiro 供需 PCE 分解
./bin/fetch_sce                     # NY Fed SCE 通胀预期
./bin/fetch_fsi                     # OFR 金融压力指数
./bin/fetch_srf                     # SRF 使用量
./bin/fetch_tsy                     # Treasury 公开市场操作明细（RMP/POMO）
./bin/fetch_cfets                   # CFETS 外汇掉期点（5 外币对 × 5 期限 + Barchart USDCNH/USDCHF 全期限）
./bin/fetch_barchart_futures        # Barchart 期货期限结构（10 品种全合约，IBKR 替代源）
./bin/fetch_barchart_vol            # Barchart 波动率 30 指数快照（timsun dashboard 对齐源，VXMO/VXEF 唯一源）
./bin/fetch_cot                     # CFTC COT 持仓报告（周频）
./bin/fetch_metals_etf             # 贵金属 ETF 持仓（GLD/SLV 官方日度，黄金白银资金流）
./bin/fetch_analyst                  # Nasdaq 100 分析师目标价（Wikipedia 成分 + yfinance）
uv run python -m src.cross_asset     # 跨资产 30 日相关性矩阵（派生，依赖资产快照）
uv run python -m src.consensus       # 多源共识层两级状态卡（ADR-0004，写 data/consensus/history.csv）
./bin/fetch_fed                     # FOMC 声明 + 官员演讲（增量，首次自动全量）
./bin/fetch_financials               # 财报三张表（yfinance，季度+年度，Actions 每日）
./bin/fetch_sec                      # SEC 10-K/10-Q/20-F 原文（EDGAR 增量，默认回溯 2 年）
./bin/fetch_treasury                # 国债拍卖结果 + 未来日历（全量覆盖）
./bin/fetch_bgcr                     # BGCR 利率（NY Fed，FRED 无；合并进 rates.csv）
./bin/fetch_acm                      # NY Fed ACM 10Y 期限溢价（ACMTP10，合并进 rates.csv）
./bin/fetch_refunding                # Treasury 季度再融资声明 + QRA 融资估算（增量）
./bin/fetch_cgb                      # 中债全曲线（3M–30Y）与 AAA 商业银行债/中短票曲线（中债登 + 中国货币网）
./bin/fetch_cn_money                 # 中国银行间回购定盘（FDR/FR）、SHIBOR、LPR 与人民银行 OMO
./bin/fetch_pbc_credit               # 人民银行社融存量/增量、M1/M2 与住户/企业中长期贷款
./bin/fetch_cn_macro                 # 国家统计局 PMI 分项、规模以上工业增加值与月度货物进出口
./bin/fetch_cn_equity                # 中国 A 股 8 大宽基、港股双指数与 A股/港股/中概龙头截面快照
./bin/fetch_euro_sovereign            # 欧元区 10Y 主权利率（德/法/意/西，CNBC 日频）
./bin/fetch_news TSM -n 10          # 个股新闻（直连 Yahoo NCP 接口，绕过 yfinance t.news bug）
./bin/fetch_yfinance                # yfinance 资产价格
./bin/fetch_fx                     # 外汇对日线 16 对（timsun /assets/fx）
./bin/fetch_etf                    # ETF 全量清单 + 精选池（timsun /assets/etfs）
./bin/fetch_etf --pool-only         # 只拉精选池日线（intraday 尾班用，跳过 Nasdaq 清单）
./bin/fetch_options_structure      # 30 标的收盘期权结构快照（OI 待次日回补）
./bin/fetch_options_structure --finalize-oi  # 次日只回补上一收盘快照 OI 并重算

# Wheel 策略：盘后定稿 vs 盘前/盘中实时（同一套规则引擎，只换入参）
uv run python -m src.wheel_scanner           # 盘后定稿：读数据班次落盘的快照 + raw 链
./bin/live_wheel                             # 盘前/盘中实时：yfinance 优先，~2min/17 标的
./bin/live_wheel --symbols NVDA,TSM           # 只扫指定标的（~7s）
./bin/live_wheel --ibkr-bg                    # 同上先出结果，IBKR 真实盘口后台补（下次自动用）
./bin/live_wheel --greeks ibkr                # 同步等交易所真实盘口（需本地 TWS，~20s/标的有缓存）
./bin/fetch_crypto_derivatives     # 加密衍生品快照（OKX + Deribit + CME）
./bin/fetch_crypto_basis             # CME BTC 基差日序列（Yahoo BTC=F proxy）
./bin/fetch_coinglass                 # Coinglass 全市场聚合（Browser Run 渲染，OI/清算/交易所分布）
./bin/fetch_cme_futures                # CME BTC 期货仓位（官方 Settlements API）
./bin/fetch_polymarket                 # Polymarket 预测市场监测（免 key 直连）
./bin/fetch_etf_flows                 # BTC 现货 ETF 资金流（Farside 直连 HTML 表）
./bin/fetch_commodities             # 全部期货（整条曲线）
./bin/fetch_commodities --front-month  # 仅主力合约
./bin/fetch_options                 # 期权链参数

# 分析（src/ 下的 Python 脚本需要用 uv run 执行）
uv run python -m src.analyze                        # 分析 data/MSFT.csv（默认）
uv run python -m src.analyze data/AAPL.csv          # 指定文件
uv run python -m src.analyze data/AAPL.csv --json   # JSON 输出

# TUI（双模式应用）
uv run python -m src.tui.app                        # 启动 TUI（技术分析 + 宏观双模式）

# Web（FastAPI + 利率专题页）
uv run python -m src.server                        # 启动 Web，浏览器打开 localhost:8000
# 静态部署（Cloudflare Pages，公开仓库）：deploy-pages workflow 部署链 =
#   uv run python -m src.export_pages（API JSON → frontend/public/api/，工单 #12 起唯一模式）
#   → npm run build（astro，frontend/dist）→ wrangler pages deploy（直传）
#   → https://market-base.pages.dev/
#   触发：前端/后端 push 自动触发；数据更新由数据 workflow commit 后显式 dispatch
#   （Actions 里的 push 不产生 workflow run，见「四个 cron」段说明）；
#   手动：gh workflow run deploy-pages.yml --ref <分支>
#   等部署结果别用 `gh run watch`：非 TTY 下它只打一次状态快照就 exit 0（假成功，还会把上一轮
#   部署的 wrangler 输出混进来）。轮询 `gh run view <id> --json status --jq .status` 直到 completed，
#   再 curl 线上产物（如 /css/app.css）grep 改动关键字才算真生效
# 限制：K 线仅近 3 年、相关性页仅近 5 年、诊断面板无光标回看（静态预渲染的固有降级）
# 利率专题（timsun.net/rates 复刻）：/rates/ 入口页 → 联邦基金/收益率曲线/利率定价（拍卖已并入 /treasury/）
# 研判由 src/rates_analysis.py 规则引擎生成，LLM 接入点：generate_analysis() → _llm_generate()
# 伴读抽屉的 /api/chat（服务端 Key 代理）、/api/models、/api/notes（本地写 data/notes/，
# 线上绑 NOTES KV）见 docs/ai-chat-backend.md；deploy-pages 会把 GitHub secret LLM_API_KEY
# 同步成 Pages Functions 运行时变量（Sync Pages LLM secret，空则跳过）；
# 手动续期：`npx wrangler pages secret put LLM_API_KEY --project-name=market-base`

# 测试
uv run python -m pytest                            # 全量测试（1517 个）

# GEX 计算（IBKR 优先，拿不到 Greeks 自动降级 yfinance）
uv run python src/compute_gex.py                        # AAPL（默认）
uv run python src/compute_gex.py --symbol TSM          # 指定品种
uv run python src/compute_gex.py --expirations 6        # 6 个到期月

# GEX 常用组合：实盘 4001（自动 readonly）+ 大批量 + 当日快照复用
uv run python src/compute_gex.py --symbol MSFT --port 4001 --batch-size 50  # 首次拉取（~35s），存当日 Greeks 快照
uv run python src/compute_gex.py --symbol MSFT --reuse-greeks               # 当天重跑（~3s），只刷 OI；spot 动 1%+ 需重新拉快照
# 盘前时段 IBKR 不推期权行情（Error 10091）→ 自动降级 yfinance IV 反推 BS gamma（OI 真实、结果可用，精度低于 IBKR）

# 保护结构报价（put / 价差 / 领口成本对比）
uv run python src/hedge_planner.py --symbol TSM

# Sell Put 选点位（期权墙 + 技术面交叉；默认复用当日 GEX 数据，--fetch 强制重拉）
uv run python src/sell_put.py --symbol TSM

# cron（每个交易日美股收盘后，北京时间 05:00）
# 0 5 * * 1-5 cd /Users/guankai/Documents/K线分析 && bash src/run_fetch.sh >> logs/cron.log 2>&1
```

---

## 关键设计决策

### 1. 数据层 vs 分析层分离
- **fetchers/** 只负责拉取数据、写入 CSV，**不**包含分析逻辑
- **indicators.py / analyze.py** 只负责读取本地 CSV、计算指标、输出报告
- **指标归位规则**：输出是"逐日一行的新列"（df→df+列，可缓存）→ `indicators.py` 的 `add_*()`；输出是"给人看的报告"（文本/CLI）→ 独立模块（如 `intraday_levels.py` 分钟线、`compute_gex.py` 期权），不进指标缓存
- 新增 fetcher → 在 `src/fetchers/` 下新建文件；宏观 fetcher 实现 `fetch_*() -> DataFrame`（全量 upsert），其余按需用 DataPoint
- 新增指标 → 在 `src/indicators.py` 里加 `add_*()` 函数，并在 `compute_all_indicators()` 注册

### 2. CSV 存储模式（双轨）

**宏观时间序列**（FRED / Shapiro / SCE / CBOE）— 观测日为 key，全量 upsert：
- `_io.py` 的 `upsert_timeseries()` 按观测日合并：同日新值覆盖旧值，新日追加，缺失保留旧值
- 每次 `./bin/fetch_*` 都拉源全量历史并 upsert → **忘记运行自动补漏**，无需检测逻辑
- `--backfill` 全量覆盖（清旧格式 junk）；默认即 upsert
- 源本就是全量历史，upsert 零额外拉取成本

**日频快照**（yfinance 资产价格）— 拉取日为 key，每日追加：
- `_io.py` 的 `save_daily_csv()` 负责去重写入：同日期行会被覆盖

- 所有 CSV `date` 列为首列（ISO 格式）
- 读数据的标准模式：`pd.read_csv(path, index_col='date', parse_dates=True)`

### 3. 数据质量追踪
- 每个指标拉取返回 `DataPoint`（含 value / as_of / source / qa_status）
- 失败的数据点用 `mark_error()` 标记，不写入 CSV，不影响已有数据
- 见 `src/fetchers/quality.py`

### 4. 统一配置
- `src/config.py` 是唯一配置入口：FRED 系列、IBKR 品种、yfinance 标的
- `.env` 管理密钥（`FRED_API_KEY`），`config.py` 自动加载
- ib-insync TWS 端口用纸交易模式 `4002`（实盘 `4001`）

### 5. yfinance 需要 SOCKS5 代理
- `https_proxy=socks5://127.0.0.1:7890` 在 `.env` 中配置
- 代理必须在导入 yfinance **之前**设置环境变量（`yfinance_fetcher.py` 在 import 前设置）
- ⚠️ 调用 `ensure_yf_proxy()` 的入口在 Actions 必须设 `YF_NO_PROXY=1`（无代理环境直连）；
  env 是 **step 级不继承**，漏配即静默 ConnectionError（2026-09 options_structure 因此停更 12 天）

### 6. IBKR 端口与限制
- 端口：`4002` = 模拟账户（默认）；`4001` = 实盘只读（`connect_ib` 自动带 `readonly=True`，只关下单通道）
- **并发订阅上限看行情订阅配额，不看账户类型**：IBKR 默认 100 market data lines/用户，且模拟账户
  镜像实盘权限（官方文档）。没买期权行情时拿到的是延迟 15 分钟的数据或 `nan`，换实盘也一样。
  `fetch_options_greeks` 已 `reqMarketDataType(1)` 强制实时，避免静默吃延迟数据；
  `live_wheel --ibkr-batch` 可调并发数（撞 Error 100/101 限流时调小）
- `ibkr_fetcher.py` 连接时依次尝试 4002 → 4001（4001 按只读连接）
- Greeks 当日快照：`data/gex/{SYMBOL}_greeks_YYYYMMDD.csv`，`--reuse-greeks` 复用后只拉 yfinance OI；gamma 贴近墙位对 spot 敏感，spot 动 1%+ 要重拉
- gamma 符号惯例：call 正 / put 负（IBKR modelGreeks 恒非负，`fetch_options_greeks` 里统一翻转，与 `greeks_from_yf` 一致）
- **每批订阅必须逐条取消**：`ib.cancelMktData` 只接受「订阅时那一份」合约对象，传错会打
  `No reqId found` 并且**订阅不释放**。100 条线被占满后新订阅全部静默无数据（不报错、只回 nan），
  看起来就像「IBKR 没行情」。`fetch_options_greeks` 用 `t.contract` 逐条取消
- **conId 跨天不变，可缓存**：`data/cache/option_conid.json` 存 `symbol|expiry|strike|right → conId`
  （不存在存 0）。命中就直接拿 conId 构造合约免掉 qualify（单标 47s → 23s）；
  缓存键**必须带 symbol**，否则不同标的同到期/行权价会串
- **`reqTickers()` 不能用于期权 Greeks**：它内部 `snapshot=True` + `genericTickList=''`，
  官方明确 snapshot 不支持 generic ticks（Error 414），而 modelGreeks 与 OI 都是 generic tick
  产物 —— 全新连接下 90 个合约只回 4 个 bid、0 个 greeks。看起来「快 3.6 倍」必然是复用了
  前序流式订阅的缓存
- **`reqContractDetails` 按到期日取全链更慢**：8 个到期月实测 84s，qualify 只要 21s；
  官方 pacing 是每月约 5s，连续第二个请求会被压一分钟
- 盘口来源的实测差异：同一批合约 IBKR 与 yfinance 的 bid 中位差 $0.30、点差百分比相关
  0.984、**35% 点差闸门判定 100% 一致**。所以 `live_wheel` 默认 yfinance，IBKR 只用来
  补年化收益精度（`--ibkr-bg` 后台写缓存，`--greeks auto` 有当日缓存就用）
- **IBKR 能拿 OI**：`reqMktData(opt, "101", ...)` 的 genericTick 101 会填 `putOpenInterest` /
  `callOpenInterest`（`compute_gex._oi_from_ticker` 取值）。不传这个 tick 时这两字段恒为
  nan，只能靠外部源（yfinance/Barchart）的 OI 补齐 —— 而盘前外部源的 bid/OI 整片失效
  （实测 bid>0 仅 3~4%、OI 全 0、impliedVolatility 报 0.00%~3%），所以盘中/盘前做期权结构
  时 IBKR 的 OI 才是可靠来源。未取到时返回 None 而非 0，避免生成零权重的伪墙位
- 每次请求后 `sleep(15s)` 避免限流（配置在 `config.ibkr.request_delay_seconds`）

### 6b. 期权链 raw 文件的保留与时区
- `data/options_structure/raw_{sym}_{date}.csv` **入库**（最近 3 天，`RAW_KEEP_DAYS`），
  单日 ~1MB。它不是个人数据，是 yfinance 公开期权链的当日快照；而 JSON 快照里没有逐合约
  明细，选点必须用它。不入库时本机 `live_wheel` 只能回溯旧链、标出 `stale_days`。
- D 日收盘快照保留 D 日现货与 IV，下一 XNYS 交易日 UTC 14:52 后只回补 D 日 OI 并重算；
  错过回补窗口的快照就地标成 `oi_final="missed"`（带 `oi_missed_at` / `oi_missed_note`）
  并退出队列——不标成 true（那会让下游以为 OI 已定稿），也不会再堵住后面日期的回补。
  例外：raw 链已带次日 OI（`oi_final=true` 且 `oi_date` 对齐）的快照不算错过——
  上次是在写 raw 之后、写快照之前中断的，直接续跑定稿，不能把能救的 OI 判死。
  不把后续交易日 OI 写成 D 日 OI。
  `oi_date / oi_final / oi_quote_ts / oi_coverage` 记录回补口径，已到期无法回补的合约
  明确排除。全量生成或回补有任何标的失败都保留旧 JSON 并让任务标红。
- 快照与 raw 文件日期、DTE、`ref_dt` 统一按美东时间计算，交易日历使用 XNYS；`quote_ts` 记录实际取数完成的
  UTC 时刻并写入 raw CSV。结构健康检查要求到期日完整且 OI/IV 覆盖率达标，bid/ask 只用于
  选点的可执行性判断；`_find_chain_file` 只使用 `ref_dt` 当日或更早的链，旧链回退保留
  `chain_date / stale_days / quote_ts`。
- `data_freshness` 检查 JSON/raw 日期，并在工作日 UTC 14:52 后检查上一收盘快照是否已完成
  OI 回补；未来日期文件会被排除，不能掩盖真实最新观测日。

### 7. 反爬抓取工具箱（新 fetcher 优先复用）

遇到 `202/403 + 空 body/HTML challenge` 时，按站点反爬类型选工具，**不要重造轮子**：

| 工具 | 适用场景 | 参考实现 |
|------|---------|---------|
| `coinglass_fetcher.render_markdown(url)` | 必须真浏览器渲染的 JS 页（→ Markdown）；Cloudflare Browser Run 主、Firecrawl 兜底。**渲染成功 ≠ 页面加载完整**：返回骨架页（缺表格/页头）时 `fetch_snapshot` 会换兜底通道重抓 | `coinglass_fetcher` |
| `cme_futures_fetcher._firecrawl_json(url)` | 拿原始响应体（JSON/二进制）绕过导出 IP 封锁；`formats: ["rawHtml"]` 给原文、`["rawBase64"]` 给二进制本体的 base64 | `cme_futures_fetcher` |
| `barchart_client.core_get(params, referer, auth)` | Barchart core-api（期货曲线/波动率快照/远期点/期权链）；直连失败**自动降级** playwright 无头浏览器（进程单例） | `barchart_futures_fetcher` / `barchart_vol_fetcher` / `cfets_fetcher` |
| `curl_cffi requests.Session(impersonate="chrome")` | TLS 指纹检测的直连 JSON API | `news_fetcher`（Yahoo NCP） |

- Browser Run 走 REST：`POST /client/v4/accounts/{id}/browser-run/markdown`，body `{"url", "gotoOptions": {"waitUntil": "networkidle0"}}`，
  token 需 `Browser Run - Edit` 权限（secret `CLOUDFLARE_BROWSER_TOKEN`）；免费档每天 10 分钟浏览器时间，按次渲染十几秒量级完全够
- Firecrawl 兜底走 `POST /v2/scrape`（secret `FIRECRAWL_API_KEY`，免费档 1000 credits/月，1 credit/次）：
  `onlyMainContent` 默认 true 会砍掉页头（全市场 OI / 清算 / 多空比就在页头一行），必须传 false；
  `maxAge` 默认 2 天会回缓存，必须传 0 现抓。两家的排版差异（反斜杠硬换行、`\<br>`）由 `_normalize` 抹平。
  JSON / 二进制端点用 `formats: ["rawHtml"]` 拿原始响应体（markdown 会给 JSON 套代码围栏，解析不了）
- 仓库已不依赖 Jina：CFTC 封 Azure 出口 IP（`cot_fetcher` 403）走 Firecrawl 的 `formats: ["rawBase64"]` 拿 zip 本体；
  CME 结算表（`cme_futures_fetcher`）走 `formats: ["rawHtml"]` 拿原始 JSON
- AWS WAF（JS challenge + aws-waf-token）只有真浏览器能过；Jina 能过 WAF 但拿不到 cookie，所以 Barchart 用 playwright 页内 fetch 而非 Jina
- 测试环境：`tests/conftest.py` autouse 禁用浏览器通道（真起 chromium 会污染 TUI 测试的 event loop）
- Actions 已预装 chromium（daily-full workflow 的 "Install playwright chromium" step）

---

## 编码约定

- **语言**: 注释和文档用中文（面向中文用户），代码标识符用英文
- **格式化**: Python 走 ruff (select E/F/I/W) + ruff-format，行宽 100，`pre-commit` 在 git commit 时自动执行（`ruff --fix` + `ruff-format` 自动修并重新暂存）。**写完代码无需手动跑 ruff/pre-commit**，只验证功能正确性（代码能跑）即可；E501（>100 行长）不会被自动修，commit 被拦时再手动改
- **格式化（JS）**: 手写 JS（`frontend/public/js/*.js`、`functions/**/*.js`）走 prettier（`.prettierrc.json`：单引号 / 行宽 120 / trailingComma es5），同一个 pre-commit 入口，用 `frontend/node_modules/.bin/prettier`（`frontend/package.json` 的 devDependency）。范围**只有**这两个目录：`.astro` / CSS 不在 prettier 管辖内（astro 插件会整体重排 `is:inline` 脚本与相邻标签，静态排版节奏靠它们维持），`frontend/public/api/` 是 export_pages 产物已在 `.prettierignore` 里；首轮重排提交记在 `.git-blame-ignore-revs`
- **类型提示**: 所有函数签名带类型注解，用 `|` 替代 `Optional`（Python 3.10+）
- **import**: 先标准库 → 第三方 → `src.*`（`isort` 自动处理）
- **测试**: pytest 测试套件（`tests/`，1517 个测试），用 `tmp_path` 隔离 + autouse fixture 清理缓存。运行 `uv run python -m pytest`
- **分析层约定**: 专题分析模块（`*_analysis.py`）只读 CSV 不写盘，读 CSV 统一走 `src/analysis_utils.py` 的 `read_csv_or_empty`，不各写各的 `_read`

### 8. 主站 Web UI/UX 设计原则（新面板/重构对齐用）

主站 = `frontend/public/app/index.html` SPA（技术/关联两工具视图，ADR-0005 后仪表盘已并入
今日头版，`/` 整页重定向到 /daily/）+ 34 个 .astro 专题页
（`frontend/src/pages/`，TopicLayout 骨架，timsun 复刻）。新面板与重构遵守：

- **主题只走 CSS 变量**：颜色一律用 `:root` / `body.dark` 定义的 `var(--bg/--surface/--border/--text/--accent/…)`（见 `frontend/public/css/app.css` 顶部），禁止硬编码背景/文字色；亮暗双主题都要可用。ECharts 图统一 `echarts-theme.js` 的 `macro`/`macroDark` 主题 + `reThemeECharts` 响应 `theme-changed` 事件
- **图例色标单源**：`echarts-theme.js` 的 `RE_LEGEND`（实线/虚线/点线/点划线/阴影带/带圆点实线，path 自绘）+ `reSyncLegend(option)`（按 series 线型推形状、把图例色块对齐到线色——ECharts 图例只读 `series.color`，
  不读 `lineStyle.color`）。`R.lineOption` 已内置；不走 lineOption 的图包一层 `setOption(reSyncLegend({...}))`。
  页面**禁止**手写 `legend.data[i].icon` 或 `legend.formatter` 标注线型；尺寸走主题默认 18×6（散点图例自行给正方形尺寸）。
  回归测试：`tests/test_legend_sync.py`
- **小节标题单源 `Section` 组件 + 术语中文为主**：专题页每个小节用 `components/Section.astro`（`.re-sec-title` 带 accent 竖条），
  **不写裸 `<div class="re-section"><h2>`** —— 静态内容自己带卡面（`.vol-signal-card` / `.score-card` 等已有 border+bg）时，
  外层再套 `.re-section` 就是卡中卡双层框，标题形式也与全站不一致。`.re-section` 只留给 JS 动态生成的卡片集
  （如七段叙事、地缘事件、压力测试——卡片本身就是要重复的条目，不进静态层）。守卫只查 HTML 结构层
  （首个 `<script is:inline>` 之前）：`tests/test_static_single_source.py::test_static_sections_use_section_component`。
  标题行尾部要放状态胶囊用 `slot="head"`（如 VIX 期限结构的升贴水徽章），不另造平行头部结构。
  **文案中文为主**，国际通用术语（VIX / SKEW / Contango / Term Structure）保留英文：
  弱化说明走 `sub` prop（`.re-sec-sub`），需与数据联动的状态文字在 island 里用映射表（`TERM_STATE` 一类），
  标题本身不写成纯英文
- **复用既有类，不造平行组件**：卡片 `.chart-card`、控件条 `.controls`/`.range-controls`/`.range-btn`、数据行 `.diag-row`、语义色 `.up/.down/.neutral`、统计卡 `.dash-stat`/`.dash-card`；只给面板私有结构加 `面板名-` 前缀的新类
- **徽章与胶囊两档制（只读方胶囊 vs 交互圆胶囊）**：
  1. **只读状态/标签徽章**（`.re-badge` / `.term-badge` / `.rh-badge` / `.pc-badge` / `.opt-chip` / `.rt-pill` / `.tr-pill` / `.fed-badge` / `.dchip` / `.sw-tag` / `.db-topic-tag` / `.vt-conf` / `.vol-score` / `.re-expectation` / `.pm-chip` 及内联状态标签）：一律用 **`border-radius: 4px` 方胶囊体** + 紧凑行高（`font-size: 11px; line-height: 16px~18px; padding: 0 6px`，含 1px 描边总高 **18px**），与旁侧 `12–13px` 正文/标题行盒严丝合缝平齐，不外鼓、不抢戏。
  2. **可点击的导航/筛选胶囊与页头时效区**：仅交互控件（`.page-toc a`、`a.re-badge`、`.cons-vote`）与页头时效胶囊（`.re-as-of` / `.re-tier` / `.cons-intraday`）保留 `border-radius: 999px` 圆胶囊与 ≥24px 触控高度，让读者一眼区分「能点的按钮（圆）」与「只读的状态标签（方）」。
  守卫：`tests/test_static_single_source.py::test_readonly_badges_use_square_capsule`
- **「一项一个数」的段走键值行 `R.kvRows()`，不写键值表**（`rates-common.js` / `app.css` `.re-kv-grid`）：
  2-4 列的「指标 | 当前」表被拉到卡片全宽（1118px）时，数值列甩到最右、中间一大片空白；
  改 `R.cards()` 又会在窄屏炸（卡片 ≤768 强制单列，一张 ~117px，7 项 800px+，比表格还长）。
  `.re-kv-grid` 是 grid `auto-fit minmax(min(100%,260px),1fr)`：宽屏自动铺 3-4 列铺满，
  窄屏单列每行 ~28px。item：`{label, value, note, color}`。
  **`note` 只放真口径**（「10Y 分位 28.5%」「剔除政策利率」「105 系列加权」），且**挂在名称后面**
  不是数字后面：数字后放长短不一的注（「股」vs「10Y 分位 28.5%」）会把右对齐的读数横向推开，
  一列里 5 个数落在 5 个位置，纵向扫读失效；挂名称后则每列读数永远一条右线（实测 639/1013/1387 齐）。
  两类东西不进 note：① **名称的中文展开/翻译写进 label**（`STLFSI（圣路易斯压力指数）`，
  不要拆成 label + note）；② **复述名称的 note 删掉**（`NFCI` + 「金融条件指数」、
  `IG 有效收益率` + 「绝对融资成本」—— 后者段底注脚本就说过整句）。单位跟数字走
  （`82.4M 股`），不当 note。≤768 note 自动隐藏（一行只有 245px，会把名称挤成三行）。
  守卫：`tests/test_static_single_source.py::test_kv_grid_and_sec_note_only_via_r_helpers`
- **段内口径/读法说明沉到卡片底部 `R.secNote()`**（`.re-sec-note`，12px 灰 + 顶部分隔线），
  **不作卡片首段正文**：首段 `<p style="margin:0">` 与下面的数据只差 8px 间距、1px 字号，
  读起来像列表的第一项（credit 五段先犯的即此）。返回**节点**（同 `table`/`cards`/`kvRows`），
  用 `appendChild` 不是拼串。图注/表注这类「只解释某一张图/表」的仍走 `.note` 贴着数据（同 1742b292）
  **口径定义 / 术语 / 方法这类背景收进折叠**：`R.secNote(text, { fold: true, title })` 出
  `<details>`（summary 默认「口径 · 读法」），一行灰标签换回 24-60px 首屏高度。
  **数据状态不折叠**：停更、缺数据、覆盖范围、当前读数（「本窗口 5 日变化 +1.2 点」）每次读图都要看，
  折起来会被读成「没有这个问题」（fed 地区联储主席缺数据那条、vix 的历史分位注都属此类）。
  守卫：`tests/test_secnote_fold.py`
- **研判「一段一句」的页走 `R.judgeRow(items)`**（一张外卡 + `.sig-row` N 格）：
  `judgeCard` 是「一段一卡」，语义标题各占一段、每段只有一句时三张全宽卡叠起来 358px，
  收成一行三格只要 179px。例外：volatility 的 parts 段（卡数由数据决定、同卡还混 `<h2>` 与图）
  与 geo 的分主题明细（整组结论塞一个 `<ul>`）形状不同构，未迁。守卫见同文件。
  **`.sig-row` 的格不套内框**（`special.css`）：外卡 `.re-section` 已有卡面，格再上 1px 边 + 8px 圆角
  就是「同半径空盒子套空盒子」，文字距卡边 20+1+12=33px 双层留白。形状 = 每格一条 2px accent 竖标
  （图形档，只当线色）+ 12px 左内距，标题 12px/700（14px 段标题与 13px 正文之间的第三级）；
  轨道用 `minmax(min(100%, 240px), 1fr)`，裸写 240px 在 320px 视口撑出横向溢出（`.re-col3` 同）
- **JS 生成的 `.re-section` 卡壳走 `R.secCard()`**，不再各页 `createElement + className` 散写
- **表内整列同值的「观测期 / 发布」删列，上提到小节副标**（credit 五段先例，同 1742b292 的
  「口径贴着数据走」）；副标取最新观测日，**跨度 >92 天退回只写最新一天** —— 季度表里的停更行
  （如 CRE 2013）会把区间拉到十多年前，读者以为整表跨 13 年，停更由段内注脚自己说
- **压力色标一页一份**：分位、百分位、子分、分量得分一律用同一套阈值着色（credit 用
  `stressInk`：≤50 绿 / 50-75 橙 / ≥75 红，与后端 `REGIME_ZONES` 同口径）；方向色（SLOOS/NFCI
  的「正 = 收紧」）另算，**不要**套分位三档。同页**不要**再放第二个 0-100 结论分
  （credit 曾同时有 7 子分等权的 Regime Score 与 5 分量加权的压力指数，63.6 中性偏紧 vs
  47.2 中性互相矛盾；后者已降为历史曲线图注 + 写明口径差异）
- **KPI 卡行单源 `R.cards()` + `.re-cards`**（`rates-common.js` / `special.css`）：卡行是 flex，
  卡宽由 CSS 一处定（`flex` 增长到 **275px = 全站 4 列档** 封顶），页面**不写**内联
  `grid-template-columns` / `font-size`。为什么是 flex 不是 grid：grid 的 `auto-fit` 列数按轨道**上限**算，
  `minmax(130px, 275px)` 在 1440 下只给 3 列（6 卡行被压成两排）；flex 的「先平分增长、到 275 停」
  才是想要的形状——≥4 卡铺满整行，2-3 卡行左对齐留白（不再 562px 拉满，同 `/liquidity/reserves/`）。
  四个旋钮：默认档（数字卡）/ `.re-cards-wide`（长文本、百分位条、内嵌框的卡，basis 250）/
  `.re-card-wrap`（value+sub 换行不截断）/ `.re-card-dense`（密集卡：紧 padding + 17px 值）。
  `R.cards(items, rowCls)` 的 item：`{label, value, sub, accent, cls, vcolor}`——`value`/`sub` 是 HTML
  （涨跌 chip 走 `R.chgSpan`，着色走 `vcolor: 'var(--up)'` 或 `<span class="up">`），`cls` 给单卡加类。
  卡内还要放图/表/条的复合卡（期权墙、NOW 百分位卡）才允许手写 `.re-card`，但仍在 `.re-cards` 行里。
  守卫：`tests/test_static_single_source.py::test_card_rows_use_single_source_grid`
- **相邻小卡宽屏并排走 `.re-duo`**（`special.css` 单源，bonds / fed-funds / yield-curve / treasury 在用）：
  两张内容高度相近的窄卡（图 + 表、图 + 图、静态卡 + 静态卡）在宽桌面并成两列省半屏滚动，
  `auto-fit minmax(min(100%, 340px), 1fr)` 窄屏自动回落单列，无媒体查询。页面只包一层
  `<div class="re-duo">`（静态）或把两张卡 append 到 `.re-duo` 容器（动态），**不手写**
  `grid-template-columns`。适用判断：两小节各自内容 ≤ 半宽可读（单图 / 短表）且高度相近；
  不适用：多列网格列（出血会伸进列间隣）、宽表、长叙事段。三个坑：① 栅格项必须 `min-width: 0`
  （图内 dataZoom/表会撑破轨道，`.re-duo > *` 已带）；② `.re-duo` 内的滚动表高度/内距由
  `.re-duo .re-scroll-y` 那组规则接管，别在页内重调；③ CSS 的「容器直接持有 2+ 张
  `.re-section` → flex 纵排」规则已豁免 `.re-duo`（否则动态造卡进 duo 永远不生效双栏）；
  ④ 同排两卡想让绘图区（x 轴线）垂直对齐：卡内标题/图注行数必须一致 —— 卡同高、图同高，
  差一行图注 = x 轴线差 17+4px，没有兜底补偿（treasury 间接投标/Bill 卡靠给另一卡补同高图注对齐）
- **日期轴统一写法（强制，全站单源）**：凡 x 轴是日期，一律 `type: 'time'` + `[[date, value], …]` 点对数据，**禁止 `type: 'category'` + ISO 日期串**（抽稀不均、同页日期写法不统一的根源，存量已全部迁完）。页面只写差异项，轴样由 `echarts-theme.js` 的 `timeAxis`/`valueAxis` 单源：
  1. 基础写法就是 `xAxis: { type: 'time' }`，**不写 `axisLabel`**——显式 `color/ fontSize` 会把主题的 mono 字体与 muted 色顶掉
  2. formatter 按跨度选：≤1 年 `formatter: R.md`（M/D）；多年**不写 formatter**（ECharts 自动出年级标签）；等宽/颜色也无需补
  3. 只有需要贴边（折线端点不悬空）才加 `boundaryGap: false`；双图并排要对齐 x 轴时两侧写法必须一致
  4. y 轴同理：`splitLine` 不写（主题单源），只写 formatter / 单位后缀 / 固定 min-max；双轴图副轴的 `splitLine: { show: false }` 是语义，保留
  5. **time 轴内置两级标签（ECharts 5.6）页面不用管**：primary 年份标签默认 bold + 12px sans-serif，主题单源已打平——字号/字体与次级月份标签一致（10px mono），仅颜色深一档（`--text-secondary` vs 月份的 `--text-dim`）；改动只进 `timeAxis` 主题，禁止页面级 `rich.primary` 覆盖。真类目轴（期限 tenor、行权价、热力图矩阵）不适用本条
  迁移判定：同页出现 `2020-10-31` 与 `10/31` 两种标签、或 category 轴 data 是 ISO 日期数组，即为未迁移。存量已清零，新加守卫正是零误报时机；新增/改到的图必须走本条
- **折线线宽三档制（2 / 1.5 / 1，全站单源）**：`lineStyle.width` 只允许这三个值——
  **2** = 主序列（同图里要读的主线）、**1.5** = 次级 / 虚线 / 等权对比序列、**1** = 参考线
  （markLine、年线、零轴）。禁止 1.2 / 1.4 / 1.6 / 2.2 / 2.5 / 3 这类中间值：同一角色在
  不同页写法不一，两张图并排就能看出一个粗一个细（2026-11 全站普查：主序列曾散在
  1.6 / 2 / 2.2 / 2.5 / 3 五个值）。
  - 同一页里成对出现的图必须**共用一个常量**（参考 `rates/pricing.astro` 的 `CONV_LINE_W`），
    不各写字面量；改粗细只改那个常量。常量本身也必须取自这三档（`test_line_widths_use_three_tier_scale`
    连 `*LINE_W*` 常量的初值一并校）
  - 窄屏（画布 < 480px）由 `R._clampStroke` 统一乘 0.7 → 2→1.4 / 1.5→1.1 / 1→1，页面不另写
    窄屏线宽；宽屏用 `R.mkChart` 与页面内 `setOption` 重画两条路径都要过这个 clamp
    （`setOption` 绕开 mkChart 会把刚缩过的线粗改回去）
  - 取整写 `Math.round(width * 7) / 10`，不能写 `width * 0.7 * 10`：1.5 × 0.7 × 10 在 JS
    里是 10.4999…，`Math.round` 后得 1.0，次级线会和参考线并成一档
  - 单序列图（如 VIX 期限结构）同属主序列档，不用 3px 去强调——厚度差异只会让跨页对比
    失衡，要强调就靠圆点、端点读数、填充
- **「先看结构、再看数据」双层节奏**：面板第一屏给结论层（状态条/评分/报警/规则引擎叙事，一眼可读），下层给可交互的数据层（图/表/热力图），两层通过点击联动（点结论→定位数据，点数据→弹出明细）
- **微观数据须有宏观锚点**：展示单资产/单指标时，附带其在全局中的坐标（分组、分位、相对强弱），避免孤立数字
- **「历史坐标」分布图单源 `R.histContext()`**：把当前读数放回历史分布（山形密度 + IQR 深色带 +
  金色零轴 + 本/上窗口实心/空心点）——只此一处实现，页面不手搓直方图。入参
  `data = [[date, value], …]`（升序）、`opts.window`（滚动窗口观测数，默认 5）、`opts.unit`（变化量单位）；
  返回 `{ option, cur, prev, pct }`（pct = 本窗口变化的历史分位），样本不足（<20 个窗口）返回 null，
  调用方给空 option 让 `mkChart` 走统一空态。渲染 `R.mkChart(id, () => (hc ? hc.option : {}))`，
  注脚用 `R.secNote` 报「本窗口变化 · 历史分位 · 上一窗口」（参考实现：volatility/vix.astro 的 sec-hist 节）。
  前提：payload 里已有 ≥ window+20 个观测的长序列，没有就先加端点字段，别在前端抓短序列硬算
- **工具栏模式统一**：预设/模式切换按钮置顶（`.range-btn` 风格），日期范围按钮居右（`macro-common.js` 的 `MACRO_DATE_RANGES`），状态写进底部状态栏（`updateStatus()` 约定）
- **分析层 vs 展示层**：叙事文本由 Python 规则引擎（`*_analysis.py`）或前端常量表生成，前端不做复杂计算；图表数据走 `/api/*` 端点，静态部署走 `src/export_pages.py` 预渲染（新端点必须注册）
- **README 式空状态**：数据缺失时给出原因与修复命令（如「IBKR 未启动，运行 ./bin/fetch_xxx」），不白屏不静默
- **数据时效提示统一格式**：页面页头 `re-as-of` 统一为「**数据截至** [源] YYYY-MM-DD[ · 源 date]」——
  前缀固定「数据截至」，多源/双时点用 ` · ` 分段（如 treasury「TIC 2026-06-01 · Bill 占比/拍卖 2026-09-04」、
  inflation「月频 2026-07-01–2026-07-01 · 盈亏平衡 2026-09-04」）；月频区间写「月频 {起}–{止}」；
  日期一律 ISO。数据缺失显示空，不要自造前缀（「数据日期:」「快照时间 ·」等已废弃）。
  **页头只能由 `rates-common.js` 的 `R.setAsOf(...)` 写入**（组装走 `R.asOf`，textContent 直写 = 徽章丢失，
  守卫会拦）；口径注脚里拼时效文本仍可用纯文本的 `R.asOf` / `R.asMonth`，页面不写模板串。
  **口径三层徽章（BW Research 纪律本地化）**：`R.setAsOf` 按 `R.TIERS` 单源表给每段自动挂
  「披露 disc（官方/交易所/发行方直接披露，本站只转载）/ 估算 est（官方输入 + 模型/派生计算）/
  代理 proxy（度量对象无直接披露，用其他口径近似）」徽章；混合组段取最低层（宁保守）。
  新源标签必须先在 `TIERS` 表登记（漏登徽章静默不渲染，`test_as_of_labels_registered` 会拦）
- **页脚两行单源**：`TopicLayout` 的 `<footer class="re-foot">` 只有两行 —— ① 本页数据源/口径
  ② 免责 + 返回首页。全站级的来源枚举与「每日自动拉取」说明已删（前者与各页「数据源」重复，
  后者不是用户要看的信息），品牌已在左侧栏顶/浏览器 title 里，不在页脚重复。
  术语只用**「数据源」**（「数据来源」已废弃，守卫会红）。第 ① 行走 `<slot name="foot">`：各页只交
  一个空容器 `<div class="re-foot-page" slot="foot" id="re-foot"></div>`，文案**只走
  `rates-common.js` 的 `R.foot(gen, { src, note })` 组装**（页面不写模板串、不重复 id）；
  有研判段就传 analysis 的 `generator`（出「研判生成：规则引擎（LLM 预留）」），纯数据页传 `null`；
  **时间不写页脚**——页头 `#re-as-of` 已给，同页不重复两次。空行不占位（`.re-foot-page:empty`）。
  **构建版本放侧栏底部**（`.macro-nav-foot-note`，渲染「构建 2026-10-25 04:57 UTC · c4b02da」）：
  它说的是这次 build 而不是数据时点，与 `#re-as-of` 不重复；放侧栏是因为专题页/手机抽屉都看得到。
  **单源 = `api/build`**（`src/export_pages.py` 导出时写 `{at, sha}`，导出必在 astro build 之前）：
  专题页构建期 `readFileSync` 读它（dev 下文件不在则回退当前时间），SPA 运行时 `fetch('/api/build')` 填。
  两边必须同一份——各自取构建时钟会得到不同值（SPA 在 `public/` 下不走模板编译，拿不到构建期变量）。
  `sha` 取 `GITHUB_SHA` 前 7 位（Actions 自带，无需 workflow 改动；本地无则只显示时间）。
  侧栏原来那句「数据每个交易日自动更新 · 不构成投资建议」**两边都删**（专题页与页脚免责行重复；
  SPA 的免责已移到 `.status-bar .status-legal`——SPA 没有页脚，这是它唯一常驻底栏）。
  守卫：`test_pages_own_one_foot_slot` / `test_foot_text_only_via_r_foot` /
  `test_page_level_source_term_is_data_source`
- **head / 导航单源（Astro，ADR-0003）**：专题页 `<head>` 样板与**左侧专题树**由
  `frontend/src/layouts/TopicLayout.astro` 构建期统一渲染（页私有 head 追加走 `slot="head"`）；
  左侧树 + SPA 侧栏专题树唯一数据源 = `frontend/public/js/site-nav.js`（ESM：`export const SITE_NAV`，
  TopicLayout 构建期与 macro-view.js 运行时 import 同一份）。
  专题页左侧树**复用 SPA 那套 `.macro-nav*` 类**（样式单源在 `app.css`，不造平行组件），
  `body.re-has-side` 只在 ≥1025px 让位 240px，窄屏与内嵌（`body.embedded`）不让位；
  ≤1024 树收进抽屉，由 TopicLayout 渲染的 `#macro-nav-toggle`（☰）+ `.macro-nav-backdrop` 唤出
  （样式与行为与 SPA `macro-view.js` 同一套：toggle / backdrop / Esc）。
  **顶栏胶囊 Tab（`.re-nav`）已整条删除**（专题页任何宽度都不再有两套导航；它在窄屏会撑成
  2-4 排胶囊压住 `.page-toc`，且 11 个胶囊无当前项样式，根上就没法当层级导航）；
  当前页高亮 / 当前组展开由构建期算（SITE_NAV 的 `.html` 要先归一化成目录形态才能对上产物 URL）。
  新专题：写 .astro 页（套 TopicLayout）→ 在 `SITE_NAV` 登记即可（无别处白名单）
- **有子页的组入口页，子页导航小节统一叫「专题子页」**：`<Section title="专题子页">` 包
  `.link-grid`，并在本页 `page-toc` 胶囊里加同名字条目（锚点如 `sub-pages`）。assets/rates/liquidity
  曾各自叫「板块子页 / 子页入口 / 子页面」，跨组跳转时同一东西三个名字；守卫
  `tests/test_static_single_source.py::test_group_index_sub_page_section_named_consistently`。
  例外不适用该叫法：daily 的「沿着问题，进入专题」（跨专题导航）与 volatility 的无标题裸 grid
- **语义色两档制（图形档 / 文字档）**：`frontend/public/css/tokens.css` 里
  `--color-up/down/neutral/warn/warn-light/warn-deep/brand/hawk/dove` = **图形档**（只准用于
  填充 / 边框 / 线色），`--color-*-text`（每色逐一对应；`tokens.css` 另给四个历史短名别名
  `--up/--down/--flat/--warning` 直指文字档，`app.css` 的 `--accent-ink` = brand 的文字档），
  `color:` 只能用它。亮色下图形档当文字色只有 2.1–3.6:1（暗色达标），所以这个 bug 长期不暴露。
  `--accent-ink` 亮 #155ecb 5.69:1（页面底）、暗 #a5d3ff（卡面 10.99）—— 暗色也不别名回
  图形档：#58a6ff 对比虽过 AA，但满饱和纯蓝在暗底小字号下发颤，所以 brand 两档分开。ECharts 的 `label`/`axisLabel` 文字色走 `R.colors()` 的
  `greenText/redText/orangeText`。回归测试：`tests/test_semantic_text_contrast.py`
  （除对比度与三条 `*_color` 守卫外，还锁一条：DOM 内联 `style="…"` 里不得出现
  `reCssVar()` 的解析结果）
- **内联色只给引用，不给解析结果（「用哪个档」之外还有「什么时候解析」）**：写进 DOM 的
  `style="…"` 一律用 `var(--token)`；透明底/边框用
  `color-mix(in srgb, var(--token) N%, transparent)`（hex 后缀换算：`66`→40%、`1a`→10%、
  `18`→9%）。`reCssVar()` 把变量解析成字面 hex，字符串一进 DOM 就固化，用户切亮/暗主题
  不刷新页面就还是旧主题色 —— **它只该出现在 canvas 里**（ECharts `itemStyle`/`axisLabel`/`rich`、
  TradingView 线色），canvas 不认 `var()`/`color-mix`。同一个取色表两边都要用时，存 token 名
  单源 + 一个渲染期解析函数给 canvas（见 `cross-correlation.js` 的 `GROUP_TOKENS` / `GROUP_COLORS`）。
- **多端点页必须段级容错**：主端点用 `R.get`，其余一律 `R.getOpt`（任何失败返回 `null` 不抛）。
  根因：静态导出端 `src/export_pages.py` 的 `_safe()` 会跳过当日缺数据的端点，
  `frontend/public/api/…`（Astro directory 路由，**无 `.json` 后缀**：`/api/credit/stress` 而非
  `/api/credit/stress.json`）**可以合法 404** —— 用 `R.get` 进 `Promise.all` 会让一个源挂 =
  整页空白。缺源段自己渲染空态（`R.fail`），其余段照常。`R.fail(ids, e)` 里的 id 必须在同页有
  `id="…"`（否则静默什么都不做）。后端字段同理：名字像第三方原文的（`i.name` 等）先回查真实来源，
  别信字段名
- **数字 / 涨跌 / 转义单源**：格式化数字走 `R.num`，涨跌 chip 走 `R.chgSpan`，HTML 转义只走
  `R.esc`（三者都在 `rates-common.js`），页面不造平行 helper。`R.table(headers, rows, formatters,
  keys, html)` 第 5 参 `html=true` 时**默认**格式化器会转义，但**显式** formatter 返回的 markup
  不转义（它们要着色 `<span>`，自己负责转义）
- **无图页声明 `chart={false}`**：`TopicLayout` 的 `chart` prop 控制是否加载 `echarts.min.js`
  （1 MB 同步阻塞）；卡片/表格页必须传 `chart={false}`
- **前端约定守卫测试**：`tests/test_static_single_source.py`（≥2 端点页必用 `R.getOpt`、
  `R.fail` 目标 id 存在、转义只走 `R.esc`、「数据截至」只走 `R.asOf`、每个字面量
  `'/….html'` 链接都要有 `_redirects` 重写行（#26，漏一行即静默 404；刻意不查孤儿），
  另含 `node --check` 过全部 `is:inline` 脚本）。改前端收尾必跑：`uv run python -m pytest tests/test_static_single_source.py
  tests/test_semantic_text_contrast.py -q` + `cd frontend && npm run build`
- **表格卡内节奏单源（出血 + 首列光学补偿）**：`special.css` 的 `:is(.re-section, .fx-group, .re-panel) >
  .re-table-wrap:has(> .re-table:only-child)` 把表头色带铺到卡片边（实测距卡内缘 9px），首列文字回内容栅格线
  （21px）再 +1px 光学补偿。**新表想要这个节奏，宿主必须是带卡面的块（`.re-section` / `.fx-group` /
  `.re-panel`）且 wrap 里只能有表**：标题/注写在 wrap 外作卡的直接子元素（写进去会被出血推出内容线）；
  段里只有一张表又没有自带卡面子元素的，给 `<Section card>` 而不是手包 `.re-section`（后者会接管标题字号）。
  三类**故意不出血**：多列网格的列（commodities 3 列 / `eq-radar-grid` / `vol-top-row` —— 各列色带本就与
  自己那列的 h3 对齐，出血会伸进 12px 列间隙相撞）、自带内缩边框的 `.pm-raw` 虚线框与 `.re-scroll-y` 滚动盒
  （相对自己那层对齐）。全站实测 73 张 = A 形 52 + 上述 21
- **伴读抽屉在宽屏是分栏，不是浮层**：`html.ai-pane` 时 `body` 加 `padding-right: var(--ai-w)`（专题页普通块流 /
  SPA 的 `100dvh` flex 壳都吃这一条，34 个专题页零改动），抽屉仍 `fixed` 在右缘，左缘 `.ai-grip` 可拖宽。
  三个数**单源在 `js/ai-pane.js`**：min 320（操作条 3 钮 + ⋯ 实测 ~230、抽屉内距后可用 295）、max `min(640, 100vw−1004)`（正文内宽地板 700）、
  断点 1324 = 240 导航 + 700 地板 + 64 内距 + 320。要用这套判断就 import 那个模块，别在 CSS/页面里再写一遍断点；
  拖拽改宽会让整页图表重排，所以 50ms 节流（treasury 一页 9 张 ECharts）。
  三条容易踩回去的：① 拖拽柄命中区细指针 11px、`pointer: coarse` 24px（iPad 横屏 1366 正好落进分栏档，
  11px 手指捏不住）；② 宽度偏好只在**真拖过**之后落盘，零位移点击不能把「按视口夹过的值」写进去；
  ③ 关抽屉时让位要延后 220ms（等 transform 滑完），否则抽屉宽度会在动画中途从 `--ai-w` 硬跳回 380。
  守卫：`tests/test_ai_pane.py`
- **操作条贴输入框上沿，浮钮全宽度可贴边**：`新对话/历史/存笔记` 在 `.ai-foot` 第一行 `.ai-tools`（⋯ 收
  导出/设置），抽屉头只留标题 + ✕ —— 宽屏分栏后抽屉有一整屏高，放头部离输入框 845px（1600×1000 实测）。
  ⋯ 菜单在底部只能 `bottom: calc(100% + 4px)` 往上弹；`.ai-float` 桌面与窄屏都可拖拽、松手贴最近一侧只露
  24px，位置 `{side,y}` 记 localStorage、跨 768 沿用，别再把拖拽门禁写回 `isNarrow()`。
  **浮钮只有一档**：右下角 40px 圆胶囊（手机那套 FAB），任何宽度都不改形态 —— 原先桌面另画一个
  右上角 30px 直角钮（会跟页头「数据截至」抢位）已删；`.re-header` 也不再为它让 20px。守卫：`tests/test_ai_drawer_layout.py`
- **已审计过的死路（勿重开）**：全站零自实现手势，不加 `touch-action`（加了反而禁掉表格纵向滑动）；
  例外只有两处拖拽控件（`.ai-float` 浮钮拖拽（全宽度）、分栏 `.ai-grip`）——它们的 `touch-action: none` 是手势前提，
  别把这个例外当成「可以给内容容器加」的先例；
  触控目标门槛是 **24 CSS px**（WCAG 2.2），44 是 iOS pt / Android dp，`.range-btn` 实算 ≈24.4px 已过线

### 9. 前端视觉调试回路（像素级对齐 / 部署验证）

> 起因：跨资产相关性热力图改 `grid.left` 70→40→10 肉眼无变化，以及表格首列对齐普查，
> 摸出一套「量→改→验」的回路。临时探针脚本不入库（`/tmp/re_*.py` 重启即没），
> 按下面描述重写即可。

**预览只有 `:4321`**：`cd frontend && npx astro dev`。改 `src/pages/*.astro` / `public/css` / `public/js` 即时生效；
导出的 API JSON 在 `public/api/` 下，dev 直接能读，**不需要后端**。注意它监听 IPv6 `::1`，
用 `http://localhost:4321/`，`127.0.0.1` 连不上。`:8000`（`src.server`）发的是 `frontend/dist/` 构建产物，
改 `.astro` 看不到，别拿它迭前端。

**量像素用 Playwright**（`uv run python` + async）：`goto(wait_until="domcontentloaded")` 后
`wait_for_timeout(2200)` 等 JS 填完卡。量文字左缘用 `Range.selectNodeContents(th)` 取 rect，
再减去卡片 rect（卡边框 1px + padding 20px → 内容栅格线 = 21px）。

**ECharts 图内部几何**：`echarts.getInstanceByDom(el).convertToPixel({gridIndex:0},[0,0])` / `[1,0]`
反推栅格矩形与格宽。**热力图这类不透明填充的图，用「找第一个非透明像素」量不到文字** ——
要走亮度过滤（`250 < r+g+b < 620 && max-min < 45` 只留深色文字墨迹）。

**CSS 四条坑（都踩过）**：
- **ECharts 主题会深合并进每个 option**：`js/echarts-theme.js` 的 `grid` 带 `containLabel: true`，
  所以页面里写 `grid.left` 是「含轴标签的外边距」，不是格子位置 —— 标签宽 ~47px 时，
  `left` 从 70 改到 10 全都触底，数值小于标签宽就是噪声。要验证就浏览器内 `inst.setOption({grid:[{left:v}]})`
  重测，别猜
- **`--re-cell-pad-x` 自相抵消**：出血的 `margin` 与单元格 `padding` 用同一个变量，
  调它色带跟着走、首列文字纹丝不动（实测 12→24 时色带 -11→-23px、文字钉死 21px）。
  想动首列文字只加 `padding-left`（光学补偿那 1px 就是这么来的）
- **`:has()` 是「含有」不是「只含有」**：`:has(> .re-table)` 照样命中 wrap 里还有标题/注/筛选器的表，
  出血会把那些文字一起推出内容栅格线（equities 目标价表的标题 21→9px，守卫从来没生效过）。
  要「只有表」写 `:has(> .re-table:only-child)`
- **`:has()` 里嵌 `:has()` 在 Chrome 直接抛 SyntaxError**（连 `querySelectorAll` 都跑不动），
  所以「段内只有单表且无其他卡面子元素」这类结构判别没有 CSS-only 的路，
  得在源码落一个类（`Section.astro` 的 `card` prop → `.re-panel`）

**Playwright 注入的 CSS 每次 `goto` 后被清**：多页扫描要在 goto 之后重新 `add_style_tag`；
且注入式原型**只能证明「新规则命中什么」，证不了「删掉旧规则会掉出什么」**（只加不减），
真改 CSS 文件后必须复跑全站普查。

**部署验证两条**：
- 等结果用轮询 `gh run view <id> --json status --jq .status` 直到 completed，**别用 `gh run watch`**
  （非 TTY 只打一次状态快照就 exit 0，假成功）
- curl 线上产物 grep 改动关键字之前，**先确认这次请求本身成功**：本地代理 TLS 抖时
  curl 会留下半截 HTML 甚至空文件，grep 计数 0 会被当成「没上线」。认 `http_code` + 字节数
  （和本地 `frontend/dist/` 对照）再认 grep；连 1.1.1.1 都超时的时候，验不了不等于没生效。

---

## 常用的 pi 技能

| 场景 | 技能 | 说明 |
|------|------|------|
| 新 fetcher | `python-patterns` | 宏观 fetcher 用 upsert_timeseries 全量模式 |
| 调试 bug | `diagnosing-bugs` | 定位数据不更新、指标计算错误等问题 |
| 查 yfinance 用法 | `find-docs` | 获取 yfinance / pandas / ib_insync 的 API 文档 |
| 指标代码审查 | `ponytail-review` | 检查是否过度抽象、引入不必要依赖 |
| 分析特定股票 | `yfinance-data` | 拉取实时行情、基本面数据 |
| 盘前复核/交易计划 | `planning-trades` | 做空/做多挂单计划、盘前实时价（`uv run python -m src.stock_snapshot {X} --oi`）、GEX 验证 |
| 期权分析 | `options-payoff` | 可视化期权盈亏曲线 |
| 财报前瞻/复盘 | `earnings-preview` / `earnings-recap` | 财报前预期简报 / 财报后结果与股价反应分析 |
| 分析师预期趋势 | `estimate-analysis` | EPS/营收预期修正趋势追踪 |
| 写 commit | `git-commit` | 生成规范的 commit message |

---

## 关键 API 速查

### 数据质量

```python
from src.fetchers.quality import DataPoint, QAStatus

dp = DataPoint(metric="CPI", source="FRED / CPIAUCSL", formula="YoY %")
dp.value = 3.2
dp.as_of = "2025-06-01"
dp.mark_ok()   # QAStatus.OK
dp.mark_error("API timeout")  # QAStatus.ERROR
```

### 指标计算

```python
from src.indicators import load_data, compute_all_indicators

df = load_data("data/AAPL.csv")
df = compute_all_indicators(df)  # 返回带所有指标列的 DataFrame
# 列: MA5/10/20/50/60/120/200, RSI, MACD/MACD_hist/MACD_signal,
#      BB_lower/BB_mid/BB_upper/BB_width/BB_squeeze, ATR, vol_MA20/vol_ratio,
#      ADX/DMP/DMN, STOCH_k/STOCH_d, SUPERT/SUPERT_dir,
#      OBV, CCI, MFI, CDL_* (62 种 K 线形态，已剔除十字星/捉腰带高频噪声)
```

### 配置扩展

```python
# 在 src/config.py 中：
# - FRED_SERIES: 新增分类 {category: {metric: series_id}}
# - YF_TICKERS: 新增 yfinance 标的
# - IBKR_SYMBOLS: 新增 IBKR 品种
# - COMMODITY_FUTURES: 新增期货品种
```

---

## Agent skills

### Issue tracker

Issues 与 specs 走 GitHub Issues（gh CLI 读写）。见 `docs/agents/issue-tracker.md`。

### Triage labels

五个默认 triage 标签（needs-triage / needs-info / ready-for-agent / ready-for-human / wontfix）。见 `docs/agents/triage-labels.md`。

### Domain docs

单上下文布局：根级 CONTEXT.md + docs/adr/。见 `docs/agents/domain.md`。

## 自定义 Agent 定义

### agent: 分析助手

分析指定股票/指数的技术面，生成综合评分报告。

> 注意：所有 Python 脚本执行必须用 `uv run` 前缀。

```yaml
---
name: 分析助手
description: 对指定股票或指数运行技术分析，输出 Rich 格式的评分报告。适用于 ask about a stock, 分析 AAPL, 看看 MSFT 的技术面。
tools: read, bash, write
thinking: medium
---

1. 确定品种名（从用户输入提取，如 AAPL、MSFT、SPX）
2. 检查 `data/stocks/{SYMBOL}.csv` 或 `data/indices/{SYMBOL}.csv` 是否存在
3. 运行 `uv run python -m src.analyze data/{type}/{SYMBOL}.csv`
4. 如果文件不存在，提示用户先用 `./bin/fetch_ibkr --symbols {SYMBOL}` 拉取
5. 返回分析结果，解读关键指标信号
```

### agent: 数据维护

管理数据管道的日常运维：拉取、检查、修复数据。

> 优先用 `./bin/fetch_*` 脚本（内部已用 uv run）；直接跑 Python 文件时加 `uv run` 前缀。

```yaml
---
name: 数据维护
description: 执行数据拉取、检查数据完整性、处理缺失数据。适用于 update data, 拉取数据, 检查数据完整性。
tools: read, bash, write
thinking: low
---

1. 确认用户想拉取的数据范围（全部 / FRED / IBKR / CBOE / yfinance / 期权 / 期货）
2. 执行对应 `./bin/fetch_*` 脚本
3. 检查数据目录中最新的日期是否更新到当天/前一个交易日
4. 如遇连接失败（TWS 未启动 / API 超时），给出明确的修复步骤
5. 报告本次更新概况
```

### agent: 配置修改

修改项目配置：新增/删除数据品种、调整参数。

> shell 脚本走 `./bin/`，Python 脚本走 `uv run python`。

```yaml
---
name: 配置修改
description: 修改 FRED 系列、IBKR 品种、yfinance 标的、或运行参数。适用于 add new stock, 新增 FRED 系列。
tools: read, bash, edit, write
thinking: low
---

1. 读 `src/config.py` 了解当前配置结构
2. 确定修改范围：
   - FRED 系列 → 修改 `FRED_SERIES` 字典，按分类添加
   - IBKR 品种 → 修改 `IBKR_SYMBOLS` 列表
   - yfinance 标的 → 修改 `YF_TICKERS` 字典
   - 期货品种 → 修改 `COMMODITY_FUTURES` 字典
   - 运行参数 → 修改 `IbkrConfig` / `Config` dataclass
3. 同步更新 `docs/DATA_CATALOG.md` 中的表格
4. 新增品种时确保数据目录存在
```

### agent: 期权分析

运行 GEX 计算，分析期权墙和 Gamma Flip 点。

> 必须用 `uv run python src/compute_gex.py` 执行。

```yaml
---
name: 期权分析
description: 计算 Gamma Exposure 和期权墙，识别支撑/阻力位。适用于 gex, 期权墙, gamma exposure, 计算 GEX。
tools: read, bash, write
thinking: medium
---

1. 确认品种（默认 AAPL）
2. 检查 TWS/IB Gateway 端口：4001（实盘只读，快）或 4002（模拟，慢）
3. 运行 `uv run python src/compute_gex.py --symbol {SYMBOL} --port 4001 --batch-size 50`；当天重跑加 `--reuse-greeks`
4. 解读结果：
   - 最大正 GEX 行权价 = dealer 做多 gamma → 支撑位
   - 最大负 GEX 行权价 = dealer 做空 gamma → 阻力位
   - Gamma Flip 区域 = GEX 由正转负的过渡区间
   - 净 GEX > 0 → 市场趋于稳定；净 GEX < 0 → 波动可能放大
```

### agent: 期货分析

查看期货曲线结构、主力合约价差、期限结构。

> 数据拉取走 `./bin/fetch_commodities`，分析脚本走 `uv run python`。

```yaml
---
name: 期货分析
description: 分析商品期货各合约数据，查看期货曲线。适用于 futures, 期货曲线, 查看期货。
tools: read, bash
thinking: medium
---

1. 确定品种（如 GC、CL、ES）
2. 列出 `data/commodities/{SYMBOL}/` 下的所有 CSV 文件
3. 读取各合约的最新收盘价，展示期限结构
4. 计算主力合约（最近月）和次主力合约的价差
5. 如数据不存在，提示先用 `./bin/fetch_commodities --symbols {SYMBOL}` 拉取
```
