"""数据时效断言 —— Actions 收尾用：job 绿不代表数据新鲜。

用法：
    uv run python -m src.data_freshness      # 打印全表，有落后项则 exit 1

动机（两次真实事故都是「异常被吞、job 全绿」）：
- 2026-09：fredapi 0.5.x 元数据抛 ValueError 被 per-series except 吞掉，
  data/fred/_release_dates.csv 静默冻结近一个月。
- AGENTS.md 记录在案：Actions 漏配 YF_NO_PROXY，options_structure 静默停更 12 天。

本模块不看退出码，只看**产物的末观测日期**：每个数据集给一个「允许落后天数」
（= 源固有滞后 + 周末/发布抖动余量），超线即失败。阈值宁可漏报不误报——
目标是抓住「静默冻结一周以上」，不是抓当天晚几小时。

日期预算之外另有两条**值维断言**：us_indices_placeholder_msg（asset_prices 这类
「拉取日为 key」的快照可能日期新鲜、值是复制（2026-10-13 占位行事故），
在收盘确认窗用交叉 ETF 作证单独拦）与 roster_year_msg（票委名册只有 year 列，
跨年不换 = fetch_roster 停了，页面会把去年的人当现任票委展示）。

不覆盖：逐标的价格文件（单只失败已由步骤级 FAILED_LIST 标红）、SEC 原文、
内部人 Form 4（逐标的 irregular）、GEX/options 网格（本地 IBKR）。
新增 fetcher 时在 CHECKS 补一行。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import TypedDict

import pandas as pd

from .analysis_utils import sessions_since
from .clock import ET
from .config import ROOT


class Check(TypedDict):
    """一条时效检查。

    kind="csv"      取单个 CSV 的末观测日（column 缺省用首列）
    kind="json_dir" 取目录下文件名里的最新日期（{YYYYMMDD}.json 快照）
    kind="csv_dir_globs" 同 json_dir，但扫目录下 *.csv（raw_{sym}_{YYYYMMDD}.csv）
    kind="kalshi_forward" 合约在交易看 CSV 末行，全部结算后看同目录 kalshi_status.json
    kind="ahead"    日历型：末行日期必须领先今天至少 budget 天
    """

    path: str
    kind: str
    budget: int
    note: str
    column: str | None
    require: str | None
    calendar: str | None


def _c(
    path: str,
    budget: int,
    note: str,
    kind: str = "csv",
    column: str | None = None,
    require: str | None = None,
    calendar: str | None = None,
) -> Check:
    """require=只统计该列非空的行（文件里混着未完成行时用）。

    calendar="XNYS" 时预算按交易日计（周末与假日不计），否则按日历日。
    """
    return {
        "path": path,
        "kind": kind,
        "budget": budget,
        "note": note,
        "column": column,
        "require": require,
        "calendar": calendar,
    }


# budget 单位=天：日频统一 6（周末 2 天 + 发布抖动），周频/月频按源节奏放宽。
D = 6
CHECKS: list[Check] = [
    # 事故先例：FRED 元数据（列是 last_updated，不是 date）
    _c("data/fred/_release_dates.csv", D, "FRED 元数据", column="last_updated"),
    _c("data/fred/rates/rates.csv", D, "FRED 日频利率"),
    _c("data/fred/volatility/volatility.csv", D, "信用页主序列 VIX/HY_OAS/IG_OAS"),
    _c("data/fred/inflation/inflation.csv", D, "盈亏平衡日频"),
    _c("data/fred/credit/credit.csv", D, "FRED 信用利差"),
    _c("data/fred/tips/tips.csv", D, "TIPS 实际利率"),
    _c("data/fred/liquidity/liquidity.csv", D, "准备金/回购等流动性"),
    _c("data/fred/liquidity/srf.csv", D, "SRF 使用量"),
    _c("data/fred/liquidity/cfets_swap_points.csv", 8, "CFETS 掉期点"),
    _c("data/fred/liquidity/tsy_operations.csv", 10, "RMP/POMO 明细", column="date"),
    _c("data/fred/rates/cgb.csv", D, "中国国债收益率"),
    _c("data/euro_sovereign/yields.csv", D, "欧元区 10Y 主权利率（CNBC）"),
    _c("data/fred/fx/fx.csv", 12, "FRED 汇率（周频抖动大）"),
    _c("data/fred/sentiment/sentiment.csv", 14, "信心指数"),
    _c("data/fred/labor/labor.csv", 14, "劳动市场（含周频初请）"),
    _c("data/fred/labor_market/labor_market.csv", 68, "月频失业率等（波峰 61+余量）"),
    _c(
        "data/fred/producer_prices/producer_prices.csv",
        75,
        "月频 PPI（obs 月初，发布 T+40，波峰 68+余量）",
    ),
    _c("data/fred/growth/growth.csv", 90, "月频增长，两个发布周期"),
    _c("data/fred/consumption/consumption.csv", 90, "月频消费"),
    _c("data/china/nbs_household.csv", 150, "国家统计局居民收支（季度）"),
    _c("data/china/nbs_monthly.csv", 75, "国家统计局月度发布稿"),
    _c("data/nyfed_household/household_credit.csv", 180, "NY Fed 家庭债务（季度）"),
    _c("data/challenger/challenger.csv", 70, "Challenger 月度裁员"),
    _c(
        "data/ai_cycle/cloud_disclosures.csv",
        150,
        "SEC 云分部披露（季度）",
        column="period_end",
    ),
    _c(
        "data/financials/MSFT/cashflow_quarterly.csv",
        150,
        "MSFT 季度现金流",
        require="Operating Cash Flow",
    ),
    _c(
        "data/financials/GOOG/cashflow_quarterly.csv",
        150,
        "GOOG 季度现金流",
        require="Operating Cash Flow",
    ),
    _c(
        "data/financials/AMZN/cashflow_quarterly.csv",
        150,
        "AMZN 季度现金流",
        require="Operating Cash Flow",
    ),
    _c(
        "data/financials/META/cashflow_quarterly.csv",
        150,
        "META 季度现金流",
        require="Operating Cash Flow",
    ),
    _c("data/fred/tic/tic.csv", 150, "TIC 海外持仓，源滞约 3 个月"),
    _c("data/cboe/volatility.csv", D, "CBOE 30 波动率与相关性指数"),
    _c("data/cboe/put_call.csv", D, "CBOE 每日 Put/Call 比值"),
    _c("data/ofr/fsi.csv", 10, "OFR 金融压力指数（源约 T+2）"),
    _c("data/shapiro/shapiro.csv", 90, "FRBSF 供需分解（源约 T+2 月）"),
    _c("data/sce/sce.csv", 72, "NY Fed SCE 月频（发布 T+38，波峰 67+余量）"),
    _c("data/barchart/volatility_snapshot.csv", 8, "Barchart 波动率 30 指数"),
    _c("data/cot/cot.csv", 16, "CFTC COT 周频"),
    # ONI 是三月滑窗，末行标记是窗口中心月：JAS（08-01）10 月初才发、ASO（09-01）要等
    # 10 月过完 11 月初才发 → 跨月波峰 ≈96 天。按「当下年龄 + 小余量」标会每逢月末误报。
    _c("data/macro/enso.csv", 105, "NOAA ONI 指数（三月滑窗，末行是窗口中心月，跨月波峰 96 天）"),
    _c("data/commodities/etf_holdings.csv", D, "贵金属 ETF 持仓（GLD/SLV 官方日度）"),
    # 末行是「月初标记」（2026-09 = 9 月），要等次月月初才发布 → 跨月波峰 ≈63 天
    _c("data/wgc/etf_flows.csv", 70, "WGC 区域 ETF 流入（月频，月初标记，次月月初发布）"),
    _c("data/wgc/wgc_holdings.csv", 50, "WGC 全球黄金 ETF 总持仓（月频，同上）"),
    _c("data/fx/fx_pairs.csv", D, "外汇 16 对日线"),
    _c("data/etf/pool_prices.csv", D, "精选池 ETF 日线"),
    _c("data/etf_flows/etf_flows.csv", 8, "BTC 现货 ETF 资金流"),
    _c("data/etf_flows_eth/etf_flows_eth.csv", 8, "ETH 现货 ETF 资金流"),
    _c(
        "data/btc_dominance/btc_dominance.csv",
        D,
        "BTC/ETH Dominance（CoinGecko 日快照）",
    ),
    _c("data/crypto_basis/basis.csv", 10, "CME BTC 基差（丢末根未完成 bar）"),
    _c("data/short_selling/finra_daily.csv", 8, "FINRA 卖空量（源约 T+1）"),
    # mspd 是 bill_share_daily 的口径锚（月末未偿）：它停更时日频派生序列仍推进到当天，
    # 只查派生文件的末行日期会永远绿 → 分母冻结、占比静默漂移而无人发现。
    _c("data/treasury/mspd.csv", 45, "MSPD 月末未偿（Bill 占比锚）", column="record_date"),
    # 查 auction_date 而不是 issue_date：后者领先前者最多 8 天（52-Week Bill 4 周、
    # Note 8 天），用它当末观测日会让「8 天预算」实际变成 16 天，且靠未来日期撑绿。
    # require 同理：文件里混着「已公告未拍卖」的结果空行，按日期最大值判定会被
    # 公告行顶到未来场次（2026-10 就这样把结果停更 13 天报成「落后 5 天 ok」）。
    _c(
        "data/treasury/auction_results.csv",
        8,
        "国债拍卖结果",
        column="auction_date",
        require="bid_to_cover_ratio",
    ),
    _c("data/rate_expectations/fomc_probabilities.csv", D, "FOMC 概率"),
    _c("data/rate_expectations/zq_futures.csv", D, "ZQ 期货快照"),
    _c("data/breadth/abv.csv", D, "市场广度 ABV"),
    _c("data/indices/NDX.csv", D, "NDX 全历史日线"),
    _c("data/analyst/ndx_targets.csv", 8, "NDX 分析师目标价"),
    _c("data/china/399006.SZ_daily.csv", D, "创业板指日线（国证指数）"),
    _c("data/china/300308.SZ_daily.csv", D, "中际旭创日线"),
    _c("data/china/300502.SZ_daily.csv", D, "新易盛日线"),
    _c("data/china/indices/000300.SS.csv", 2, "沪深300 日线", calendar="XSHG"),
    _c("data/china/indices/HSTECH.csv", 2, "恒生科技日线", calendar="XHKG"),
    _c("data/china/equities/600519.SS.csv", 2, "A 股核心龙头日线（贵州茅台）", calendar="XSHG"),
    _c("data/china/equities/0700.HK.csv", 2, "港股核心龙头日线（腾讯控股）", calendar="XHKG"),
    _c("data/china/rates/cgb_curve.csv", 2, "中债全曲线与 AAA 信用曲线", calendar="XSHG"),
    _c("data/china/liquidity/interbank_rates.csv", 2, "中国银行间资金利率与 LPR", calendar="XSHG"),
    _c("data/china/liquidity/pbc_omo.csv", 3, "人民银行公开市场操作", calendar="XSHG"),
    _c("data/china/credit/tsf_money.csv", 55, "人民银行社融与 M1/M2（月频）"),
    _c("data/china/macro/pmi.csv", 50, "国家统计局制造业/非制造业 PMI（月频）"),
    _c("data/china/macro/industrial.csv", 55, "规模以上工业增加值（月频）"),
    _c("data/china/macro/trade.csv", 55, "海关月度货物进出口（月频）"),
    _c("data/consensus/history_cn.csv", 2, "中国共识状态留痕（亚太收盘定稿）", calendar="XSHG"),
    _c(
        "data/china/300308.SZ_quarterly.csv",
        150,
        "中际旭创季度财报",
        require="revenue_cny",
    ),
    _c(
        "data/china/300502.SZ_quarterly.csv",
        150,
        "新易盛季度财报",
        require="revenue_cny",
    ),
    _c("data/treasury/bill_share_daily.csv", 8, "日频 Bill 占比（派生）"),
    _c("data/consensus/history.csv", 6, "共识状态留痕（派生；工作日票龄 2 + 周末余量）"),
    _c("data/treasury/dts_cashflows.csv", 10, "DTS 现金流"),
    # 日历型：末行不得早于**美东**今天（预算 0）。预算给 1（要求领先今天）每个周期都会
    # 误报一次：fiscaldata 与 TA_WS 只在周四公布下一周场次，末行正好是当天时日历还没被
    # 下一周顶开，当天美东上午的班次就整片标红（2026-10-29 连挂三班）。末行落到昨天才能
    # 说明源停更——那时任何一班都会红，检出延迟只多半天的日界。
    _c(
        "data/treasury/upcoming_auctions.csv",
        0,
        "拍卖日历不得早于今天",
        kind="ahead",
        column="auction_date",
    ),
    _c("data/yfinance/asset_prices.csv", D, "yfinance 资产快照"),
    # fed 两件：发布节奏 irregular，blackout 期可连空三周
    _c("data/fed/speeches.csv", 30, "官员演讲", column="date"),
    _c("data/fed/statements.csv", 90, "声明/纪要", column="date"),
    _c("data/options_structure", D, "期权结构快照", kind="json_dir"),
    # raw 链是选点的逐合约明细（JSON 快照里没有），单独查：
    # 两者节奏可以不一致——2026-10 就出现过「JSON 每天更新、raw 却停在 3 天前」，
    # 因为 raw 当时被 .gitignore 排除，Actions 产出的 raw 从没入库。
    # 预算只给 2 个交易日（不是日频那 6）：缺一个交易日就是选点的到期日/行权价
    # 已经不是市场当前盘口，拿它算年化收益会偏。按交易日计——否则每逢周一
    # （周五数据距周一 3 个日历日）都会假红。
    _c(
        "data/options_structure",
        2,
        "期权链 raw（选点明细）",
        kind="csv_dir_globs",
        calendar="XNYS",
    ),
    # Wheel 看板由 daily-full 在 options_structure + 日线之后落盘（导出端只读它，
    # 因为真实期权链 raw_*.csv 不入库）；缺它 = 线上选点会退化成 BSM 估算
    _c("data/wheel", D, "Wheel 看板快照", kind="json_dir"),
    _c("data/crypto_derivatives", D, "加密衍生品快照（7×24）", kind="json_dir"),
    _c("data/coinglass", D, "Coinglass 聚合快照", kind="json_dir"),
    _c("data/polymarket", D, "Polymarket 预测市场快照", kind="json_dir"),
    _c("data/cme_futures", 8, "CME BTC 期货仓位快照", kind="json_dir"),
    # GPU 算力价格：Ornn 指数按业务日发布，周末自然缺两日；报价与 Kalshi 阶梯每日累积
    _c("data/compute/ornn_index.csv", 4, "Ornn 算力指数"),
    _c("data/compute/quotes.csv", 4, "Vast 算力盘口快照"),
    # 周频：最坏情况跨周末 7 天 + 源改写延迟，预算 12 天仍能抓住连续两周停更
    _c("data/compute/market_weekly.csv", 12, "GetDeploying 周频算力中位"),
    _c(
        "data/compute/forward_curve.csv",
        4,
        "Kalshi 算力远期阶梯（合约全部结算后按抓取状态判定）",
        kind="kalshi_forward",
    ),
    _c("data/compute/list_prices.csv", 10, "AWS/Azure GPU 挂牌价"),
]


def _from_filename(names: list[str], not_after: date | None = None) -> date | None:
    """从文件名取最新有效日期；快照日期不能超过本次审计日。"""
    found = []
    for n in names:
        m = Path(n).stem[-8:]
        if len(m) != 8 or not m.isdigit():
            continue
        d = datetime.strptime(m, "%Y%m%d").date()
        if not_after is None or d <= not_after:
            found.append(d)
    return max(found) if found else None


def _oldest_symbol_date(
    names: list[str], not_after: date | None = None, expected: list[str] | None = None
) -> date | None:
    """取每个标的最新有效日期中的最早值；任一预期标的缺失即返回 None。"""
    by_symbol: dict[str, date | None] = {}
    for n in names:
        stem = Path(n).stem
        stamp = stem[-8:]
        if len(stamp) != 8 or not stamp.isdigit():
            continue
        symbol = stem[:-9]
        by_symbol.setdefault(symbol, None)
        d = datetime.strptime(stamp, "%Y%m%d").date()
        if not_after is not None and d > not_after:
            continue
        if by_symbol[symbol] is None or d > by_symbol[symbol]:
            by_symbol[symbol] = d
    if expected is not None:
        dates = [by_symbol.get(f"raw_{s}") for s in expected]
        if any(d is None for d in dates):
            return None
        return min(d for d in dates if d is not None)
    if not by_symbol or any(d is None for d in by_symbol.values()):
        return None
    return min(d for d in by_symbol.values() if d is not None)


def _last_csv_date(path: Path, column: str | None, require: str | None = None) -> date | None:
    """CSV 末观测日（首列或指定列；非日期列返回 None）。

    先转字符串再取前 10 字符，避开两个具体坑：
    - `20260903` 是 int，pandas 当 epoch 纳秒 → 解成 1970（fed 文件）
    - `2026-08-17 15:15:50-05` 混时区 → to_datetime 直接抛错（_release_dates）
    取 ISO 前缀（天）后两者统一能解。

    require=只统计该列非空的行；该列不存在→None（宁可报 MISSING，不静默放行）。
    """
    df = pd.read_csv(path, low_memory=False)
    if df.empty:
        return None
    if require:
        if require not in df.columns:
            return None
        df = df[df[require].notna()]
        if df.empty:
            return None
    col = column if column and column in df.columns else df.columns[0]
    s = df[col].dropna().astype(str).str.slice(0, 10)
    try:
        dts = pd.to_datetime(s, errors="coerce", format="mixed").dropna()
    except Exception:
        return None
    return None if dts.empty else dts.max().date()


def _kalshi_forward_date(fwd: Path, today: date | None) -> date | None:
    """Kalshi 阶梯的可用最新日：有在交易合约时看 CSV 末行，全部结算后看抓取状态。"""
    csv_date = _last_csv_date(fwd, None) if fwd.exists() else None
    status_path = fwd.with_name("kalshi_status.json")
    if not status_path.exists():
        return csv_date
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return csv_date
    if status.get("state") != "no_active":
        return csv_date
    try:
        checked = datetime.strptime(str(status.get("last_checked")), "%Y-%m-%d").date()
    except ValueError:
        return csv_date
    if today is not None and checked > today:
        return today
    return checked


def _trading_days(last: date, today: date, calendar: str = "XNYS") -> int:
    """落后交易日数：复用 analysis_utils.sessions_since 按指定交易所日历计算。"""
    return sessions_since(last, today, calendar=calendar)


def latest(path: Path, chk: Check, today: date | None = None) -> date | None:
    """该数据集当前可用的最新观测日；文件缺失/为空/解析失败 → None。"""
    if chk["kind"] == "json_dir":
        return _from_filename([p.name for p in path.glob("*.json")], today)
    if chk["kind"] == "csv_dir_globs":
        # 目录下多个文件，日期在文件名末尾（raw_NVDA_20261027.csv）
        from .options_structure import SYMBOLS

        return _oldest_symbol_date([p.name for p in path.glob("*.csv")], today, SYMBOLS)
    if chk["kind"] == "kalshi_forward":
        return _kalshi_forward_date(path, today)
    if not path.exists():
        return None
    return _last_csv_date(path, chk.get("column"), chk.get("require"))


def audit(
    root: Path,
    today: date,
    checks: list[Check] | None = None,
    et_today: date | None = None,
) -> list[tuple[str, str, int | None, str, int]]:
    """返回 (状态, 数据集, 落后天数, 说明, 预算)；状态 ok / STALE / MISSING。

    文件名快照只采用审计日当日或更早的文件，避免未来文件掩盖停更。
    et_today=日历类（ahead）的基准日：CSV 里的日期是美东场次日，拿 UTC 日期比会在
    daily-full 被延迟跨过 UTC 零点时整差一天（2026-10-29 就这样误报过）。
    带 calendar 的检查里「落后天数」是交易日数，不是日历日数。
    """
    rows = []
    for chk in CHECKS if checks is None else checks:
        last = latest(root / chk["path"], chk, today)
        if last is None:
            rows.append(("MISSING", chk["path"], None, chk["note"], chk["budget"]))
            continue
        base = (et_today or today) if chk["kind"] == "ahead" else today
        if chk.get("calendar"):
            age = _trading_days(last, base, str(chk["calendar"]))
        else:
            age = (base - last).days
        budget = chk["budget"]
        ok = age <= -budget if chk["kind"] == "ahead" else age <= budget
        status = "ok" if ok else "STALE"
        rows.append((status, chk["path"], age, chk["note"], budget))
    return rows


def over_budget(
    root: Path | None = None,
    now_utc: datetime | None = None,
    et_today: date | None = None,
) -> dict[str, dict]:
    """超出预算的数据集 → {路径: {age, budget, note}}（页头时效标红用）。

    只收「状态非 ok **且**落后天数已知」的行：占位行 / 名册 / OI 待回补这几条值维
    断言没有落后天数，页面无从显示「超预算 N 天」，它们仍只走 main() 的失败列表。
    同一路径在 CHECKS 里可以出现两次（options_structure 的快照与 raw 链预算不同），
    取超出更多的那条 —— 页面只需要「这个数据集落后了」这一个事实。
    """
    now = now_utc or datetime.now(timezone.utc)
    rows = audit(
        root or Path(ROOT),
        now.date(),
        et_today=et_today or now.astimezone(ET).date(),
    )
    out: dict[str, dict] = {}
    worst: dict[str, int] = {}
    for status, path, age, note, budget in rows:
        if status == "ok" or age is None:
            continue
        if path in worst and worst[path] >= age - budget:
            continue
        worst[path] = age - budget
        out[path] = {"age": age, "budget": budget, "note": note}
    return out


# ── 占位行检测（值维断言）──────────────────────────────────────────────
# 2026-10-13 事故：asset_prices 是全站唯一「拉取日为 key」的快照，盘前班次把
# 前日收盘写进当日行；收盘后 Yahoo 指数日线迟迟不更新，「同值 → 无 diff → 不
# commit」让占位值固化，日期新鲜骗过了上方的日期预算断言。其余数据集走
# upsert（观测日 key，同日覆盖可自愈）或 {date}.json 快照，无此固化路径。
US_SNAPSHOT_COLS = ("SPX", "NDX", "RUT", "DJI")
CROSS_ETFS = ("SPY", "QQQ", "IWM", "DIA")  # 同源 ETF 与指数同动，互为证人


def _confirm_from_utc(now: datetime) -> time:
    """收盘确认窗起点 = ET 16:15（收盘 16:00 后留 15 分钟结算），按日期算 DST。"""
    et = now.astimezone(ET)
    start = et.replace(hour=16, minute=15, second=0, microsecond=0)
    return start.astimezone(timezone.utc).timetz()


def _cross_etfs_moved(now: datetime) -> bool | None:
    """交叉 ETF 当日是否有交易且变动；取不到（网络/限流）→ None，宁漏报不误报。

    证人语义 = **当日** bar 存在且收盘 != 前 bar：假日（无当日 bar）或全平
    （相等）都不作证。只比「末两根不等」会在假日把周四周五当「今日变动」
    误作证，故显式过滤当日。
    """
    try:
        from .fetchers.yfinance_fetcher import fetch_hist

        today = now.date()
        for tkr in CROSS_ETFS:
            hist = fetch_hist(tkr)
            if hist is None or "Close" not in hist or hist.empty:
                continue
            closes = hist["Close"].dropna()
            if len(closes) < 2 or closes.index[-1].date() != today:
                continue  # 无当日 bar（假日/未发布）→ 此标的不作证
            if closes.iloc[-1] != closes.iloc[-2]:
                return True
        return False
    except Exception:
        return None


def roster_year_msg(root: Path, today: date) -> str | None:
    """FOMC 票委名册缺失/跨年未更新检测。

    roster.csv 只有 year 列没有观测日，日期预算套不上，所以它**不进 CHECKS**
    （进了会让 _last_csv_date 把 year 当日期解成 2026-01-01，永远落后 0 天、
    反而把问题掩盖掉）。这里一并承担 MISSING 的判定：文件缺失/空/缺 year 列
    都报错 —— 名册是页面核心内容，静默消失比跨年不换更难发现。
    票委名册每年 1 月第一个例行会议换人（官网 fomc.htm 同步改），跨年不换意味着
    fetch_roster 停了或解析退化 —— 名册会静默沿用去年的人，页面把已离任的人
    当现任票委展示。容忍到 1 月底：换人发生在 1 月首次会议（通常下旬），月初报红是误报。
    """
    path = root / "data/fed/roster.csv"
    if not path.exists():
        return "票委名册文件缺失 —— fetch_roster 未运行或写盘失败，页面无名册表"
    try:
        df = pd.read_csv(path)
    except Exception:
        return "票委名册 CSV 无法解析 —— 文件损坏，需重跑 fetch_roster"
    if df.empty or "year" not in df.columns:
        return "票委名册为空或缺 year 列 —— fetch_roster 写入异常"
    year = int(df["year"].iloc[0])
    # 1 月整月豁免：换人后 fetch 还没跑 / 官网尚未改版都属正常
    if year >= today.year or (today.month == 1 and year == today.year - 1):
        return None
    return (
        f"票委名册停在 {year} 年（今年 {today.year}）——"
        "fetch_roster 可能失败或 fomc.htm 结构变了，页面仍在展示去年的人"
    )


def us_indices_placeholder_msg(root: Path, now_utc: datetime) -> str | None:
    """美股指数占位行检测；返回失败文案，窗口外/数据不可判 → None 放行。

    判定（工作日收盘确认窗，ET 16:15 起）：今日快照行的美股指数列与前两行
    之一完全相同（复制自昨日或更早），而交叉 ETF 当日有变动 → 市场明明动了、
    指数值是旧的。标红后由 intraday 15 分钟一班自然重试；假日交叉 ETF 无当日
    bar 不作证，不误报。
    """
    if now_utc.weekday() >= 5 or now_utc.timetz() < _confirm_from_utc(now_utc):
        return None
    path = root / "data/yfinance/asset_prices.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, low_memory=False)
    if len(df) < 3 or str(df["date"].iloc[-1])[:10] != now_utc.date().isoformat():
        return None
    last = df.iloc[-1]
    prior = df.iloc[-3:-1]  # 前两行（复制自昨日或更早都算占位）
    unchanged = [
        c
        for c in US_SNAPSHOT_COLS
        if c in df.columns and (last[c] == prior.iloc[0][c] or last[c] == prior.iloc[1][c])
    ]
    if not unchanged:
        return None
    moved = _cross_etfs_moved(now_utc)
    if not moved:  # False=休市/全平；None=交叉源取不到 → 均不标红
        return None
    return (
        f"占位行固化：{','.join(unchanged)} 今日快照与近两行之一完全相同，"
        "而交叉 ETF 当日有变动（收盘确认窗内指数值未更新）"
    )


def options_oi_pending_msg(root: Path, now_utc: datetime) -> str | None:
    """工作日 OI 发布窗后，上一收盘快照仍未回补则报警。"""
    if now_utc.weekday() >= 5 or now_utc.time() < time(14, 52):
        return None
    from .options_structure import _is_session

    if not _is_session(now_utc.astimezone(ET).date()):
        return None
    pending = []
    for path in sorted((root / "data/options_structure").glob("20*.json")):
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        snapshot_date = snapshot.get("snapshot_date")
        if not snapshot_date:
            continue
        day = datetime.strptime(snapshot_date, "%Y-%m-%d").date()
        if day < now_utc.astimezone(ET).date() and snapshot.get("oi_final") is False:
            pending.append(snapshot_date)
    if pending:
        return f"{', '.join(pending)} 收盘快照尚未完成次日 OI 回补"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="数据时效断言")
    ap.add_argument(
        "--scope",
        choices=("all", "china"),
        default="all",
        help="all=全站检查；china=仅检查中国侧数据集（asia-close 班次用）",
    )
    args = ap.parse_args(argv)
    now_utc = datetime.now(timezone.utc)
    et_today = now_utc.astimezone(ET).date()
    china_prefixes = ("data/china/", "data/fred/rates/cgb.csv", "data/consensus/history_cn.csv")
    selected = (
        [c for c in CHECKS if c["path"].startswith(china_prefixes)]
        if args.scope == "china"
        else CHECKS
    )
    rows = audit(Path(ROOT), now_utc.date(), checks=selected, et_today=et_today)
    if args.scope == "all":
        msg = us_indices_placeholder_msg(Path(ROOT), now_utc)
        if msg:  # 值维断言：日期新鲜但值是复制（占位行固化）
            rows.append(("STALE", "data/yfinance/asset_prices.csv", None, msg, 0))
        rmsg = roster_year_msg(Path(ROOT), now_utc.date())
        if rmsg:  # 值维断言：roster 只有 year 列，日期预算套不上
            rows.append(("STALE", "data/fed/roster.csv", None, rmsg, 0))
        oi_msg = options_oi_pending_msg(Path(ROOT), now_utc)
        if oi_msg:
            rows.append(("STALE", "data/options_structure", None, oi_msg, 0))
    bad = [r for r in rows if r[0] != "ok"]
    print(f"数据时效（UTC {now_utc.date()} · 美东 {et_today}，{len(rows)} 项）")
    for status, path, age, note, budget in rows:
        a = "  n/a" if age is None else f"{age:>5}"
        print(f"  {status:8} {path:48} 落后{a} 天 / 预算{budget:>4} 天  {note}")
    if not bad:
        print("\n全部在预算内。")
        return 0
    print(f"\n{len(bad)} 项超出预算：")
    for status, path, age, note, budget in bad:
        print(f"  {status} {path}（落后 {age} 天 > {budget}）：{note}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:  # Actions：失败清单写进 job summary，不用翻日志
        lines = [
            "## 数据时效断言失败",
            "",
            "| 状态 | 数据集 | 落后(天) | 预算 | 说明 |",
        ]
        lines += ["|---|---|---|---|---|"]
        lines += [f"| {s} | `{p}` | {a} | {b} | {n} |" for s, p, a, n, b in bad]
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
