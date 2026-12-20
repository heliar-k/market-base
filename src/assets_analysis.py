"""
大类资产专题分析引擎（对齐 timsun.net/assets：主页面 + 各子页数据）。

规则引擎生成（透明可复盘、LLM 预留——_llm_generate() 接 LLM 后返回同构 dict，
未接入时回落规则引擎，参考 liquidity_analysis._llm_generate_dashboard 模式）：
  - 主页面：6 大类价格表 + 相关性热力数据 + 4 段交叉分析叙事
  - equities：广度判读（SPX/RUT 差距 + ABV 占比）+ 动能集中度
  - fx：美元广度评分（2/15 对）+ 各分组 20D USD 压力
  - commodities / bonds：20 日收盘表 + 走势归一化（crypto 已去走势图，只留价比面板）
  - agriculture：软商品/谷物 + 农业 ETF + 走势 + ENSO 气候专题（叙事段，LLM 预留）
  - positioning：CFTC 投机仓位拥挤度 + 分组合约（2 年百分位规则）
  - etfs：精选池温度筛选（1w/1m/3m 动量、20d 波动、3m 回撤、趋势判读）
  - crypto_derivatives：BTC 前瞻雷达（7 信号加权 + 触发/反证条件）

LLM 钩子只装在叙事段（cross_analysis / equity_analysis / crypto_radar）——
纯数据表页（bonds/commodities/etfs/fx/positioning）无叙事，不设 _llm_generate
（agriculture 的叙事在 enso_block 内部，共用同一个 enso 钩子）。

数据层只读现有 CSV/JSON：
  data/yfinance/asset_prices.csv       资产价格宽表（日频快照）
  data/cross_asset/correlation.csv     30 日相关性矩阵 + alerts.csv
  data/fx/fx_pairs.csv                 外汇对（独立管线）
  data/etf/…                           全量清单 + 精选池日线
  data/breadth/abv.csv                 标普成分股均线上方占比
  data/cot/cot.csv                     CFTC COT（周频）
  data/analyst/ndx_targets.csv         Nasdaq 100 分析师目标价
  data/options_structure/*.json        期权结构快照（src/options_structure.py）
  data/crypto_derivatives/*.json       加密衍生品快照
  data/polymarket/*.json               Polymarket 预测市场快照（衍日页价位市场卡）
  data/fred/liquidity/liquidity.csv    净流动性（crypto 页溢出分析）
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from src.config import ETF_POOL, FX_PAIRS
from src.llm import rewrite_sections
from src.wheel_scanner import WHEEL_POOL, normalize_directional_walls

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent


# LLM 预留：_llm_generate() 接好 LLM 后返回同构 dict，未接入时返回 None
# → 调用方回落规则引擎（_generate_* 统一入口，参考 liquidity_analysis 模式）
_ASSETS_OVERVIEW_PROMPT_HINT = """\
这是美股宏观研究站「观澜台」的大类资产总览 4 段交叉研判：
跨资产相关性 / 美元与商品 / 展望 / 风险偏好。
要求：
1. 每段保持两行或紧凑段落结构（结论在前、核心读数依据在后），
   串联股债相关性、美元与商品、净流动性与风险偏好的共振或背离；
2. 保留输入关键数字与方向判断，严禁编造输入事实之外的任何数字，不给出具体买卖建议。"""

_ASSETS_EQUITIES_PROMPT_HINT = """\
这是美股宏观研究站「观澜台」的美股广度与结构 3 段研判（动能集中度 / 内部健康度 / 展望）。
要求：
1. 紧扣大小盘分化（SPX/RUT 20 日差）与 ABV50/ABV200 市场广度，
   给出凝练的结构健康度判断与后续观察锚点；
2. 保留输入关键数字与方向判断，严禁编造输入事实之外的任何数字，不给出具体买卖建议。"""


def _rewrite_named_analysis(
    module: str,
    rule_map: dict,
    prompt_hint: str,
) -> tuple[dict, str]:
    """将 {key: {title, text}} 形式的板块分析交给 LLM 改写，失败回落规则底稿。"""
    keys = [
        k for k, v in rule_map.items() if isinstance(v, dict) and v.get("title") and v.get("text")
    ]
    if not keys:
        return rule_map, "rules"
    secs = [{"title": rule_map[k]["title"], "body": rule_map[k]["text"]} for k in keys]
    rew, gen = rewrite_sections(module, secs, prompt_hint)
    merged = {**rule_map}
    for k, item in zip(keys, rew):
        merged[k] = {**rule_map[k], "text": item["body"]}
    return merged, gen


def _llm_generate(section: str) -> dict | None:
    """LLM 生成接人点。section ∈ {cross_analysis, equity_analysis, radar, enso}。

    TODO: 实现后返回 {generator: 'llm', ...}；返回 None 则回落规则引擎。
    """
    return None


# ── 主页面资产分组（timsun 面板同款：代码 → 名称） ──────────────────────────
EQUITY_ROWS = [
    ("SPX", "标普500"),
    ("NDX", "纳斯达克100"),
    ("DJI", "道琼斯"),
    ("RUT", "罗素2000"),
    ("SOX", "费城半导体"),
]
# 名称只给中文短名（不重复代码、不坠 ETF 后缀，对齐 cross_asset 的 label 口径）——
# 代码列已展示 ticker，价格总览 6 张同构表固定列宽下长名会折行
BOND_ROWS = [
    ("TLT", "20年+国债"),
    ("IEF", "7-10年国债"),
    ("LQD", "投资级债"),
    ("HYG", "高收益债"),
]
COMMODITY_ROWS = [
    ("Gold", "黄金"),
    ("Silver", "白银"),
    ("WTI", "原油"),
    ("NG", "天然气"),
    ("Copper", "铜"),
]
# 软商品与谷物（气候敏感型，归 /assets/agriculture 子页；商品页只出全景卡/走势，
# 主页概览仍用 COMMODITY_ROWS）
AGRI_ROWS = [
    ("Sugar", "11号原糖"),
    ("Coffee", "咖啡"),
    ("Cocoa", "可可"),
    ("Soybean", "大豆"),
    ("Corn", "玉米"),
    ("Wheat", "小麦"),
]
# 农牧与农产品 ETF（农产品和气候页价格上下文补充源，取自 ETF 精选池日线）
AGRI_ETF_ROWS = [
    ("DBA", "农业一篮子 ETF"),
    ("MOO", "全球农业股 ETF"),
    ("WEAT", "小麦 ETF"),
    ("CORN", "玉米 ETF"),
    ("SOYB", "大豆 ETF"),
]
# 贵金属页价格卡（期货主力连续，与商品页同一数据源；产品视角归 /assets/metals）
METALS_FUTURES_ROWS = [
    ("Gold", "COMEX 黄金"),
    ("Silver", "COMEX 白银"),
]
# 贵金属页价格上下文补充源（ETF 行情对象，取自 ETF 精选池日线；
# 与持仓段的 GLD/SLV 同一标的）
PRECIOUS_ETF_ROWS = [
    ("GLD", "黄金 ETF"),
    ("SLV", "白银 ETF"),
]
ETF_ROWS = [
    ("SPY", "标普500"),
    ("QQQ", "纳指100"),
    ("IWM", "小盘股"),
    ("SMH", "半导体"),
    ("SOXX", "费半ETF"),
]
# GICS 11 大类行业 SPDR（价格总览单独一张「行业 ETF」卡，与 cross_asset 分组无关）。
# 从 config.ETF_POOL 派生（sector 分类），不另维护一份同义名单——代码审查发现的
# 双源逐字重复，改 config 时这里自动跟上（ETF_ROWS 的显示名与池名有意不同，不派生）
SECTOR_ROWS = [(k, v[0]) for k, v in ETF_POOL.items() if v[1] == "sector"]
FX_ROWS = [
    ("DXY", "美元指数"),
    ("EURUSD", "欧元/美元"),
    ("GBPUSD", "英镑/美元"),
    ("USDJPY", "美元/日元"),
    ("USDCNH", "美元/离岸人民币"),
    ("USDKRW", "美元/韩元"),
]
CRYPTO_ROWS = [("BTC", "比特币"), ("ETH", "以太坊")]

# 7 天全天候交易：周末行是真实行情，不做周末占位剥离
SEVEN_DAY = frozenset({"BTC", "ETH"})


# ── 读数据 ───────────────────────────────────────────────────────────────────


def _read(path: str, **kw) -> pd.DataFrame:
    f = ROOT / "data" / path
    if not f.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(f, **kw)
    except Exception as e:
        logger.warning("读取 %s 失败: %s", path, e)
        return pd.DataFrame()


def _csv(path: str) -> pd.DataFrame:
    return _read(path, index_col="date", parse_dates=True)


def asset_prices() -> pd.DataFrame:
    df = _csv("yfinance/asset_prices.csv")
    if df.empty:
        return df
    return df[[c for c in df.columns if not c.endswith("_volume")]]


def _corr_matrix() -> pd.DataFrame | None:
    """相关性矩阵（首行 index='date' 跳过）。"""
    df = _read("cross_asset/correlation.csv")
    if df.empty:
        return None
    d = df[df["asset"] != "date"]
    return d.set_index("asset")


def _price_rows(df: pd.DataFrame, rows: list[tuple[str, str]]) -> list[dict]:
    """取一组标的的最新价 + 日涨跌（最新 vs 上一有效日）。"""
    out = []
    for key, name in rows:
        if key not in df.columns:
            continue
        s = df[key].dropna()
        if s.empty:
            continue
        # 快照管线每日运行：周末把最新已知价续写占位（有时带收盘修订噪声）。
        # 非 7×24 标的：用周末行最新值修订最后一个交易日（盘中价被收盘价
        # 修订的情形），再剥掉周末行；否则相邻相减会得到假 0 涨跌、日期
        # 标成非交易日。ponytail: 节假日（周中停市）占位不处理，周末覆盖
        # 常见情形；周一节假日若出现会在次日自愈
        if key not in SEVEN_DAY and s.index[-1].weekday() >= 5 and (s.index.weekday < 5).any():
            wknd = s.index.weekday >= 5
            last_wd = s.index[~wknd][-1]
            s.loc[last_wd] = s[s.index > last_wd].iloc[-1]
            s = s[~wknd]
        # 剥离精确重复的尾部行（同值续写；7×24 标的唯一可能出现的占位）
        while len(s) >= 2 and s.iloc[-1] == s.iloc[-2]:
            s = s.iloc[:-1]
        chg = None
        if len(s) >= 2:
            chg = (s.iloc[-1] / s.iloc[-2] - 1) * 100
        out.append(
            {
                "symbol": key,
                "name": name,
                "last": float(s.iloc[-1]),
                "chg_pct": round(chg, 2) if chg is not None else None,
                "date": str(s.index[-1].date()),
            }
        )
    return out


def _recent_prices(df: pd.DataFrame, cols: list[str], n: int = 20) -> list[dict]:
    """近 n 日收盘表（行=日期，列=标的；timsun 同款：最新在前倒序）。"""
    sub = df[[c for c in cols if c in df.columns]].dropna(how="all")
    sub = sub.tail(n).iloc[::-1]
    dates = [str(d.date()) for d in sub.index]
    series = {}
    for c in cols:
        series[c] = [None if pd.isna(v) else float(v) for v in sub[c]] if c in sub.columns else []
    return {"dates": dates, "series": series}


def _chg(s: pd.Series, days: int) -> float | None:
    """最新 vs 约 days 天前的百分比变化。"""
    v = s.dropna()
    if len(v) < 2:
        return None
    cutoff = v.index[-1] - pd.Timedelta(days=days)
    past = v.loc[:cutoff]
    if past.empty or not past.iloc[-1]:
        return None
    return (float(v.iloc[-1]) / float(past.iloc[-1]) - 1) * 100


# ── 主页面 ───────────────────────────────────────────────────────────────────


def overview() -> dict:
    p = asset_prices()
    out: dict = {
        "as_of": "",
        "tables": {},
        "corr": None,
        "alerts": None,
        "analysis": {},
    }
    if p.empty:
        return out
    groups = {
        "equities": EQUITY_ROWS,
        "bonds": BOND_ROWS,
        "commodities": COMMODITY_ROWS,
        "etfs": ETF_ROWS,
        "sectors": SECTOR_ROWS,
        "crypto": CRYPTO_ROWS,
    }
    # ETF 表在精选池数据里更全（asset_prices 无 SPY/XL* 列）
    etf_pool = _csv("etf/pool_prices.csv")
    pool_groups = {"etfs", "sectors"}
    for g, rows in groups.items():
        tables = _price_rows(p, rows)
        if g in pool_groups:
            pool_tables = _price_rows(etf_pool, rows)
            tables = pool_tables or tables
        out["tables"][g] = tables
        if not out["as_of"] and tables:
            out["as_of"] = tables[0]["date"]
    # FX 表走独立管线（asset_prices 缺 CNH/CHF 等）
    fx = _csv("fx/fx_pairs.csv")
    out["tables"]["fx"] = _price_rows(fx, FX_ROWS)

    # 相关性热力
    out["corr"] = _corr_series()
    out["alerts"] = corr_alerts()
    analysis, gen = _rewrite_named_analysis(
        "assets_overview",
        cross_analysis(),
        _ASSETS_OVERVIEW_PROMPT_HINT,
    )
    out["analysis"] = analysis
    out["generator"] = gen
    return out


def _corr_series() -> dict | None:
    m = _corr_matrix()
    if m is None or m.empty:
        return None
    assets = [c for c in m.columns if c in m.index]
    return {
        "assets": assets,
        "matrix": [
            [round(float(m.loc[a][b]), 3) if pd.notna(m.loc[a][b]) else None for b in assets]
            for a in assets
        ],
    }


def corr_alerts() -> list[dict]:
    """跨资产结构报警（迟滞判定，动机同 consensus._band）。

    topics = 该报警涉及的首页专题键（home-lines 的 key，如 assets/rates/credit/vol）：
    「今日一句话」靠它给对应行标主次，前端不自己扫文案关键词。

    迟滞：30 日相关系数在阈值附近天然抖动（实测 SPX_TLT 近 60 日穿越 0.3 达 4 次，
    最贴的一天 0.2999），头条报警闪灭会连带「今日一句话」冷热分层一起变。
    规则：|相关系数| ≥ TRIGGER 触发；已触发时降到 ≥ RELEASE 才解除 —— 中间带
    维持前一日状态（前一日无记录按未触发算，宁漏报不误报）。
    """
    a = _read("cross_asset/alerts.csv")
    if a.empty:
        return []
    row = a.iloc[-1]
    prev = a.iloc[-2] if len(a) >= 2 else None
    out = []

    def _hysteresis(col: str, *, trigger: float = 0.30, release: float = 0.26) -> bool:
        """迟滞开关：中间带（release ≤ |v| < trigger）维持前一日状态。"""
        v = row.get(col)
        if pd.isna(v):
            return False
        v = abs(float(v))
        if v >= trigger:
            return True
        if v >= release:
            was = prev.get(col) if prev is not None else None
            return bool(not pd.isna(was) and abs(float(was)) >= trigger)
        return False

    if _hysteresis("SPX_TLT_30d"):
        pos = float(row["SPX_TLT_30d"]) > 0
        out.append(
            {
                "title": "股债正相关 — 60/40 组合失效警告" if pos else "股债负相关 — 对冲属性回归",
                "text": f"SPX 与长债 30 日相关性 = {float(row['SPX_TLT_30d']):+.2f}。"
                + ("对冲属性消失。" if pos else "组合分散化有效。"),
                # 负相关是常态对冲结构，不把专题卡标为警告
                "topics": ["assets", "rates"] if pos else [],
            }
        )
    if _hysteresis("WTI_SPX_30d") and float(row["WTI_SPX_30d"]) <= 0:
        out.append(
            {
                "title": "原油-美股强负相关 — 市场交易滞胀",
                "text": (
                    f"原油与 SPX 30 日相关性 = {float(row['WTI_SPX_30d']):.2f}，能源涨即股票跌。"
                ),
                "topics": ["assets", "inflation"],
            }
        )
    if _hysteresis("DXY_HYG_30d") and float(row["DXY_HYG_30d"]) <= 0:
        out.append(
            {
                "title": "美元-信用负相关 — 金融条件同步收紧",
                "text": (
                    f"DXY 与 HYG 30 日相关性 = {float(row['DXY_HYG_30d']):.2f}，"
                    "美元走强伴随高收益债承压。"
                ),
                "topics": ["credit", "assets"],
            }
        )
    if _hysteresis("MOVE_SPX_30d"):
        mv = float(row["MOVE_SPX_30d"])
        out.append(
            {
                "title": "债波压制股市 — 利率波动向权益传染"
                if mv < 0
                else "债波与股市同向 — 久期对冲失效",
                "text": f"MOVE 与 SPX 30 日相关性 = {mv:+.2f}，"
                + ("债市波动抬升压制权益估值。" if mv < 0 else "股债波动共振。"),
                "topics": ["vol", "rates"],
            }
        )
    if _hysteresis("CGB10Y_USDCNH_30d"):
        cv = float(row["CGB10Y_USDCNH_30d"])
        out.append(
            {
                "title": "中债-汇率强负相关 — 利差约束强化"
                if cv < 0
                else "中债-汇率正相关 — 政策宽松预期共振",
                "text": f"中债 10Y 与 USDCNH 30 日相关性 = {cv:+.2f}，"
                + (
                    "在岸长端收益率下行伴随人民币承压。"
                    if cv < 0
                    else "在岸收益率与离岸汇率同向波动。"
                ),
                "topics": ["cn-rates", "assets"] if cv < 0 else [],
            }
        )
    if _hysteresis("HSTECH_NDX_30d"):
        hv = float(row["HSTECH_NDX_30d"])
        out.append(
            {
                "title": "中美科技高相关 — 全球科技风险偏好共振"
                if hv > 0
                else "中美科技负相关 — 离岸与美股科技分化",
                "text": f"恒生科技与纳指 100 30 日相关性 = {hv:+.2f}，"
                + (
                    "中美科技资产受全球风险偏好同步驱动。"
                    if hv > 0
                    else "离岸中国科技与美股科技走势显著脱钩。"
                ),
                "topics": ["cn-equities", "assets"],
            }
        )
    return out


def cross_analysis() -> dict:
    """4 段交叉分析叙事（规则引擎；LLM 预留——_llm_generate 返回 dict 则直接使用）。"""
    llm = _llm_generate("cross_analysis")
    if llm:
        return llm
    p = asset_prices()
    rates = _csv("fred/rates/rates.csv")
    liq = _csv("fred/liquidity/liquidity.csv")
    corr = _corr_matrix()

    out = {}

    # 1. 跨资产相关性（用矩阵 + 10Y 盈亏平衡通胀 + 2s10s）
    def _corr(a: str, b: str) -> float | None:
        if corr is None or a not in corr.index or b not in corr.columns:
            return None
        v = pd.to_numeric(corr.loc[a][b], errors="coerce")
        return float(v) if pd.notna(v) else None

    spx_tlt = _corr("SPX", "TLT")
    wti_spx = _corr("WTI", "SPX")
    dei = None
    if "T10YIE" in rates.columns:
        dei = float(rates["T10YIE"].dropna().iloc[-1])
    curve = None
    if {"DGS10", "DGS2"}.issubset(rates.columns):
        r10, r2 = rates["DGS10"].dropna(), rates["DGS2"].dropna()
        if len(r10) and len(r2):
            curve = round(float(r10.iloc[-1] - r2.iloc[-1]), 2)
    parts = []
    if spx_tlt is not None:
        parts.append(
            f"SPX 与 TLT 30 日相关性为 {spx_tlt:+.2f}，"
            + ("股债同向波动，60/40 对冲属性弱化" if spx_tlt > 0.2 else "股债呈传统对冲格局")
        )
    if wti_spx is not None:
        parts.append(
            f"WTI 与 SPX 相关性 {wti_spx:+.2f}，"
            + ("能源上涨对应股票承压，滞胀交易特征" if wti_spx < -0.3 else "能源与股票关联偏弱")
        )
    if dei is not None:
        tag = "通胀预期抬升" if dei > 2.2 else ("通胀预期中性" if dei > 1.8 else "通胀预期偏弱")
        parts.append(f"10Y 盈亏平衡通胀率 {dei:.2f}%，{tag}")
    if curve is not None:
        parts.append(f"10Y-2Y 利差 {curve:+.2f}（曲线{'走陡' if curve > 0.3 else '平坦'}）")
    out["cross_asset"] = {
        "title": "跨资产相关性",
        "text": "；".join(parts) + "。" if parts else "数据不足。",
    }

    # 2. 美元与商品
    fx_df = fx_series()
    dxy_chg = _chg(fx_df["DXY"], 5) if "DXY" in fx_df.columns else None
    gold_chg = _chg(p["Gold"], 5) if "Gold" in p.columns else None
    wti_chg = _chg(p["WTI"], 5) if "WTI" in p.columns else None
    parts = []
    if dxy_chg is not None:
        parts.append(f"DXY 近 5 日 {dxy_chg:+.2f}%")
    if gold_chg is not None:
        parts.append(f"黄金 {gold_chg:+.2f}%")
    if wti_chg is not None:
        parts.append(f"WTI {wti_chg:+.2f}%")
    if dxy_chg is not None and dxy_chg < -0.5 and gold_chg is not None and gold_chg > 1:
        verdict = "美元走弱对商品构成计价支撑。"
    else:
        verdict = ""
    out["dollar_commodities"] = {
        "title": "美元与商品",
        "text": (verdict + "\n" if verdict else "")
        + (" · ".join(parts) + "。" if parts else "数据不足。"),
    }

    # 3. 展望（流动性分层 → TGA/RRP 主收紧点）
    parts = []
    if {"WALCL", "RRPONTSYD", "WTREGEN"}.issubset(liq.columns):
        last = liq[["WALCL", "RRPONTSYD", "WTREGEN"]].dropna().iloc[-1]
        # 单位：WALCL/WTREGEN 百万美元，RRPONTSYD 十亿美元（macro.py 权威口径）
        walcl_m = float(last["WALCL"])
        tga_m = float(last["WTREGEN"])
        rrp_b = float(last["RRPONTSYD"])
        net_t = (walcl_m - rrp_b * 1000 - tga_m) / 1e6
        tga_t = tga_m / 1e6
        parts.append(
            f"净流动性 {net_t:,.2f}万亿（WALCL {walcl_m / 1e6:,.2f}万亿 − "
            f"TGA {tga_t:,.2f}万亿 − RRP {rrp_b * 10:,.0f}亿）"
        )
        if tga_t > 0.7:
            parts.append(f"TGA 达 {tga_t:.2f}万亿，是主要收紧点")
        if rrp_b < 100:
            parts.append(f"RRP 仅 {rrp_b * 10:,.0f}亿，缓冲耗尽")
    outlook_verdict = (
        "股债相关性为正，若 10Y 快速上行警惕股债双杀。"
        if spx_tlt is not None and spx_tlt > 0.3
        else ""
    )
    out["outlook"] = {
        "title": "展望",
        "text": (outlook_verdict + "\n" if outlook_verdict else "")
        + (" · ".join(parts) + "。" if parts else "数据不足。"),
    }

    # 4. 风险偏好（SPX/黄金 + VIX + 信用利差 + BTC）
    spx_gold = None
    if {"SPX", "Gold"}.issubset(p.columns):
        s = p["SPX"].dropna()
        gold = p["Gold"].dropna()
        if len(s) and len(gold):
            spx_gold = float(s.iloc[-1]) / float(gold.iloc[-1])
    parts = []
    if spx_gold is not None:
        parts.append(f"SPX/黄金 {spx_gold:.2f}")
    vix = _csv("cboe/volatility.csv")
    vix_l = float(vix["VIX"].dropna().iloc[-1]) if "VIX" in vix.columns and not vix.empty else None
    if vix_l is not None:
        parts.append(f"VIX {vix_l:.1f}" + ("（低位）" if vix_l < 17 else ""))
    hy = (
        _csv("fred/volatility/volatility.csv")
        if (ROOT / "data/fred/volatility/volatility.csv").exists()
        else pd.DataFrame()
    )
    if "HY_OAS" in hy.columns and not hy.empty:
        hy_oas = float(hy["HY_OAS"].dropna().iloc[-1])
        parts.append(f"HY OAS {hy_oas * 100:.0f}bp")
    btc_chg = _chg(p["BTC"], 7) if "BTC" in p.columns else None
    if btc_chg is not None:
        parts.append(f"BTC 近 7 日 {btc_chg:+.2f}%")
    risk_verdict = (
        "SPX/黄金低比值，资金偏向实物对冲。" if spx_gold is not None and spx_gold < 2 else ""
    )
    out["risk_appetite"] = {
        "title": "风险偏好",
        "text": (risk_verdict + "\n" if risk_verdict else "")
        + (" · ".join(parts) + "。" if parts else "数据不足。"),
    }
    return out


def fx_series() -> pd.DataFrame:
    return _csv("fx/fx_pairs.csv")


# ── equities 子页 ────────────────────────────────────────────────────────────


def equities() -> dict:
    from src.ai_cycle_analysis import ndx_drawdown, ndx_prices

    p = asset_prices()
    out: dict = {
        "indices": {},
        "breadth": {},
        "analysis": {},
        "chart": {},
        "analyst": {},
        "radar": {},
        "ndx_drawdown": {},
    }
    if p.empty:
        return out
    out["indices"] = _price_rows(p, EQUITY_ROWS)
    out["ndx_drawdown"] = ndx_drawdown(ndx_prices())

    # 指数归一化走势（近 1 年，窗口首日为 0%）——timsun 同款
    out["chart"] = _index_normalized(p, EQUITY_ROWS)

    # 广度：SPX/RUT 20D + ABV 占比
    spx20 = _chg(p["SPX"], 20) if "SPX" in p.columns else None
    rut20 = _chg(p["RUT"], 20) if "RUT" in p.columns else None
    gap = None
    if spx20 is not None and rut20 is not None:
        gap = round(spx20 - rut20, 2)
        out["breadth"]["verdict"] = (
            f"SPX 与 RUT 同步（差距 {gap:+.2f} 个百分点），市场广度均衡"
            if abs(gap) < 1.0
            else (
                f"大盘领涨（差距 {gap:+.2f} pp），广度集中于权重股"
                if gap > 0
                else f"小盘领涨（差距 {gap:+.2f} pp），风格轮动"
            )
        )
    out["breadth"]["spx_20d"] = spx20
    out["breadth"]["rut_20d"] = rut20
    out["breadth"]["gap"] = gap

    abv = _csv("breadth/abv.csv")
    if not abv.empty:

        def _col(name: str) -> pd.Series:
            if name in abv.columns:
                return abv[name].dropna()
            return pd.Series(dtype=float)

        a50 = _col("ABV50")
        a200 = _col("ABV200")
        out["breadth"]["abv200"] = round(float(a200.iloc[-1]), 1) if not a200.empty else None
        out["breadth"]["abv50"] = round(float(a50.iloc[-1]), 1) if not a50.empty else None
        out["breadth"]["abv_date"] = str(a50.index[-1].date()) if not a50.empty else None
        # 昨日变化（timsun 同款：卡片副文本 ▲+0.0 / ▼-0.0 日期）
        for key, s in (("abv50", a50), ("abv200", a200)):
            if len(s) >= 2:
                out["breadth"][f"{key}_chg"] = round(float(s.iloc[-1] - s.iloc[-2]), 1)
        out["breadth"]["abv_dates"] = [str(d.date()) for d in abv.index]
        out["breadth"]["abv50_series"] = (
            [None if pd.isna(v) else round(float(v), 1) for v in abv["ABV50"]]
            if "ABV50" in abv.columns
            else []
        )
        out["breadth"]["abv200_series"] = (
            [None if pd.isna(v) else round(float(v), 1) for v in abv["ABV200"]]
            if "ABV200" in abv.columns
            else []
        )

    analysis, gen = _rewrite_named_analysis(
        "assets_equities",
        equity_analysis(out["breadth"]),
        _ASSETS_EQUITIES_PROMPT_HINT,
    )
    out["analysis"] = analysis
    out["generator"] = gen
    out["analyst"] = analyst_board()
    out["radar"] = ndx_radar()
    return out


def _index_normalized(p: pd.DataFrame, rows: list[tuple[str, str]]) -> dict:
    """近 1 年归一化 %：窗口首日 = 0，输出 dates + 每标的 series。

    基准取每列自身首个有效值（列起点不一致时后启标的仍能正常归一化，
    如 ETH 历史短于 BTC 的情况）。
    """
    df = p[[k for k, _ in rows if k in p.columns]].dropna(how="all")
    if df.empty:
        return {"dates": [], "series": {}}
    df = df.dropna(how="all").tail(252)
    out = {"dates": [str(d.date()) for d in df.index]}
    out["series"] = {}
    for k, _ in rows:
        if k not in df.columns:
            continue
        base = df[k].dropna()
        base0 = float(base.iloc[0]) if not base.empty else None
        out["series"][k] = [
            round((float(v) / base0 - 1) * 100, 2) if pd.notna(v) and base0 else None for v in df[k]
        ]
    return out


def _latest_targets() -> pd.DataFrame:
    """最新交易日全部成分目标价（长表，一票一行）。"""
    df = _csv("analyst/ndx_targets.csv")
    if df.empty:
        return df
    latest = df.index.max()
    return df[df.index == latest]


def _industry_totals(comp: pd.DataFrame) -> dict[str, int]:
    """行业内成分总数（timsun 覆盖 X/Y 的分母）。"""
    c = comp.rename(columns={"category": "industry"})
    return c.groupby("industry")["ticker"].nunique().to_dict()


def analyst_board() -> dict:
    """Nasdaq 100 分析师目标价（timsun /assets/equities 面板）。

    指标：覆盖率 / 等权平均空间 / 去极值典型 / 高于现价占比 / 平均分析师数,
    榜单：上行 Top10 / 下行 Top10 / 分歧 Top10, 行业表 + 完整表。
    """
    df = _latest_targets()
    if df.empty:
        return {"rows": 0}
    comp = _read("analyst/ndx_components.csv")
    total = len(comp)
    up = df[df["upside"].notna()]
    n = len(up)
    if n < 10:
        return {"rows": n}

    # 去极值典型：掐头去尾各 10%（timsun 同款口径——样本越高噪音越低）
    cuts = max(1, int(n * 0.1))
    trimmed = up["upside"].sort_values().iloc[cuts:-cuts]

    def row(t: pd.Series) -> dict:
        return {
            "ticker": t["ticker"],
            "company": t["company"],
            "industry": t["industry"],
            "price": float(t["price"]) if pd.notna(t["price"]) else None,
            "mean": float(t["target_mean"]) if pd.notna(t["target_mean"]) else None,
            "high": float(t["target_high"]) if pd.notna(t["target_high"]) else None,
            "low": float(t["target_low"]) if pd.notna(t["target_low"]) else None,
            "upside": round(float(t["upside"]), 2),
            "analysts": int(t["analysts"]) if pd.notna(t["analysts"]) else None,
            "rating": t.get("rating"),
        }

    tops = up.nlargest(10, "upside")
    bottoms = up.nsmallest(10, "upside")
    spread = up.copy()
    spread["_sp"] = spread["target_high"] - spread["target_low"]
    divs = spread.dropna(subset=["_sp"]).nlargest(10, "_sp")

    industry = (
        up.groupby("industry")
        .agg(
            coverage=("ticker", "count"),
            avg_space=("upside", "mean"),
            med_space=("upside", "median"),
            avg_analysts=("analysts", "mean"),
        )
        .reset_index()
    )
    # 行业内成分总数（分母，timsun 同款 X/Y）
    ind_total = _industry_totals(comp)
    industry["total_ind"] = industry["industry"].map(ind_total).fillna(0).astype(int)
    industry = industry.sort_values("avg_space", ascending=False)
    industries = []
    for _, r in industry.iterrows():
        industries.append(
            {
                "industry": r["industry"],
                "coverage": int(r["coverage"]),
                "total_ind": int(r["total_ind"]),
                "avg": round(float(r["avg_space"]), 2),
                "med": round(float(r["med_space"]), 2),
                "analysts": round(float(r["avg_analysts"]), 1),
            }
        )

    rich = (
        up[
            [
                "ticker",
                "company",
                "industry",
                "price",
                "target_mean",
                "target_high",
                "target_low",
                "upside",
                "analysts",
                "rating",
            ]
        ]
        .rename(columns={"target_mean": "mean", "target_high": "high", "target_low": "low"})
        .sort_values("upside", ascending=False)
        .to_dict("records")
    )
    for r in rich:
        for k in ("price", "mean", "high", "low"):
            r[k] = round(float(r[k]), 2) if pd.notna(r[k]) else None

    return {
        "date": str(df.index.max().date()),
        "rows": n,
        "total": total,
        "coverage_pct": round(n / total * 100, 1) if total else None,
        "avg_upside": round(float(up["upside"].mean()), 2),
        "med_upside": round(float(up["upside"].median()), 2),
        "trim_upside": round(float(trimmed.mean()), 2) if len(trimmed) else None,
        "above_share": round(float((up["upside"] > 0).mean() * 100), 1),
        "above_cnt": int((up["upside"] > 0).sum()),
        "avg_analysts": round(float(up["analysts"].mean()), 1),
        "tops": [row(t) for _, t in tops.iterrows()],
        "bottoms": [row(t) for _, t in bottoms.iterrows()],
        "divs": [row(t) for _, t in divs.iterrows()],
        "industries": industries,
        "table": rich,
    }


def ndx_radar() -> dict:
    """Nasdaq 100 成分股雷达：价格可得性 + 今日/短中期动能 + 行业强弱 + 成分行情。"""
    comp = _read("analyst/ndx_components.csv")
    # components 无 date 列（ticker/company/category），按 ticker 建立映射
    comp = comp.rename(columns={"category": "industry"})
    px = _csv("analyst/ndx_prices.csv")
    px = px.dropna(how="all")  # 兼容历史坏帧：整行 NaN 的当日行（2026-10-06）不当最新日
    if comp.empty or px.empty:
        return {"rows": 0}
    price_cols = [c for c in px.columns if c != "date"]
    if not price_cols:
        return {"rows": 0}

    last = px.iloc[-1]
    has = [c for c in price_cols if pd.notna(last.get(c))]
    n = len(has)
    if n < 10:
        return {"rows": n}

    # 每票：1D / 5D / 20D / 60D 涨跌 + 50D/200D 均线上方 + 趋势
    stats = {}
    for t in has:
        s = px[t].dropna()
        if len(s) < 70:
            continue
        chg = {}
        for w in (1, 5, 20, 60):
            if len(s) > w and s.iloc[-w - 1]:
                chg[w] = (float(s.iloc[-1]) / float(s.iloc[-w - 1]) - 1) * 100
        ma50 = float(s.tail(50).mean())
        ma200 = float(s.tail(200).mean()) if len(s) >= 200 else None
        price = float(s.iloc[-1])
        stats[t] = {
            "price": price,
            "chg1": round(chg.get(1), 2) if 1 in chg else None,
            "chg5": round(chg.get(5), 2) if 5 in chg else None,
            "chg20": round(chg.get(20), 2) if 20 in chg else None,
            "chg60": round(chg.get(60), 2) if 60 in chg else None,
            "above50": price > ma50,
            "above200": price > ma200 if ma200 else None,
        }

    # 行业强弱（等权）：1D / 20D / 50DMA+ 占比
    comp_map = comp.set_index("ticker")
    by_industry: dict[str, list[str]] = {}
    for t in has:
        if t not in stats:
            continue
        industry = comp_map.loc[t, "industry"] if t in comp_map.index else "未知"
        by_industry.setdefault(industry, []).append(t)
    ind_total = _industry_totals(comp)
    industries = []
    for ind, tk in by_industry.items():
        if len(tk) < 1:
            continue
        chg1 = [stats[t]["chg1"] for t in tk if stats[t]["chg1"] is not None]
        chg20 = [stats[t]["chg20"] for t in tk if stats[t]["chg20"] is not None]
        industries.append(
            {
                "industry": ind,
                "coverage": len(tk),
                "total_ind": int(ind_total.get(ind, len(tk))),
                "chg1": round(sum(chg1) / len(chg1), 2) if chg1 else None,
                "chg20": round(sum(chg20) / len(chg20), 2) if chg20 else None,
                "above50": round(sum(1 for t in tk if stats[t]["above50"]) / len(tk) * 100, 0),
            }
        )
    industries.sort(key=lambda x: (x["chg20"] is None, -(x["chg20"] or 0)))

    today_up = sum(1 for t in stats if (stats[t]["chg1"] or 0) > 0)
    today_up_pct = round(today_up / len(stats) * 100, 1) if stats else None
    # 每票最后有效交易日（timsun 完整行情表日期列——停牌股最后日期更早）
    last_dates: dict[str, str] = {}
    for t in stats:
        s = px[t].dropna()
        last_dates[t] = str(s.index[-1].date()) if not s.empty else str(px.index[-1].date())

    rows = []
    for t, st in stats.items():
        meta = comp_map.loc[t] if t in comp_map.index else {}
        rows.append(
            {
                "ticker": t,
                "company": meta.get("company", ""),
                "industry": meta.get("industry", ""),
                "price": round(st["price"], 2),
                "chg1": st["chg1"],
                "chg5": st["chg5"],
                "chg20": st["chg20"],
                "chg60": st["chg60"],
                "above50": st["above50"],
                "above200": st["above200"],
                "date": last_dates.get(t),
            }
        )
    rows.sort(key=lambda r: (r["chg20"] is None, -(r["chg20"] or 0)))

    strong20 = [r for r in rows if r["chg20"] is not None][:8]
    weak20 = sorted([r for r in rows if r["chg20"] is not None], key=lambda r: r["chg20"])[:8]

    # 近 20 个交易日指数收盘
    p = asset_prices()
    recent = []
    if not p.empty:
        pp = p[[k for k, _ in EQUITY_ROWS if k in p.columns]].dropna(how="all").tail(20)
        recent = [
            {
                "date": str(d.date()),
                "SPX": round(float(pp.loc[d, "SPX"]), 2) if "SPX" in pp else None,
                "NDX": round(float(pp.loc[d, "NDX"]), 2) if "NDX" in pp else None,
                "DJI": round(float(pp.loc[d, "DJI"]), 2) if "DJI" in pp else None,
                "RUT": round(float(pp.loc[d, "RUT"]), 2) if "RUT" in pp else None,
            }
            for d in pp.index
        ]

    return {
        "date": str(px.index[-1].date()),
        "rows": len(rows),
        "total": n,
        "price_share": round(len(stats) / n * 100, 1) if n else None,
        "today_up": today_up,
        "today_up_pct": today_up_pct,
        "above50_pct": round(sum(1 for s2 in stats.values() if s2["above50"]) / len(stats) * 100, 1)
        if stats
        else None,
        "above200_pct": round(
            sum(1 for s2 in stats.values() if s2["above200"])
            / sum(1 for s2 in stats.values() if s2["above200"] is not None)
            * 100,
            1,
        )
        if any(s2["above200"] is not None for s2 in stats.values())
        else None,
        "avg20": round(sum(s2["chg20"] or 0 for s2 in stats.values()) / len(stats), 2)
        if stats
        else None,
        "med20": round(
            float(
                pd.Series(
                    [s2["chg20"] for s2 in stats.values() if s2["chg20"] is not None]
                ).median()
            ),
            2,
        )
        if any(s2["chg20"] is not None for s2 in stats.values())
        else None,
        "verdict": _radar_verdict(today_up_pct),
        "industries": industries,
        "strong20": strong20,
        "weak20": weak20,
        "table": rows,
        "recent": recent,
    }


def _radar_verdict(today_up_pct: float | None) -> str:
    """雷达标签（timsun 同款语义）：上涨家数 2/3 附近 = 结构分化。"""
    if today_up_pct is None:
        return "—"
    if today_up_pct >= 70:
        return "全面强势"
    if today_up_pct >= 50:
        return "分化修复"
    return "内部走弱"


def equity_analysis(b: dict) -> dict:
    """3 段叙事（规则引擎；LLM 预留——_llm_generate 返回 dict 则直接使用）。"""
    llm = _llm_generate("equity_analysis")
    if llm:
        return llm
    a200 = b.get("abv200")
    a50 = b.get("abv50")
    gap = b.get("gap")
    # 动能集中度
    parts = []
    if gap is not None:
        if abs(gap) < 1.0:
            parts.append(f"SPX/RUT 20 日差 {gap:+.2f} pp 处于健康区间，不构成权重股独秀")
        else:
            parts.append(
                f"SPX/RUT 20 日差 {gap:+.2f} pp，存在{'权重股主导' if gap > 0 else '小盘轮动'}特征"
            )
    if a200 is not None:
        zone = "健康区间" if 60 <= a200 <= 80 else ("强势区间" if a200 > 80 else "警戒区间")
        parts.append(f"ABV200 {a200:.2f}%，位于 60-80% {zone}")
    out = {
        "momentum": {
            "title": "动能集中度",
            "text": "；".join(parts) + "。" if parts else "数据不足。",
        }
    }
    # 内部健康度
    parts = []
    if a50 is not None and a200 is not None:
        if a50 > a200:
            parts.append("ABV50 高于 ABV200，短周期修复强于长周期")
        else:
            parts.append("ABV50 低于 ABV200，短周期修复弱于长周期")
        if a200 is not None and a200 < 60:
            parts.append(f"ABV200 {a200:.1f}% 跌破 60% 阈值，内部走弱")
    out["health"] = {
        "title": "内部健康度",
        "text": "；".join(parts) + "。" if parts else "数据不足。",
    }
    # 展望
    parts = []
    if a200 is not None and gap is not None:
        if a200 > 60 and abs(gap) < 1:
            parts.append("广度健康、风格均衡，指数回调更接近健康轮动而非趋势破位")
        else:
            parts.append("广度或风格存在背离，需警惕回调扩大")
    parts.append("ABV200 是否站稳 60%、VIX 是否升破 17")
    out["outlook"] = {"title": "展望", "text": "\n".join(parts)}
    return out


# ── positioning 子页（CFTC COT） ─────────────────────────────────────────────

# 金融合约（对冲基金 L/S）与商品合约（管理资金 L/S）→ 测试可引用
FIN_SYMBOLS = ("NQ", "ES", "RTY", "VX", "ZF", "ZN", "ZB", "EUR", "JPY", "DXY", "BTC")
COMMODITY_SYMBOLS = ("GC", "SI", "HG", "CL", "NG", "SB", "KC", "CC", "ZC", "ZS", "ZW")


def _ls_cols(sym: str) -> tuple[str, str]:
    """(long 列, short 列)：金融 = HEDGE_L/HEDGE_S，商品 = MM_L/MM_S。"""
    if sym in FIN_SYMBOLS:
        return f"{sym}_HEDGE_L", f"{sym}_HEDGE_S"
    return f"{sym}_MM_L", f"{sym}_MM_S"


def _cot_net_stats(net: pd.Series) -> tuple[float, float, float | None]:
    """投机净仓序列 → (最新净值, 2 年百分位, 周变动)。

    百分位用标准中点秩 (count_less + 0.5 × count_equal)/n × 100（窗口 104 周），
    positioning / enso_block / _metals_cot 共用此口径，改定义只改这里。
    """
    val = float(net.iloc[-1])
    s2y = net.tail(104)
    pct = float(((s2y < val).sum() + 0.5 * (s2y == val).sum()) / len(s2y) * 100)
    wk = float(net.iloc[-1] - net.iloc[-2]) if len(net) >= 2 else None
    return val, pct, wk


# CFTC 合约元数据（timsun 同款展示：报告名 · 报告 code / 报告类型；
# code 在 cot.csv 未存，静态保留）
COT_META = {
    "NQ": ("纳斯达克100 E-mini", "NASDAQ MINI", "209742", "金融类 TFF"),
    "ES": ("标普500 E-mini", "E-MINI S&P 500", "13874A", "金融类 TFF"),
    "RTY": ("罗素2000 E-mini", "E-MINI RUSSELL 2000", "132741", "金融类 TFF"),
    "VX": ("VIX 期货", "VIX FUTURES", "1170E1", "金融类 TFF"),
    "ZF": ("5年美债", "UST 5Y NOTE", "044601", "金融类 TFF"),
    "ZN": ("10年美债", "UST 10Y NOTE", "043602", "金融类 TFF"),
    "ZB": ("30年美债", "UST BOND", "020601", "金融类 TFF"),
    "EUR": ("欧元", "EURO FX", "099741", "金融类 TFF"),
    "JPY": ("日元", "JAPANESE YEN", "097741", "金融类 TFF"),
    "DXY": ("美元指数", "USD INDEX", "098662", "金融类 TFF"),
    "GC": ("黄金", "GOLD", "088691", "商品类 DISAGG"),
    "SI": ("白银", "SILVER", "084691", "商品类 DISAGG"),
    "HG": ("铜", "COPPER", "089692", "商品类 DISAGG"),
    "CL": ("WTI 原油", "WTI CRUDE OIL", "067651", "商品类 DISAGG"),
    "NG": ("天然气", "NATURAL GAS", "023651", "商品类 DISAGG"),
    "SB": ("11号原糖", "SUGAR NO. 11", "080732", "商品类 DISAGG"),
    "KC": ("咖啡", "COFFEE C", "083731", "商品类 DISAGG"),
    "CC": ("可可", "COCOA", "073732", "商品类 DISAGG"),
    "ZC": ("玉米", "CORN", "002602", "商品类 DISAGG"),
    "ZS": ("大豆", "SOYBEANS", "005602", "商品类 DISAGG"),
    "ZW": ("小麦", "WHEAT-SRW", "001602", "商品类 DISAGG"),
    "BTC": ("比特币", "BITCOIN", "133741", "金融类 TFF"),
}
COT_TIPS = {
    "index_vol": (
        "股指仓位看风险偏好是否拥挤（注：VIX 期货多空对应波动率本身，净空通常对应偏风险偏好）。"
    ),
    "rates": "美债期货仓位指期货价格方向（做多押注收益率下行，做空押注收益率上行）。",
    "fx": "外汇仓位看美元与非美货币的拥挤方向（EUR/JPY 为非美兑美元，与 DXY 方向相反）。",
    "commodities": "商品仓位看再通胀交易是否拥挤，以及趋势资金有没有追随。",
    # ag_softs：天气升水拥挤度（ENSO 专题联动，与 agriculture 页 #enso 段同口径）
    "ag_softs": "农产品与软商品仓位看天气升水（Weather Premium）是否已被投机资金买满；"
    "极端多头下若产区降雨改善，极易引发踩踏式回吐。",
}

_GROUP_ZH = {
    "index_vol": "股指",
    "rates": "利率",
    "fx": "外汇",
    "commodities": "商品",
    "ag_softs": "农产品",
}


def _cot_reading(
    label: str,
    week_dir: str | None = None,
    net_val: float | None = None,
    symbol: str | None = None,
) -> str:
    """合约解读第一句：按 2 年百分位桶、绝对净仓符号与合约标的语义给出一致方向含义。"""
    if symbol == "VX":
        if label == "极度看多":
            return (
                "VIX 期货处在极度偏多区间，做多波动率拥挤（对冲情绪高）；"
                "若市场企稳，波动率多头易回吐。"
            )
        if label == "偏多":
            return "VIX 期货仓位偏多，避险与波动率对冲需求升温，但尚未到最拥挤状态。"
        if label == "极度看空":
            return (
                "VIX 期货处在极度偏空区间，做空波动率拥挤（偏风险偏好）；"
                "一旦波动率回升，易引发空头回补。"
            )
        if label == "偏空":
            return (
                "VIX 期货仓位偏空（净空做空波动率），反映市场偏风险偏好；"
                "若波动率抬头，需留意空头回补。"
            )
        return "VIX 期货仓位处在中性区间，单独看 CFTC 还不能给出强方向结论。"
    if label == "极度看多":
        if net_val is not None and net_val < 0:
            return (
                "2 年分位处在极高区间（相对近两年净空已大幅回补），"
                "但绝对仓位仍为净空，继续上行需观察新增买盘。"
            )
        return "仓位处在极度看多区间，趋势资金已经明显站队；继续上涨需要新增买盘确认。"
    if label == "极度看空":
        if net_val is not None and net_val > 0:
            return (
                "2 年分位处在极低区间（相对近两年净多已大幅回落），"
                "多头仓位偏轻；若价格企稳，具备回补空间。"
            )
        return "仓位处在极度看空区间，市场共识悲观；若价格抗跌，容易出现空头回补。"
    if label == "偏多":
        if net_val is not None and net_val < 0:
            return "2 年分位偏高（净空相对近两年偏轻），但绝对仓位仍为净空，资金尚未彻底翻多。"
        return "仓位偏多，趋势资金倾向支持上行，但并未到最拥挤状态。"
    if label == "偏空":
        if net_val is not None and net_val > 0:
            return "2 年分位偏低（净多相对近两年偏轻），趋势资金态度趋于谨慎，但尚未转为净空。"
        return "仓位偏空，资金仍偏防御；若价格转强，需要观察净空是否开始回补。"
    return "仓位处在中性区间，单独看 CFTC 还不能给出强方向结论。"


def _cot_week_text(week_dir: str | None) -> str:
    if week_dir == "增仓":
        return "本周净仓增加，资金边际上在加多或减空。"
    if week_dir == "减仓":
        return "本周净仓下降，资金边际上在减多或加空。"
    if week_dir == "持平":
        return "本周净仓持平，多空力量边际变化均衡。"
    return ""


# 组判断模板（非极端时 timsun 同款；极端时换拥挤警示）
COT_VERDICT = {
    "index_vol": "股指投机仓位不极端，价格方向更多要看盈利、利率和期权结构确认。",
    "rates": "利率仓位不极端，长端利率的下一步更依赖通胀、财政供给和美联储定价。",
    "fx": "外汇仓位不极端，汇率方向更依赖利差和美元流动性。",
    "commodities": "商品仓位不极端，价格更需要库存、地缘和美元方向确认。",
    "ag_softs": "农产品仓位不极端，价格方向更多跟随产区气象与单产报告，持仓只是背景。",
}
COT_VERDICT_EXTREME = {
    "index_vol": "股指投机仓位较极端，拥挤状态下价格反向时波动会放大，关注 " + "{f}" + "。",
    "rates": "利率仓位较极端，拥挤状态下数据反向时的波动会放大，关注 " + "{f}" + "。",
    "fx": "外汇仓位较极端，拥挤状态下汇率反向波动会放大，关注 " + "{f}" + "。",
    "commodities": "商品仓位较极端，拥挤状态下价格反向时的波动会放大，关注 " + "{f}" + "。",
    "ag_softs": "农产品仓位较极端——天气升水已被投机资金买满，"
    "产区降雨改善或丰产报告会引发踩踏式回吐，关注 " + "{f}" + "。",
}
_AG_EXTREME_BEAR = (
    "农产品仓位偏向极度看空——资金对产区天气风险与供给紧缩定价极低，"
    "异常天气或减产预期容易触发空头回补，关注 {f}。"
)
_AG_EXTREME_MIXED = "农产品仓位冷热分化明显，极端仓位下产区气象催化易放大双向波动，关注 {f}。"


def _group_verdict(g: str, contracts: list[dict]) -> str:
    """组判断：无极端合约走常态；部分极端明确点出；半数以上极端走拥挤警示。"""
    ext = sorted(
        (c for c in contracts if c["label"].startswith("极度")),
        key=lambda c: abs(c["pct_2y"] - 50),
        reverse=True,
    )
    if not ext:
        return COT_VERDICT[g]
    ext_desc = "、".join(f"{c['name']}（{c['pct_2y']:.1f}）" for c in ext)
    majority = len(ext) / len(contracts) > 0.5
    if g == "ag_softs":
        has_bull = any(c["label"] == "极度看多" for c in ext)
        has_bear = any(c["label"] == "极度看空" for c in ext)
        if has_bull and has_bear:
            return (
                _AG_EXTREME_MIXED.format(f=ext_desc)
                if majority
                else f"农产品组内冷热分化，{ext_desc}已进入极端区间，双向催化出现时波动会放大。"
            )
        if has_bear:
            all_net_long = all(c.get("net", 0) > 0 for c in ext)
            if majority:
                if all_net_long:
                    return (
                        f"农产品仓位偏向低分位——天气风险溢价大幅回落、多头仓位偏轻，"
                        f"异常天气或减产预期容易触发买盘回补，关注 {ext_desc}。"
                    )
                return _AG_EXTREME_BEAR.format(f=ext_desc)
            if all_net_long:
                return (
                    f"农产品仓位整体尚未全面拥挤，但{ext_desc}已处极度看空区间——"
                    "天气风险溢价大幅回落、多头仓位偏轻，异常天气易触发买盘回补。"
                )
            return (
                f"农产品仓位整体尚未全面拥挤，但{ext_desc}已处极度看空区间——"
                "天气风险定价极低，异常天气易触发空头回补。"
            )
        return (
            COT_VERDICT_EXTREME[g].format(f=ext_desc)
            if majority
            else (
                f"农产品仓位整体尚未全面拥挤，但{ext_desc}已处极度看多区间——"
                "天气升水买满后若产区降雨改善，易引发踩踏式回吐。"
            )
        )
    if majority:
        return COT_VERDICT_EXTREME[g].format(f=ext_desc)
    return (
        f"{_GROUP_ZH.get(g, g)}仓位整体尚未全面拥挤，但{ext_desc}已进入极端区间，反向波动会放大。"
    )


def positioning() -> dict:
    cot = _csv("cot/cot.csv")
    if cot.empty or len(cot) < 52:
        return {"crowding": None, "groups": [], "note": "COT 样本不足（<52 周）"}
    cot = cot[~cot.index.duplicated(keep="last")].sort_index()
    # 投机净仓 = L − S：金融=对冲基金(HEDGE_L−HEDGE_S)，商品=管理资金(MM_L−MM_S)
    longs: dict[str, pd.Series] = {}
    shorts: dict[str, pd.Series] = {}
    net: dict[str, pd.Series] = {}
    for sym in FIN_SYMBOLS + COMMODITY_SYMBOLS:
        lcol, scol = _ls_cols(sym)
        if lcol in cot.columns and scol in cot.columns:
            longs[sym] = cot[lcol]
            shorts[sym] = cot[scol]
            net[sym] = cot[lcol] - cot[scol]
    # 百分位（近 2 年滚动窗口取最新）
    # timsun 同款组合同：股指组无 RTY、外汇含 DXY、商品仅 GC/CL（其余合约仍拉取入库）
    groups_def = {
        "index_vol": ["NQ", "ES", "VX"],
        "rates": ["ZF", "ZN", "ZB"],
        "fx": ["EUR", "DXY", "JPY"],
        "commodities": ["GC", "CL"],
        # 气候敏感型农产品/软商品（天气升水拥挤度；timsun 扩展组）
        "ag_softs": ["SB", "KC", "CC", "ZC", "ZS", "ZW"],
    }
    latest = cot.index[-1]
    out = {"latest_report": str(latest.date()), "groups": [], "crowding": None}
    all_pct = []
    for g, syms in groups_def.items():
        contracts = []
        for sym in syms:
            if sym not in net:
                continue
            s = net[sym].dropna()
            if len(s) < 52:
                continue
            net_val, pct, wk = _cot_net_stats(s)
            last_dt = s.index[-1]
            label = (
                "极度看多"
                if pct >= 90
                else (
                    "偏多"
                    if pct >= 75
                    else ("极度看空" if pct <= 10 else ("偏空" if pct <= 25 else "中性"))
                )
            )
            week_dir = (
                "增仓"
                if wk is not None and wk > 0
                else ("减仓" if wk is not None and wk < 0 else ("持平" if wk is not None else None))
            )
            name, cme, code, kind = COT_META.get(sym, (sym, sym, "", ""))
            # 2 年迷你图：投机方（金融=HEDGE，商品=MM）vs 资管（金融=ASSET，商品无）
            if sym in FIN_SYMBOLS:
                spec = cot[f"{sym}_HEDGE_L"] - cot[f"{sym}_HEDGE_S"]
                asset = cot[f"{sym}_ASSET_L"] - cot[f"{sym}_ASSET_S"]
            else:
                spec = cot[f"{sym}_MM_L"] - cot[f"{sym}_MM_S"]
                asset = pd.Series(index=cot.index, dtype=float)
            tail = cot.index[-53:]  # 迷你图窗口 1 年（52 周 + 当前），timsun 同款
            spark = {
                "dates": [str(d.date()) for d in tail],
                "spec": [None if pd.isna(v) else round(float(v), 0) for v in spec.reindex(tail)],
                "asset": [None if pd.isna(v) else round(float(v), 0) for v in asset.reindex(tail)],
            }
            oi_col = f"{sym}_OI"
            oi_raw = cot.loc[last_dt, oi_col] if oi_col in cot.columns else None
            contracts.append(
                {
                    "symbol": sym,
                    "name": name,
                    "cme": cme,
                    "code": code,
                    "kind": kind,
                    "report_date": str(last_dt.date()),
                    "sample_weeks": int(min(len(s), 104)),
                    "net": round(net_val, 0),
                    "pct_2y": round(pct, 1),
                    "label": label,
                    "week_chg": round(wk, 0) if wk is not None else None,
                    "week_dir": week_dir,
                    "reading": _cot_reading(label, week_dir, net_val, symbol=sym)
                    + " "
                    + _cot_week_text(week_dir),
                    "long": round(float(longs[sym].loc[last_dt]), 0),
                    "short": round(float(shorts[sym].loc[last_dt]), 0),
                    "oi": round(float(oi_raw), 0) if pd.notna(oi_raw) else None,
                    "spark": spark,
                }
            )
            all_pct.append(abs(pct - 50) * 2)
        if contracts:
            worst = max(contracts, key=lambda c: abs(c["pct_2y"] - 50))
            bulls = sum(1 for c in contracts if c["label"].endswith("看多") or c["label"] == "偏多")
            bears = sum(1 for c in contracts if c["label"].endswith("看空") or c["label"] == "偏空")
            verdict = _group_verdict(g, contracts)
            out["groups"].append(
                {
                    "name": g,
                    "tip": COT_TIPS.get(g, ""),
                    "contracts": contracts,
                    "summary": (
                        f"最极端：{worst['symbol']}（2 年百分位 "
                        f"{worst['pct_2y']:.1f}，{worst['label']}）"
                    ),
                    "verdict": verdict,
                    "focus": {
                        "symbol": worst["symbol"],
                        "name": worst.get("name", worst["symbol"]),
                        "pct_2y": worst["pct_2y"],
                    },
                    "bulls": bulls,
                    "bears": bears,
                }
            )
    if all_pct:
        out["crowding"] = round(sum(all_pct) / len(all_pct), 1)
        all = [c for g in out["groups"] for c in g["contracts"]]
        bulls = sum(1 for c in all if c["label"].endswith("看多") or c["label"] == "偏多")
        bears = sum(1 for c in all if c["label"].endswith("看空") or c["label"] == "偏空")
        ext_bull = sum(1 for c in all if c["label"] == "极度看多")
        ext_bear = sum(1 for c in all if c["label"] == "极度看空")
        ext = [c for c in all if c["label"].startswith("极度")]
        neutral_n = len(all) - bulls - bears
        extremes = sorted(ext, key=lambda c: abs(c["pct_2y"] - 50), reverse=True)
        out["overview"] = {
            "bias": "偏多" if bulls > bears else ("偏空" if bears > bulls else "中性"),
            "counts": {
                "bull": bulls,
                "bear": bears,
                "neutral": neutral_n,
                "extreme": len(ext),
                "extreme_bull": ext_bull,
                "extreme_bear": ext_bear,
                "total": len(all),
            },
            "extremes": [
                {"symbol": c["symbol"], "name": c["name"], "pct_2y": c["pct_2y"]} for c in extremes
            ],
        }
    return out


# ── fx 子页 ──────────────────────────────────────────────────────────────────


# fx 归一化走势图序列（近 6 个月，timsun FX Dashboard 同款 9 条）
FX_CHART_ROWS: list[tuple[str, str]] = [
    ("DXY", "美元指数"),
    ("EURUSD", "EUR/USD"),
    ("GBPUSD", "GBP/USD"),
    ("AUDUSD", "AUD/USD"),
    ("USDJPY", "USD/JPY"),
    ("USDCNH", "USD/CNH"),
    ("USDKRW", "USD/KRW"),
    ("USDMXN", "USD/MXN"),
    ("EURJPY", "EUR/JPY"),
]


def fx() -> dict:
    df = fx_series()
    if df.empty:
        return {"breadth": None, "dashboard": [], "chart": {"dates": [], "series": {}}}
    # 20D USD 压力：直接报价（USDXXX）= 原始 20D 变化；间接（XXXUSD）= 取负
    INDIRECT = {"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"}  # 美元在分母
    rows = []
    groups: dict[str, list[float]] = {}
    for key, (ticker, name, group) in FX_PAIRS.items():
        if key not in df.columns:
            continue
        s = df[key].dropna()
        if len(s) < 5:
            continue
        d1, d5, d20, d60 = _chg(s, 1), _chg(s, 5), _chg(s, 20), _chg(s, 60)
        sign = -1 if key in INDIRECT else 1
        pressure = round(sign * d20, 2) if d20 is not None else None
        if pressure is not None:
            groups.setdefault(group, []).append(pressure)
        rows.append(
            {
                "symbol": ticker,
                "key": key,
                "group": group,
                "name": name,
                "last": float(s.iloc[-1]),
                "d1": round(d1, 2) if d1 is not None else None,
                "d5": round(d5, 2) if d5 is not None else None,
                "d20": round(d20, 2) if d20 is not None else None,
                "d60": round(d60, 2) if d60 is not None else None,
                "pressure": pressure,
            }
        )
    # 美元广度：分组压力均值 → 强弱标签
    breadth = []
    for g, vals in groups.items():
        avg = sum(vals) / len(vals)
        label = "美元走弱" if avg < -1 else ("美元走强" if avg > 1 else "美元中性")
        breadth.append({"group": g, "avg_pressure": round(avg, 2), "label": label, "n": len(vals)})
    # 美元广度按对统计（每组均值供展示；weak/strong/total 计数基于对级压力）
    weak_count = sum(1 for r in rows if r["pressure"] is not None and r["pressure"] < -1)
    strong_count = sum(1 for r in rows if r["pressure"] is not None and r["pressure"] > 1)
    total_pairs = sum(1 for r in rows if r["pressure"] is not None)
    overall = _fx_verdict(weak_count, strong_count, total_pairs)
    # verdict/note 规则引擎：阈值固定、无随机；数据缺失时 verdict 降级为「—」
    all_pressures = [r["pressure"] for r in rows if r["pressure"] is not None]
    if all_pressures:
        avg_all = sum(all_pressures) / len(all_pressures)
        overall["note"] = f"20日美元压力均值 {avg_all:+.2f}%"
    else:
        overall["note"] = "数据不足"

    def _d20(key: str) -> float | None:
        return next((r["d20"] for r in rows if r["key"] == key), None)

    def _generic(vals: list[float]) -> tuple[str, str]:
        """通用组内一致性判定：σ>1 分化；|均值|≤0.5 震荡；否则美元同步走强/走弱。"""
        if not vals:
            return "—", "数据不足，先运行 ./bin/fetch_fx"
        m = sum(vals) / len(vals)
        sd = float(np.std(vals))
        if sd > 1.0:
            return "分化", f"组内美元压力标准差 {sd:.2f}，强弱不齐，勿以均值代表全组"
        if abs(m) <= 0.5:
            return "震荡", f"组内美元压力均值 {m:+.2f}%，方向未定，等待突破确认"
        word = "美元同步走强" if m > 0 else "美元同步走弱"
        return word, f"组内美元压力均值 {m:+.2f}%，走势一致，顺势观察"

    # G10 与商品货币在展示上合并成一张卡：verdict 按合并池计算，两组共用
    g10_verdict = _generic(groups.get("G10", []) + groups.get("商品货币", []))
    cnh = _d20("USDCNH")
    if cnh is None:
        asia_verdict = "—"
    elif abs(cnh) <= 0.5:
        asia_verdict = "CNH 区间震荡"
    elif cnh > 0:
        asia_verdict = "CNH 承压"
    else:
        asia_verdict = "CNH 走强"
    hb = groups.get("高贝塔EM", [])
    asia_note = f"高贝塔EM 美元压力 {sum(hb) / len(hb):+.2f}%" if hb else "数据不足"
    # JPY carry 卡（非表格分组）：USDJPY 与 EURJPY 双腿同向阈值判定
    uj, ej = _d20("USDJPY"), _d20("EURJPY")
    if uj is None or ej is None:
        jpy = {"verdict": "—", "note": "数据不足，先运行 ./bin/fetch_fx", "d20": uj}
    elif uj < -1 and ej < -1:
        jpy = {
            "verdict": "日元回补压力",
            "note": f"日元双腿同步下行（{uj:+.2f}% / {ej:+.2f}%），警惕套息平仓",
            "d20": uj,
        }
    elif uj > 1 and ej > 1:
        jpy = {
            "verdict": "套息交易活跃",
            "note": f"日元双腿同步上行（{uj:+.2f}% / {ej:+.2f}%），套息交易活跃",
            "d20": uj,
        }
    else:
        jpy = {
            "verdict": "中性",
            "note": f"USD/JPY 与 EUR/JPY 未同向越过 ±1%（{uj:+.2f}% / {ej:+.2f}%）",
            "d20": uj,
        }
    for b in breadth:
        g = b["group"]
        if g in ("G10", "商品货币"):
            b["verdict"], b["note"] = g10_verdict
        elif g == "亚洲/EM":
            b["verdict"], b["note"] = asia_verdict, asia_note
        else:
            b["verdict"], b["note"] = _generic(groups.get(g, []))
    # 各组全量对数量（前端“有数据 N/M”分母；dashboard 只含有历史深度的对）
    group_pairs: dict[str, int] = {}
    for _t, _n, g in FX_PAIRS.values():
        group_pairs[g] = group_pairs.get(g, 0) + 1
    return {
        "breadth": {
            "groups": breadth,
            "overall": overall,
            "group_pairs": group_pairs,
            "jpy_carry": jpy,
        },
        "dashboard": rows,
        # 近 6 个月归一化走势（窗口首日 0%，各对自身涨跌幅，equities 同款结构）
        "chart": _index_normalized(df.tail(126), FX_CHART_ROWS),
        "as_of": str(df.index[-1])[:10],
    }


def _fx_verdict(weak_count: int, strong_count: int, total_pairs: int) -> dict:
    """美元广度判定（对级）：0 对 → 数据不足；半数以上走弱 → 走弱；半数以上走强 → 走强；
    两者都不足半数且强弱均有 → 分化；全为中性（−1..+1）→ 中性。"""
    if total_pairs == 0:
        return {"weak": 0, "strong": 0, "total": 0, "verdict": "数据不足"}
    if weak_count >= total_pairs / 2:
        verdict = "美元走弱"
    elif strong_count >= total_pairs / 2:
        verdict = "美元走强"
    elif weak_count == 0 and strong_count == 0:
        verdict = "美元中性"
    else:
        verdict = "分化"
    return {
        "weak": weak_count,
        "strong": strong_count,
        "total": total_pairs,
        "verdict": verdict,
    }


# ── bonds / commodities / crypto 子页 ────────────────────────────────────────


def bonds() -> dict:
    p = asset_prices()
    return {
        "cards": _price_rows(p, BOND_ROWS),
        "recent": _recent_prices(p, [k for k, _ in BOND_ROWS]),
    }


def _etf_holdings_block() -> dict | None:
    """贵金属 ETF 官方持仓（GLD 金 / SLV 银）：日度持仓序列 + 1D/1W/1M/3M 净流入（吨）。

    数据源 src/fetchers/etf_holdings_fetcher.py（GLD 官方吨位 + SLV 份额换算估算）。
    缺文件返回 None，不阻断主端点。
    """
    df = _csv("commodities/etf_holdings.csv")
    if df.empty or "gld_tonnes" not in df.columns:
        return None
    sub = df.tail(500)  # 页面画图窗口：约 2 年
    out: dict = {
        "dates": [str(d.date()) for d in sub.index],
        "gld": {},
        "slv": {},
    }
    for col, key in (("gld_tonnes", "gld"), ("slv_tonnes_est", "slv")):
        if col not in df.columns:
            continue
        out[key]["series"] = [None if pd.isna(v) else round(float(v), 1) for v in sub[col]]
        s = df[col].dropna()
        if len(s) < 6:
            continue
        d = s.diff().dropna()

        def _nd(n: int, _d=d) -> float | None:
            tail = _d.tail(n)
            return round(float(tail.sum()), 1) if len(tail) else None

        out[key]["flows"] = {
            "latest": round(float(s.iloc[-1]), 1),
            "d1": round(float(s.iloc[-1] - s.iloc[-2]), 1),
            "w1": _nd(5),
            "m1": _nd(21),
            "m3": _nd(63),
            "latest_date": str(s.index[-1].date()),
        }
    if not out["gld"]:
        return None
    return out


def _wgc_flows_block() -> dict | None:
    """WGC 全球黄金 ETF 分区域月度净流入（US$mn）。

    数据源 src/fetchers/wgc_fetcher.py（登录会话下载月度 xlsx，区域 = 基金求和）。
    缺文件返回 None，不阻断主端点。
    """
    df = _csv("wgc/etf_flows.csv")
    if df.empty:
        return None
    latest = df.index[-1]
    return {
        # index 可能是 Timestamp（pd.parse_dates）或 'YYYY-MM' 字符串，统一成 YYYY-MM
        "latest_month": (
            latest.strftime("%Y-%m") if hasattr(latest, "strftime") else str(latest)[:7]
        ),
        # 近 24 个月，前端画图用；date 升序（YYYY-MM）
        "months": [d.strftime("%Y-%m") for d in df.index[-24:]],
        "series": {
            reg: [None if pd.isna(v) else round(float(v), 1) for v in df[reg].tail(24)]
            for reg in sorted(df.columns)
            if reg in ("North America", "Europe", "Asia", "Other")
        },
    }


def _wgc_holdings_block() -> dict | None:
    """WGC 全球黄金 ETF 总持仓月末序列（2003 起）+ 金价（月末）。"""
    df = _csv("wgc/wgc_holdings.csv")
    if df.empty or "global_tonnes" not in df.columns:
        return None
    s = df["global_tonnes"].dropna()
    if s.empty:
        return None
    d1 = round(float(s.iloc[-1] - s.iloc[-2]), 1) if len(s) > 1 else None
    out: dict = {
        "latest_date": str(s.index[-1].date()),
        "latest": round(float(s.iloc[-1]), 1),
        "d1": d1,
        "dates": [str(x.date()) for x in s.index],
        "series": [round(float(v), 1) for v in s],
    }
    if "gold_usd_oz" in df.columns:
        px = df["gold_usd_oz"].reindex(s.index)
        out["gold_price"] = [None if pd.isna(v) else round(float(v), 1) for v in px]
    return out


def _wgc_fund_flows_block() -> dict | None:
    """WGC 单基金最新快照（月/季流入流出 + 持仓 + AUM，覆盖写 JSON）。"""
    p = ROOT / "data" / "wgc" / "fund_flows_latest.json"
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    funds = [f for f in raw.get("funds", []) if f.get("m_flows_musd") is not None]
    if not funds:
        return None
    return {
        "as_of": raw.get("as_of"),
        # 入/出 TOP10（按月净流入绝对值排，全 140 只基金太长，页面只看头部）
        "inflow": sorted(funds, key=lambda f: f["m_flows_musd"], reverse=True)[:10],
        "outflow": sorted(funds, key=lambda f: f["m_flows_musd"])[:10],
    }


def _enso_phase(oni: float) -> str:
    """ONI 值 → 中文相位标签（NOAA 官方阈值：±0.5/±1.0/±1.5/±2.0）。"""
    if oni >= 2.0:
        return "超强厄尔尼诺"
    if oni >= 1.5:
        return "强厄尔尼诺"
    if oni >= 0.5:
        return "厄尔尼诺"
    if oni <= -2.0:
        return "超强拉尼娜"
    if oni <= -1.5:
        return "强拉尼娜"
    if oni <= -0.5:
        return "拉尼娜"
    return "ENSO 中性"


def _enso_signals(
    oni: float, chg_3m: float | None, mom: dict, cot: dict, cpi_food: dict
) -> list[dict]:
    """三段式规则引擎研判（\n 分三行，对齐 R.LINES_CONCLUSION 结论/依据/触发；

    行内不再带「依据：」「触发：」前缀——格标题由 sigBlocks 按行渲染，
    与 rates / metals 的三行契约同风格。
    """
    out = []
    phase = _enso_phase(oni)
    rising = chg_3m is not None and chg_3m > 0

    # 段 1：气候相位与产区传导
    if phase == "ENSO 中性":
        concl = f"ENSO 中性（ONI {oni:+.2f}°C），气候对农产品定价的影响转入产区自身气象主导。"
        trig = "ONI 连续两个月 ≥ +0.5°C 或 ≤ −0.5°C，将重新进入事件相位。"
    elif "厄尔尼诺" in phase:
        state = "建立/强化" if rising else "见顶/消退"
        concl = (
            f"厄尔尼诺{state}（{phase}，ONI {oni:+.2f}°C"
            + (f"，3 个月走扩 {chg_3m:+.2f}°C" if chg_3m is not None else "")
            + "），降水向中东太平洋转移，南亚/澳洲/东南亚偏干、巴西南部偏湿。"
        )
        trig = (
            "ONI 高于 +2.0°C（超强）时产区减产预期最盛；"
            "若 Niño-3.4 距平连续两期回落 ≥0.5°C，视为事件见顶信号。"
        )
    else:
        state = "建立/强化" if rising else "见顶/消退"
        concl = (
            f"拉尼娜{state}（{phase}，ONI {oni:+.2f}°C），中西部美国/阿根廷偏干、"
            "澳洲北部偏湿，对玉米/大豆单产的威胁大于对软商品。"
        )
        trig = "ONI 回到 −0.5°C 以上并持续，视为事件退出信号。"
    parts = []
    if mom.get("leaders"):
        parts.append("领涨：" + "、".join(f"{n} {v:+.1f}%" for n, v in mom["leaders"][:2]))
    if mom.get("avg_20d") is not None:
        parts.append(f"6 品种 20D 等权 {mom['avg_20d']:+.2f}%")
    basis = f"{'；'.join(parts)}。" if parts else "盘面动量数据不足。"
    out.append(
        {
            "title": "气候相位与产区传导",
            "text": f"{concl}\n{basis}\n{trig}",
        }
    )

    # 段 2：盘面定价与持仓拥挤度
    worst = cot.get("worst")
    pct = worst.get("pct_2y") if worst else None
    if pct is None:
        concl2 = "农产品 COT 数据不足，拥挤度暂无法判定。"
    elif pct >= 85 and (mom.get("avg_20d") or 0) > 0:
        concl2 = (
            f"天气升水高度拥挤：{worst['name']} 管理基金净多 2 年分位 {pct:.0f}%"
            "，且盘面动量为正——产区降雨改善极易引发多头踩踏。"
        )
    elif pct <= 20 and "厄尔尼诺" in phase and rising:
        concl2 = (
            f"气候风险尚未被投机头寸充分定价：{worst['name']} 分位仅 {pct:.0f}%"
            "，而 ONI 在走扩——具备空头回补弹性。"
        )
    else:
        concl2 = (
            f"农产品持仓拥挤度中性（最极值为 {worst['name']} 2 年分位 {pct:.0f}%），"
            "天气升水未被单边买满，跟随产区气象节奏即可。"
        )
    parts = []
    if worst:
        parts.append(f"CFTC 最拥挤：{worst['name']}（2 年分位 {pct:.0f}%）")
    if mom.get("leaders"):
        parts.append("盘面领涨：" + "、".join(f"{n} {v:+.1f}%" for n, v in mom["leaders"][:2]))
    basis2 = f"{'；'.join(parts)}。" if parts else "COT/盘面数据不足。"
    trig2 = "任一品种分位 ≥85% 后，跌破 20 日均线视为拥挤多头减仓信号。"
    out.append(
        {
            "title": "盘面定价与持仓拥挤度",
            "text": f"{concl2}\n{basis2}\n{trig2}",
        }
    )

    # 段 3：宏观通胀外溢
    val = cpi_food.get("value")
    trend = cpi_food.get("chg_1m")
    if val is None:
        concl3 = "食品 CPI 数据不足，宏观传导暂无法判定。"
        basis3 = "FRED CPI_FOOD 缺失。"
    else:
        dir_txt = (
            "上行" if (trend is not None and trend > 0) else "回落" if trend is not None else ""
        )
        concl3 = f"食品 CPI 同比 {val}%（较上月 {trend:+.2f}pp {dir_txt}），" + (
            "上游农产品 20D 动量为正，气候升水正向居民食品通胀传导。"
            if (mom.get("avg_20d") or 0) > 1 and (trend is not None and trend > 0)
            else "上游农产品动量尚未显著外溢至居民食品价格。"
        )
        avg20 = mom.get("avg_20d") or 0
        basis3 = f"CPI_FOOD {val}%（{cpi_food.get('as_of', '')}）；农业篮子 20D {avg20:+.2f}%。"
    trig3 = "食品 CPI 同比连续两月上行且农业篮子 3 个月涨幅 >5%，视为外溢确认。"
    out.append(
        {
            "title": "宏观通胀外溢",
            "text": f"{concl3}\n{basis3}\n{trig3}",
        }
    )
    return out


# 厄尔尼诺经典传导路径（静态速查表：区域气象 → 期货 → 机制 → 可交易载体）
ENSO_PLAYBOOK = [
    [
        "东南亚/印度 干旱少雨",
        "11号原糖 SB",
        "甘蔗压榨受挫 + 印度出口配额收紧，供给收缩弹性最大",
        "DBA / ADM",
    ],
    [
        "西非（科特迪瓦/加纳） 干热",
        "可可 CC",
        "哈马坦风叠加干旱，豆荚失水减产，主产区占全球 6 成",
        "DBA / NIB 相关（无美股直接标的）",
    ],
    [
        "巴西/阿根廷 降水反转",
        "大豆 ZS / 玉米 ZC",
        "巴西南部偏湿、阿根廷偏干，播种与灌浆期错配反复定价",
        "SOYB / CORN / DE",
    ],
    [
        "澳洲 干旱减产",
        "小麦 ZW",
        "东澳降水偏少，全球小麦贸易流收紧，替代买盘流向北美",
        "WEAT / ADM",
    ],
    [
        "北美 暖冬（厄尔尼诺典型）",
        "天然气 NG",
        "取暖需求下滑，库存去化放缓，冬季旺季预期被压制",
        "UNG / BOIL",
    ],
    [
        "南美 矿区洪涝/干旱",
        "铜 HG",
        "智利/秘鲁降水异常影响露天采矿与选矿，供给扰动溢价",
        "FCX（铜）相关",
    ],
]


def enso_block(p: pd.DataFrame) -> dict | None:
    """ENSO 气候专题块（/assets/agriculture #enso 段）：只读本地 CSV/JSON，不写盘。

    ONI / 诊断研报 / 农产品价格 / COT 持仓 / 食品 CPI 任一主数据缺失时，
    缺什么降什么（None 字段由前端段级隐藏），仅 ONI 完全缺失才返回 None。
    """
    oni_df = _csv("macro/enso.csv")
    if oni_df.empty or "oni" not in oni_df.columns:
        return None
    oni_s = oni_df["oni"].dropna()
    if oni_s.empty:
        return None
    cur = float(oni_s.iloc[-1])
    chg_3m = None
    if len(oni_s) >= 4:
        chg_3m = round(cur - float(oni_s.iloc[-4]), 2)
    season = str(oni_df["season"].iloc[-1])
    label = f"{oni_s.index[-1].year} {season}"

    # 农产品 20D 动量（等权均值 + 领涨/领跌）
    agri_syms = [k for k, _ in AGRI_ROWS]
    name_map = dict(AGRI_ROWS)
    moms: dict[str, float] = {}
    for s in agri_syms:
        if s in p.columns:
            c = _chg(p[s], 20)
            if c is not None:
                moms[s] = c
    avg_20d = round(sum(moms.values()) / len(moms), 2) if moms else None
    ranked = sorted(moms.items(), key=lambda kv: kv[1], reverse=True)
    mom = {
        "avg_20d": avg_20d,
        "n": len(moms),
        "leaders": [(name_map.get(k, k), round(v, 1)) for k, v in ranked[:2]],
    }

    # COT 农产品拥挤度（6 品种中 |pct−50| 最大者；分位口径单源 _cot_net_stats）
    cot = _csv("cot/cot.csv")
    worst = None
    cot_rows = []
    if not cot.empty:
        for s in ("SB", "KC", "CC", "ZC", "ZS", "ZW"):
            lcol, scol = f"{s}_MM_L", f"{s}_MM_S"
            if lcol not in cot.columns or scol not in cot.columns:
                continue
            net = (cot[lcol] - cot[scol]).dropna()
            if len(net) < 52:
                continue
            val, pct, wk = _cot_net_stats(net)
            cot_rows.append(
                {
                    "symbol": s,
                    "net": round(val, 0),
                    "pct_2y": round(pct, 1),
                    "week_chg": round(wk, 0) if wk is not None else None,
                }
            )
        if cot_rows:
            w = max(cot_rows, key=lambda r: abs(r["pct_2y"] - 50))
            worst = {
                "symbol": w["symbol"],
                "name": name_map.get(_COT_TO_AGRI[w["symbol"]], w["symbol"]),
                "pct_2y": w["pct_2y"],
            }

    # 食品 CPI（宏观终端传导锚）
    infl = _csv("fred/inflation/inflation.csv")
    cpi_food: dict = {}
    if not infl.empty and "CPI_FOOD" in infl.columns:
        # YoY（同月上年）：月频序列，直接 pct_change(12)
        food = infl["CPI_FOOD"].dropna()
        if len(food) >= 13:
            yoy = (food.iloc[-1] / food.iloc[-13] - 1) * 100
            prev_yoy = (food.iloc[-2] / food.iloc[-14] - 1) * 100 if len(food) >= 14 else None
            cpi_food = {
                "value": round(float(yoy), 1),
                "chg_1m": round(float(yoy - prev_yoy), 2) if prev_yoy is not None else None,
                "as_of": str(food.index[-1].date()),
            }

    # 近 10 年历史同框：ONI 月度 × DBA 月末收盘
    history: dict | None = None
    pool = _csv("etf/pool_prices.csv")
    if not pool.empty and "DBA" in pool.columns:
        dba = pool["DBA"].dropna()
        if len(dba) > 60:
            dba_m = dba.resample("ME").last().dropna()
            oni10 = oni_s[oni_s.index >= oni_s.index[-1] - pd.DateOffset(years=10)]
            # 对齐到 ONI 月份网格（取当月最后已知价）
            aligned = dba_m.reindex(oni10.index, method="ffill")
            m = pd.DataFrame({"oni": oni10, "dba": aligned}).dropna()
            if len(m) >= 24:
                history = {
                    "dates": [str(d.date()) for d in m.index],
                    "oni": [round(float(v), 2) for v in m["oni"]],
                    "dba": [round(float(v), 2) for v in m["dba"]],
                }

    discussion = None
    f = ROOT / "data" / "macro" / "enso_discussion.json"
    if f.exists():
        try:
            discussion = json.loads(f.read_text())
        except Exception as e:
            logger.warning("读取 enso_discussion.json 失败: %s", e)

    # 前端顶部 4 张 KPI 卡
    kpis = {
        "oni": {
            "phase": _enso_phase(cur),
            "oni": round(cur, 2),
            "chg_3m": chg_3m,
            "label": label,
        },
        "momentum": mom,
        "cot": {
            "worst": worst,
            "n": len(cot_rows),
        },
        "cpi_food": cpi_food,
    }
    signals = _enso_signals(cur, chg_3m, mom, {"worst": worst}, cpi_food)
    # LLM 预留：_llm_generate("enso") 返回 dict 时直接替换 signals（同构）
    llm = _llm_generate("enso")
    if llm and isinstance(llm.get("signals"), list) and llm["signals"]:
        signals = llm["signals"]
        generator = "llm"
    else:
        generator = "rules"
    return {
        "as_of": str(oni_s.index[-1].date()),
        "kpis": kpis,
        "signals": signals,
        "generator": generator,
        "history": history,
        "discussion": discussion,
        "playbook": ENSO_PLAYBOOK,
    }


# COT 合约码 → YF 期货名（enso_block 内部映射）
_COT_TO_AGRI = {
    "SB": "Sugar",
    "KC": "Coffee",
    "CC": "Cocoa",
    "ZC": "Corn",
    "ZS": "Soybean",
    "ZW": "Wheat",
}


def _norm_series(p: pd.DataFrame, names: list[str]) -> tuple[dict, pd.DataFrame]:
    """2 年归一化走势：网格取全宽再逐列 dropna（NG 缺测日对齐 null 而非压缩，日期轴不串位）。"""
    sub = p[[c for c in names if c in p.columns]].dropna(how="all").tail(500)
    norm = {}
    for c in names:
        if c in sub.columns:
            s = sub[c].dropna()
            if len(s) > 1:
                base = float(s.iloc[0])
                norm[c] = [
                    None if pd.isna(v) else round(float(v) / base * 100 - 100, 2) for v in sub[c]
                ]
    return norm, sub


def commodities() -> dict:
    p = asset_prices()
    cols = [k for k, _ in COMMODITY_ROWS]
    agri_cols = [k for k, _ in AGRI_ROWS]
    norm, sub = _norm_series(p, cols)
    agri_norm, agri_sub = _norm_series(p, agri_cols)
    return {
        "cards": _price_rows(p, COMMODITY_ROWS),
        "agri_cards": _price_rows(p, AGRI_ROWS),
        "recent": _recent_prices(p, cols),
        "normalized": {"dates": [str(d.date()) for d in sub.index], "series": norm},
        "agri_normalized": {
            "dates": [str(d.date()) for d in agri_sub.index],
            "series": agri_norm,
        },
    }


def agriculture() -> dict:
    """农产品和气候子页：软商品/谷物期货 + 农业 ETF 行情 + 2 年走势 + ENSO 专题 + 20 日表。"""
    p = asset_prices()
    agri_cols = [k for k, _ in AGRI_ROWS]
    agri_norm, agri_sub = _norm_series(p, agri_cols)
    return {
        "cards": _price_rows(p, AGRI_ROWS),
        "etf_quotes": _price_rows(_csv("etf/pool_prices.csv"), AGRI_ETF_ROWS),
        "recent": _recent_prices(p, agri_cols),
        "normalized": {
            "dates": [str(d.date()) for d in agri_sub.index],
            "series": agri_norm,
        },
        "enso": enso_block(p),
    }


def _metals_pair_corr(p: pd.DataFrame) -> list[dict] | None:
    """6 对资产的 90 日滚动相关（日收益率）；单对数据不足返回 None 块由调用方过滤。"""
    rets = p.pct_change()
    out = []
    for name, a, b in [
        ("金×银", "Gold", "Silver"),
        ("金×美元", "Gold", "DXY"),
        ("金×标普", "Gold", "SPX"),
        ("金×比特币", "Gold", "BTC"),
        ("银×铜", "Silver", "Copper"),
    ]:
        if a not in rets or b not in rets:
            continue
        c = rets[a].rolling(90, min_periods=30).corr(rets[b]).dropna()
        if c.empty:
            continue
        out.append(
            {
                "name": name,
                "a": a,
                "b": b,
                "series": [[str(d.date()), round(float(v), 3)] for d, v in c.items()],
                "latest": round(float(c.iloc[-1]), 3),
            }
        )
    return out or None


def _metals_real_yield(p: pd.DataFrame) -> dict | None:
    """金价 vs DFII10（10Y TIPS 实际利率）：90 日相关 latest + 近一年日度散点。"""
    tips = _csv("fred/tips/tips.csv")
    if tips.empty or "DFII10" not in tips.columns or "Gold" not in p.columns:
        return None
    real = tips["DFII10"].dropna()
    if real.empty:
        return None
    # DFII10 为百分数（2.43 = 2.43%），日差分单位即百分点（pp），散点 x 轴同口径
    chg = real.diff().dropna()
    ret = p["Gold"].pct_change()
    df = pd.DataFrame({"chg": chg, "ret": ret}).dropna()
    c = df["chg"].rolling(90, min_periods=30).corr(df["ret"]).dropna()
    latest = round(float(c.iloc[-1]), 3) if not c.empty else None
    # 近一年散点（下采样到 ~120 点，前端画图够用）
    yr = df[df.index >= df.index[-1] - pd.Timedelta(days=365)]
    step = max(1, len(yr) // 120)
    pts = [
        [round(float(r.chg), 2), round(float(r.ret) * 100, 3)] for r in yr.iloc[::step].itertuples()
    ]
    return {"as_of": str(df.index[-1].date()), "latest": latest, "scatter": pts}


def _metals_gold_silver(p: pd.DataFrame) -> dict | None:
    """金银比日频近 2 年序列 + latest 相对窗口的分位（0-100）。"""
    if not {"Gold", "Silver"}.issubset(p.columns):
        return None
    s = (p["Gold"] / p["Silver"]).dropna()
    if len(s) < 60:
        return None
    cur = float(s.iloc[-1])
    return {
        "dates": [str(d.date()) for d in s.index],
        "series": [round(float(v), 1) for v in s],
        "latest": round(cur, 1),
        "pct": round(float((s <= cur).mean() * 100), 1),
    }


def _metals_cot() -> dict | None:
    """CFTC COT：GC 管理基金净多（GC_MM_L−GC_MM_S）周序列 + 近 2 年分位（同源 _cot_net_stats）。"""
    df = _csv("cot/cot.csv")
    if df.empty or not {"GC_MM_L", "GC_MM_S"}.issubset(df.columns):
        return None
    s = (df["GC_MM_L"] - df["GC_MM_S"]).dropna()
    if len(s) < 30:
        return None
    cur, pct, _wk = _cot_net_stats(s)
    return {
        "dates": [str(d.date()) for d in s.index],
        "series": [round(float(v), 0) for v in s],
        "latest": round(cur, 0),
        "pct": round(pct, 1),
    }


def _metals_etf_flow(p: pd.DataFrame) -> dict | None:
    """GLD 持仓 5 日变化与金价 5 日涨跌方向一致命中率（近 1 年）+ 两条日频序列。"""
    hold = _csv("commodities/etf_holdings.csv")
    if hold.empty or "gld_tonnes" not in hold.columns or "Gold" not in p.columns:
        return None
    h = hold["gld_tonnes"].dropna()
    gold = p["Gold"].dropna()
    if len(h) < 60 or len(gold) < 60:
        return None
    hd = h.diff(5)
    gr = gold.pct_change(5)
    df = pd.DataFrame({"h": hd, "g": gr}).dropna()
    yr = df[df.index >= df.index[-1] - pd.Timedelta(days=365)]
    hit = float((np.sign(yr["h"]) == np.sign(yr["g"])).mean() * 100) if len(yr) >= 30 else None
    # 序列对齐到近 2 年金价网格（持仓缺失日留空）
    grid = gold.index[-500:]
    return {
        "as_of": str(h.index[-1].date()),
        "hit_rate": round(hit, 1) if hit is not None else None,
        "dates": [str(d.date()) for d in grid],
        "hold_chg": [
            None if d not in hd.index or pd.isna(hd[d]) else round(float(hd[d]), 1) for d in grid
        ],
        "gold": [round(float(gold[d]), 1) for d in grid],
    }


def _metals_corr_judgement(c: dict) -> dict:
    """交叉验证段研判（规则引擎；LLM 预留——_llm_generate 返回 dict 则直接使用）。

    只消费同块各子段已算好的读数，不重复计算；阈值与前端四格标签一致：
    锚（金×实际利率 90 日相关）：< -0.3 强 / [-0.3, 0] 弱化 / > 0 失效；
    ETF 同向率：>= 60 实钱支撑 / >= 45 验证弱 / < 45 背离；
    COT 分位（近 2 年）：>= 80 拥挤 / <= 20 偏轻。
    输出 judgeCard 同构三行（结论/依据/触发），text 以 \n 分行。
    """
    ry = (c.get("real_yield") or {}).get("latest")
    gs = c.get("gold_silver") or {}
    co = c.get("cot") or {}
    hit = (c.get("etf_flow") or {}).get("hit_rate")
    pct = co.get("pct")

    # 结论：定价锚 + 实钱 + 投机仓位三要素合成一句
    if ry is None:
        anchor = "利率锚数据不足"
    elif ry > 0:
        anchor = "与实际利率脱锚（定价转由流动性/配置主导）"
    elif ry <= -0.3:
        anchor = "仍锚定实际利率"
    else:
        anchor = "与实际利率弱脱锚"
    if hit is None:
        etf_p = "ETF 验证数据不足"
    elif hit >= 60:
        etf_p = "实钱（ETF 持仓）同步跟涨"
    elif hit >= 45:
        etf_p = "实钱对涨势验证力弱"
    else:
        etf_p = "实钱与金价背离（上涨中持仓流出）"
    if pct is None:
        cot_p = "投机仓位数据不足"
    elif pct >= 80:
        cot_p = "投机仓位拥挤"
    elif pct <= 20:
        cot_p = "投机仓位偏轻"
    else:
        cot_p = "投机仓位中性"
    concl = f"金价{anchor}，{etf_p}，{cot_p}。"

    # 依据：四个读数拼一行
    parts = []
    if ry is not None:
        parts.append(f"金×实际利率 90 日相关 {ry:.2f}")
    if gs.get("latest") is not None:
        parts.append(f"金银比 {gs['latest']:.0f}（近 2 年分位 {gs['pct']:.0f}%）")
    if co.get("latest") is not None:
        parts.append(f"COT 净多 {co['latest']:,.0f} 手（分位 {pct:.0f}%）")
    if hit is not None:
        parts.append(f"GLD 持仓 5 日同向率 {hit:.0f}%")
    basis = "；".join(parts) + "。" if parts else "读数不足。"

    # 触发：按优先级取第一个命中，否则给观察项
    spx = next(
        (x["latest"] for x in (c.get("corr_pairs") or []) if x["name"] == "金×标普"),
        None,
    )
    if hit is not None and hit < 45:
        trig = "GLD 同向率跌破 45%，涨势缺实钱支撑——背离持续一周以上视为减仓信号。"
    elif pct is not None and pct >= 80:
        trig = "COT 分位 ≥80%，拥挤多头下负面消息易触发多平踩踏，警惕快速回撤。"
    elif ry is not None and ry > 0 and spx is not None and spx > 0.3:
        trig = "利率锚与金股负相关同时失效，金价随流动性波动，Fed 转向是主要下行触发。"
    elif gs.get("pct") is not None and gs["pct"] >= 80:
        trig = "金银比处高位，避险/衰退定价主导——银跑赢金（比值回落）常标志避险退潮。"
    elif pct is not None and pct <= 20:
        trig = "投机仓位偏轻：空头回补是潜在上行动力，拥挤风险暂低。"
    else:
        trig = "观察项：COT 分位破 80%（拥挤）或 GLD 同向率破 45%（背离）作为转弱触发。"

    text = "\n".join([concl, basis, trig])
    return {"generator": "rules", "title": "交叉验证研判", "text": text}


def _metals_correlation_block() -> dict | None:
    """贵金属页「交叉验证 / 相关性分析」块（只读 CSV 派生，不写盘）。

    任何子段数据缺失返回 None 不阻断（参考 etf_holdings 的既有模式）。
    口径：90 日滚动 Pearson（日收益率，min_periods=30）；DFII10 用日差分（bp）。
    """
    p = asset_prices()
    if p.empty:
        return None
    out: dict = {
        "corr_pairs": _metals_pair_corr(p),
        "real_yield": _metals_real_yield(p),
        "gold_silver": _metals_gold_silver(p),
        "cot": _metals_cot(),
        "etf_flow": _metals_etf_flow(p),
    }
    out["judgement"] = _metals_corr_judgement(out)
    return out


def metals() -> dict:
    """贵金属子页：价格上下文（期货主力 + ETF 行情对象）+ 全部资金流/持仓块。

    期货主力连续（GC/SI）给价格锚，ETF（GLD/SLV）给可交易口径；
    ETF 持仓与 WGC 全球资金流自 commodities 迁入（数据源独立，None 不阻断）。
    """
    p = asset_prices()
    return {
        "cards": _price_rows(p, METALS_FUTURES_ROWS),
        "etf_quotes": _price_rows(_csv("etf/pool_prices.csv"), PRECIOUS_ETF_ROWS),
        "recent": _recent_prices(p, [k for k, _ in METALS_FUTURES_ROWS]),
        "etf_holdings": _etf_holdings_block(),  # None 不阻断（独立数据源）
        "wgc_flows": _wgc_flows_block(),  # None 不阻断（登录会话数据源）
        "wgc_holdings": _wgc_holdings_block(),
        "wgc_fund_flows": _wgc_fund_flows_block(),
        "correlation": _metals_correlation_block(),  # None 不阻断（本地派生块）
    }


def _reg_beta(nl: pd.Series, px: pd.Series, days: int = 90) -> tuple[float | None, float | None]:
    """days 个日历日窗口回归 NL 与资产日收益率（beta, r2）；NL 为百万美元口径。

    NL 观测是周频 WALCL + 日频 TGA/RRP 的混合网格，直接数观测行会让窗口虚增
    （90 观测 ≈ 126 日历日），先铺到日历日网格（NL ffill）再对齐资产报价。
    """
    grid = pd.date_range(nl.index[-1] - pd.Timedelta(days=days), nl.index[-1])
    r = pd.DataFrame({"NL": nl.reindex(grid).ffill(), "PX": px.reindex(grid)}).dropna()
    rets = r.pct_change().dropna()
    if len(rets) < 50:
        return None, None
    x = rets["NL"].values
    y = rets["PX"].values
    if np.std(x) > 0 and np.std(y) > 0:
        beta = float(np.cov(x, y)[0, 1] / np.var(x))
        r2 = float(np.corrcoef(x, y)[0, 1] ** 2)
        return beta, r2
    return None, None


def _funding_diff_series() -> list[dict]:
    """逐日 ETH−BTC 永续 funding 年化差（pp），取自 crypto_derivatives 快照历史。

    funding_annual 源为十进制小数（0.05 = 5%），此处统一 ×100 成 %。
    """
    out: list[dict] = []
    for f in sorted((ROOT / "data" / "crypto_derivatives").glob("20*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        perp = j.get("perp") or {}
        b = (perp.get("BTC") or {}).get("funding_annual")
        e = (perp.get("ETH") or {}).get("funding_annual")
        if b is None or e is None:
            continue
        out.append(
            {
                "date": f"{f.stem[:4]}-{f.stem[4:6]}-{f.stem[6:]}",
                "btc": round(float(b) * 100, 2),
                "eth": round(float(e) * 100, 2),
                "diff": round((float(e) - float(b)) * 100, 2),
            }
        )
    return out


def _pcr_diff_series() -> list[dict]:
    """逐日 ETH−BTC 期权 PCR 差（全市场口径），取自 crypto_derivatives 快照历史。

    ETH PCR 相对 BTC 抬升 = 期权市场对 ETH 的保护需求相对上升。
    """
    out: list[dict] = []
    for f in sorted((ROOT / "data" / "crypto_derivatives").glob("20*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        b = (j.get("options_BTC") or {}).get("pcr")
        e = (j.get("options_ETH") or {}).get("pcr")
        if b is None or e is None:
            continue
        out.append(
            {
                "date": f"{f.stem[:4]}-{f.stem[4:6]}-{f.stem[6:]}",
                "btc": round(float(b), 3),
                "eth": round(float(e), 3),
                "diff": round(float(e) - float(b), 3),
            }
        )
    return out


def _ratio_corr(p: pd.DataFrame) -> dict:
    """BTC-ETH 30 日滚动相关性（日收益率，window=30/min_periods=10 对齐 cross_asset）。

    correlation.csv 只存最新矩阵快照（覆盖写、无历史），当前值与 30 日前对比
    同源自 asset_prices 计算（BTC/ETH 为 7×24 日频，30 观测 = 30 日历日）。
    判读：相关性处于自身近 1 年高位（分位 ≥ 90）+ 价比横盘 = 无轮动；
    相关性回落 + 价比动量 = 轮动确认。
    """
    if not {"BTC", "ETH"}.issubset(p.columns):
        return {"available": False}
    rets = p[["BTC", "ETH"]].pct_change()
    c = rets["BTC"].rolling(30, min_periods=10).corr(rets["ETH"]).dropna()
    if len(c) < 2:
        return {"available": False}
    cur = float(c.iloc[-1])
    past = c[c.index <= c.index[-1] - pd.Timedelta(days=30)]
    prev = float(past.iloc[-1]) if len(past) else None
    chg = round(cur - prev, 2) if prev is not None else None
    # 高位判定走滚动分位（近 1y，与 LAYER1 KPI / 价比同口径的 _window_1y + _rank_pct）。
    # 绝对阈值 0.8 已失效：BTC/ETH 相关性 2024 起整体抬到 0.77–0.96，近 1y 命中率
    # 98.6%（2026-10-02 实测）——「高位」不再区分任何东西，而当前 0.92 其实只在其
    # 自身近 1y 的第 64 百分位。历史不足 30 观测时退回绝对值 0.8。
    # 变化量阈值 ±0.05 保留：|Δ30d|>0.05 近 1y 命中率 29%，仍有区分力。
    win = _window_1y(c)
    pctile, _ = _rank_pct(win, cur)
    high = (pctile >= 90) if pctile is not None else cur > 0.8
    if high and (chg is None or chg > -0.05):
        verdict = "相关性高位同涨同跌：无轮动基础"
    elif chg is not None and chg <= -0.05:
        verdict = "相关性回落：BTC/ETH 脱钩中，价比动量有效时即轮动确认"
    elif chg is not None and chg >= 0.05:
        verdict = "相关性抬升：重新同向，轮动信号减弱"
    else:
        verdict = "相关性中位平稳：轮动证据不足"
    return {
        "available": True,
        "as_of": str(c.index[-1].date()),
        "cur": round(cur, 2),
        "prev": round(prev, 2) if prev is not None else None,
        "chg_30d": chg,
        "pctile_1y": pctile,
        "pct_label": _pct_label(len(win), pctile),
        "verdict": verdict,
    }


def _ratio_nl_beta(r: pd.Series) -> dict:
    """价比日收益率 × NL 20 日脉冲：回归 β + 滞后 0/10/20 日相关性（找主导滞后）。

    ETH 是高 β 资产：NL 扩张先推 BTC、后外溢 ETH，价比（BTC/ETH）对 NL 脉冲的
    响应若在正滞后上负相关最强（价比滞后触底）= 外溢确认。
    网格口径同 _reg_beta（日历日 + NL ffill）；β 单位：NL 20 日脉冲每 +$1T
    对应的价比日收益率（%）。NL 序列构造与 crypto() 流动性块同口径。
    """
    liq = _csv("fred/liquidity/liquidity.csv")
    if not {"WALCL", "RRPONTSYD", "WTREGEN"}.issubset(liq.columns):
        return {"available": False}
    wide = pd.DataFrame(index=liq.index)
    for c in ("WALCL", "WTREGEN"):
        wide[c] = liq[c].ffill()
    nl = (wide["WALCL"] - liq["RRPONTSYD"] * 1000 - wide["WTREGEN"]).dropna()  # M USD
    if len(nl) < 130:  # 90 日回归窗口 + 20 日脉冲 + 20 日滞后的最小覆盖
        return {"available": False}
    end = nl.index[-1]
    grid = pd.date_range(end - pd.Timedelta(days=179), end)
    df = pd.DataFrame(
        {
            "ret": r.reindex(grid).pct_change(),
            "chg": nl.reindex(grid).ffill().diff(20) / 1e6,  # T USD / 20 日
        }
    ).dropna()
    if len(df) < 50 or df["chg"].std() == 0 or df["ret"].std() == 0:
        return {"available": False}
    beta = float(np.cov(df["ret"], df["chg"])[0, 1] / np.var(df["chg"]))
    r2 = float(np.corrcoef(df["ret"], df["chg"])[0, 1] ** 2)
    lags: dict[int, float | None] = {}
    for lag in (0, 10, 20):
        pair = pd.DataFrame({"ret": df["ret"], "x": df["chg"].shift(lag)}).dropna()
        lags[lag] = (
            round(float(pair["ret"].corr(pair["x"])), 2)
            if len(pair) >= 50 and pair["x"].std() > 0
            else None
        )
    valid = {k: v for k, v in lags.items() if v is not None}
    if not valid:
        return {"available": False}
    dom = max(valid, key=lambda k: abs(valid[k]))
    if dom > 0 and valid[dom] < 0:
        verdict = f"NL 脉冲领先价比约 {dom} 日（负相关最强）：扩张先 BTC 后 ETH，外溢确认"
    elif dom == 0:
        verdict = "主导滞后为 0：价比对 NL 脉冲同步响应，无外溢时滞"
    else:
        verdict = f"主导滞后 {dom} 日但为正相关：NL 扩张期 BTC 先强，非典型外溢形态"
    return {
        "available": True,
        "as_of": str(end.date()),
        "beta": round(beta * 100, 2),  # % 日收益率 / +$1T NL 脉冲
        "r2": round(r2, 2),
        "lags": {str(k): v for k, v in lags.items()},
        "dominant_lag": dom,
        "verdict": verdict,
    }


def _pm_implied(p: pd.DataFrame) -> dict:
    """Polymarket 年终对赌阶梯 → P≈50% 隐含年终价位 → 隐含涨幅比（ETH/BTC）。

    取「What price will BTC/ETH hit in <year>?」事件的上行阶梯（reach $X）市场，
    概率随价位递减，相邻两档跨过 50% 处线性插值（复用 polymarket_analysis
    .crossing_series，合成单日 hist 取最新值）。整条阶梯都在 50% 同侧（市场
    没给对赌档）时该腿留 None——宁缺不造假锚点。现货锚 = asset_prices 最新收盘。
    """
    from src.polymarket_analysis import (
        active_markets,
        crossing_series,
        hit_strike,
        snapshot,
    )

    snap = snapshot()
    if not snap:
        return {"available": False}
    as_of = str(snap.get("as_of") or "")[:10]
    legs: dict[str, dict] = {}
    for sym, rx in (
        ("BTC", r"What price will Bitcoin hit in \d{4}\?"),
        ("ETH", r"What price will Ethereum hit in \d{4}\?"),
    ):
        leg: dict = {}
        if sym in p.columns:
            s = p[sym].dropna()
            if len(s):
                leg["spot"] = round(float(s.iloc[-1]), 2)
        ev = next(
            (e for e in snap.get("events") or [] if re.fullmatch(rx, e.get("title") or "")),
            None,
        )
        if ev is not None:
            mkts = []
            for m in active_markets(ev, as_of):
                q = (m.get("question") or "").lower()
                if "reach" not in q or m.get("prob_yes") is None:
                    continue
                st = hit_strike(m.get("question") or "")
                if st is not None:
                    mkts.append({"id": str(m["id"]), "strike": st, "prob": float(m["prob_yes"])})
            hist = {m["id"]: [{"date": as_of, "value": m["prob"]}] for m in mkts}
            pts = crossing_series(mkts, hist, rising=False)
            if pts:
                leg["implied"] = round(pts[-1]["value"])
                if leg.get("spot"):
                    leg["up_pct"] = round((leg["implied"] / leg["spot"] - 1) * 100, 1)
        legs[sym] = leg
    b, e = legs["BTC"], legs["ETH"]
    if b.get("implied") is None and e.get("implied") is None:
        return {"available": False, "as_of": as_of}
    ratio = None
    if b.get("up_pct") is not None and e.get("up_pct") is not None and b["up_pct"] > 0:
        ratio = round(e["up_pct"] / b["up_pct"], 2)
    if ratio is not None and ratio > 1.2:
        verdict = "Polymarket 押注 ETH 隐含涨幅显著大于 BTC：市场在定价山寨季"
    elif ratio is not None and ratio < 0.8:
        verdict = "Polymarket 押注 BTC 隐含涨幅更大：资金预期偏向避险集中"
    elif ratio is not None:
        verdict = "两者隐含涨幅接近：市场对轮动无显著定价"
    else:
        missing = "ETH" if e.get("implied") is None else "BTC"
        verdict = f"{missing} 上行阶梯整体概率未跨 50%（无对赌档），缺腿不报价"
    return {
        "available": True,
        "as_of": as_of,
        "btc": b,
        "eth": e,
        "ratio": ratio,
        "verdict": verdict,
    }


def _btcd_block() -> dict:
    """BTC Dominance 卡（契约驱动：data/btc_dominance/btc_dominance.csv）。

    列：btc_dominance / eth_dominance（百分数）。BTCD 下行 + 价比上行 = 轮动扩散
    确认（山寨季强信号）；BTCD 上行 = 避险集中。文件未落盘（fetcher 未上线）
    → available False，前端显示 README 式空状态。
    """
    df = _csv("btc_dominance/btc_dominance.csv")
    if df.empty or "btc_dominance" not in df.columns:
        return {"available": False}
    s = df["btc_dominance"].dropna()
    if s.empty:
        return {"available": False}
    cur = float(s.iloc[-1])
    past = s[s.index <= s.index[-1] - pd.Timedelta(days=30)]
    chg30 = round(cur - float(past.iloc[-1]), 2) if len(past) else None
    ethd = None
    if "eth_dominance" in df.columns:
        e = df["eth_dominance"].dropna()
        ethd = round(float(e.iloc[-1]), 2) if len(e) else None
    # ponytail: 固定 ±0.5pp 阈值；历史满 6m 后改滚动分位
    if chg30 is None:
        verdict = "BTCD 30 日变化待历史积累（快照未满 30 天）"
    elif chg30 < -0.5:
        verdict = "BTCD 下行：资金自 BTC 向外扩散，轮动确认（山寨季强信号）"
    elif chg30 is not None and chg30 > 0.5:
        verdict = "BTCD 上行：避险集中 BTC，山寨承压"
    else:
        verdict = "BTCD 横盘：无显著扩散/集中"
    return {
        "available": True,
        "date": str(s.index[-1].date()),
        "btcd": round(cur, 2),
        "ethd": ethd,
        "chg_30d": chg30,
        "verdict": verdict,
    }


def _etf_flow_ratio() -> dict:
    """ETH/BTC 现货 ETF 5 日净流入比（Farside 双表同构，M USD）。

    ETH 腿为契约新源（data/etf_flows_eth/etf_flows_eth.csv），缺失 → available
    False（前端 README 式空状态指向 ./bin/fetch_etf_flows_eth）；BTC 腿缺而
    ETH 腿在则降级为单边展示。流量比与价比共振 = 强确认。
    """
    eth = _csv("etf_flows_eth/etf_flows_eth.csv")
    btc = _csv("etf_flows/etf_flows.csv")

    def _sum5(df: pd.DataFrame) -> float | None:
        if df.empty or "Total" not in df.columns:
            return None
        s = df["Total"].dropna().tail(5)
        return round(float(s.sum()), 1) if len(s) else None

    e5, b5 = _sum5(eth), _sum5(btc)
    if e5 is None:
        return {"available": False}
    date = None
    if "Total" in eth.columns:
        t = eth["Total"].dropna()
        date = str(t.index[-1].date()) if len(t) else None
    # 流量比只在 BTC 净流入为正时有意义（分母 ≤0 时方向信息在 verdict 里直说）
    ratio = round(e5 / b5, 2) if b5 and b5 > 0 else None
    if e5 > 0 and (b5 is None or b5 <= 0):
        verdict = "ETH 净流入而 BTC 无净流入：资金强分化偏向 ETH"
    elif ratio is not None and ratio > 1:
        verdict = "ETH 5 日净流入强于 BTC：流量与价比共振，强确认"
    elif ratio is not None:
        verdict = "BTC 5 日净流入强于 ETH：流量未确认轮动"
    elif e5 <= 0 and (b5 or 0) > 0:
        verdict = "ETH 净流出 / BTC 净流入：流量方向与轮动背离"
    else:
        verdict = "双双净流出：流量层无轮动证据"
    return {
        "available": True,
        "date": date,
        "eth_5d_musd": e5,
        "btc_5d_musd": b5,
        "ratio": ratio,
        "verdict": verdict,
    }


def _cross_summary(cross: dict, funding: dict | None) -> str:
    """交叉验证综合判定（一句话）：funding 差 / PCR 差 / 相关性 / BTCD / ETF 流量
    五项逐项给证据，缺项跳过不崩；可用数写进括号（降级可见）。
    """
    frags: list[str] = []
    n = 0
    if funding:
        n += 1
        d7 = funding.get("diff_chg_7d")
        frags.append(
            "funding 差走阔（杠杆推动，脆弱）"
            if d7 is not None and d7 > 2
            else "funding 差平稳（现货驱动）"
        )
    pcr = cross.get("pcr") or {}
    if pcr.get("available"):
        n += 1
        c7 = pcr.get("diff_chg_7d")
        if c7 is not None and c7 > 0.05:
            frags.append("PCR 差抬升（ETH 保护需求上升）")
        elif c7 is not None and c7 < -0.05:
            frags.append("PCR 差回落（追涨心态占优）")
        else:
            frags.append("PCR 差平稳")
    corr = cross.get("corr") or {}
    if corr.get("available"):
        n += 1
        chg = corr.get("chg_30d")
        if corr.get("cur", 0) > 0.8 and (chg is None or chg > -0.05):
            frags.append("相关性高位（无轮动基础）")
        elif chg is not None and chg <= -0.05:
            frags.append("相关性回落（轮动确认）")
        else:
            frags.append("相关性中位平稳")
    btcd = cross.get("btcd") or {}
    if btcd.get("available"):
        n += 1
        c = btcd.get("chg_30d")
        if c is None:
            frags.append("BTCD 已监测（历史不足）")
        elif c < -0.5:
            frags.append("BTCD 下行（扩散确认）")
        elif c is not None and c > 0.5:
            frags.append("BTCD 上行（避险集中）")
        else:
            frags.append("BTCD 横盘")
    etf = cross.get("etf_flow") or {}
    if etf.get("available"):
        n += 1
        r = etf.get("ratio")
        e5 = etf.get("eth_5d_musd") or 0
        b5 = etf.get("btc_5d_musd") or 0
        if (r is not None and r > 1) or (r is None and e5 > 0 and b5 <= 0):
            frags.append("ETF 流量偏 ETH（共振确认）")
        else:
            frags.append("ETF 流量偏 BTC")
    if not frags:
        return ""
    return "；".join(frags) + f"。（{n}/5 项交叉指标可用）"


def _ratio_cross(p: pd.DataFrame, r: pd.Series, funding: dict | None) -> dict:
    """价比交叉验证层（crypto 页价比面板「交叉验证」子区数据源）。

    六项：PCR 差（B2）/ BTC-ETH 30d 相关性（B3）/ 价比×NL 脉冲（B4）/
    Polymarket 隐含涨幅比（C3）/ BTC Dominance（C1，契约）/ ETH-BTC ETF 流量比
    （C2，契约）。逐项降级：任一源缺失只影响该项，summary 跳过缺项不崩。
    """
    cross: dict = {}
    try:
        series = _pcr_diff_series()
        pcr: dict = {"available": False}
        if series:
            pcr = dict(series[-1])
            pcr["available"] = True
            cutoff = datetime.strptime(pcr["date"], "%Y-%m-%d") - timedelta(days=7)
            past = [s for s in series if datetime.strptime(s["date"], "%Y-%m-%d") <= cutoff]
            chg7 = round(pcr["diff"] - past[-1]["diff"], 3) if past else None
            pcr["diff_chg_7d"] = chg7
            if chg7 is not None and chg7 > 0.05:
                pcr["verdict"] = "ETH PCR 相对抬升：期权市场对 ETH 保护需求相对上升"
            elif chg7 is not None and chg7 < -0.05:
                pcr["verdict"] = "ETH PCR 相对回落：保护需求下降，追涨心态占优"
            else:
                pcr["verdict"] = "PCR 差平稳：期权市场无显著偏向"
        cross["pcr"] = pcr
        cross["corr"] = _ratio_corr(p)
        cross["nl_beta"] = _ratio_nl_beta(r)
        cross["pm"] = _pm_implied(p)
        cross["btcd"] = _btcd_block()
        cross["etf_flow"] = _etf_flow_ratio()
        cross["summary"] = _cross_summary(cross, funding)
    except Exception as e:  # 交叉层是增强信息，异常不拖垮价比主块
        logger.warning("价比交叉验证计算失败: %s", e)
    return cross


def _ratio_block(p: pd.DataFrame) -> dict | None:
    """BTC/ETH 价比分析块（crypto 页「价比」面板数据源）。

    价比 = BTC/ETH（市场通行报价口径，如 31.19）；指标全部算在价比序列上。
    前端图改画 ETH/BTC 倒数轴（上行 = ETH 强，符合山寨季直觉），指标卡仍报价比口径。
    动量符号 = 价比方向：下行（负）= ETH 跑赢 = 风险偏好外移；上行 = 避险回流 BTC。
    """
    if not {"BTC", "ETH"}.issubset(p.columns):
        return None
    r = (p["BTC"] / p["ETH"]).replace([np.inf, -np.inf], np.nan).dropna()
    if len(r) < 60:  # MA50 + RSI(14) 的起步样本
        return None
    cur = float(r.iloc[-1])
    ma20 = r.rolling(20).mean()
    ma50 = r.rolling(50).mean()
    # 1 年窗口 z-score + 百分位（与 LAYER1 KPI 卡同口径：_window_1y + _rank_pct）
    win = _window_1y(r)
    z = None
    if len(win) >= 30 and float(win.std()) > 0:
        z = round(float((cur - win.mean()) / win.std()), 2)
    pctile, _ = _rank_pct(win, cur)
    # RSI(14) on 价比（pandas_ta Wilder 口径，与 indicators.add_rsi 一致）
    import pandas_ta_classic as ta

    rsi_s = ta.rsi(r, length=14)
    rsi14 = (
        round(float(rsi_s.iloc[-1]), 1)
        if rsi_s is not None and len(rsi_s) and pd.notna(rsi_s.iloc[-1])
        else None
    )
    mom7 = _chg(r, 7)
    mom30 = _chg(r, 30)
    bias20 = (cur / float(ma20.iloc[-1]) - 1) * 100 if pd.notna(ma20.iloc[-1]) else None
    bias50 = (cur / float(ma50.iloc[-1]) - 1) * 100 if pd.notna(ma50.iloc[-1]) else None

    # funding 差（ETH − BTC 年化，pp）+ 7 日变化（日频快照历史）
    fseries = _funding_diff_series()
    funding = None
    if fseries:
        funding = dict(fseries[-1])
        cutoff = datetime.strptime(funding["date"], "%Y-%m-%d") - timedelta(days=7)
        past = [s for s in fseries if datetime.strptime(s["date"], "%Y-%m-%d") <= cutoff]
        funding["diff_chg_7d"] = round(funding["diff"] - past[-1]["diff"], 2) if past else None

    # 交叉验证层：PCR 差 / 相关性 / NL 脉冲 / Polymarket 隐含涨幅比 / BTCD / ETF 流量比
    cross = _ratio_cross(p, r, funding)

    # 轮动质量判定：价比动量方向 × funding 差变化。
    # ponytail: 固定阈值（动量 ±1% 横盘带、funding 差 7d ±2pp）；快照满 90d 后改滚动分位
    rotation = None
    if mom30 is not None:
        d7 = funding.get("diff_chg_7d") if funding else None
        if mom30 < -1:
            if d7 is not None and d7 > 2:
                rotation = {
                    "quality": "杠杆推动",
                    "warn": True,
                    "text": "ETH 跑赢且 funding 差走阔：杠杆推动的轮动，脆弱易反转。",
                }
            else:
                rotation = {
                    "quality": "现货驱动",
                    "warn": False,
                    "text": "ETH 跑赢但 funding 差平稳：无人杠杆追多，现货驱动更健康。",
                }
        elif mom30 > 1:
            rotation = {
                "quality": "回流 BTC",
                "warn": False,
                "text": "价比上行（BTC 跑赢）：加密内部避险回流 BTC，回调期典型特征。",
            }
        else:
            rotation = {
                "quality": "无轮动",
                "warn": False,
                "text": "价比横盘：BTC/ETH 无显著相对强弱，暂不判轮动。",
            }
    if rotation is not None and cross.get("summary"):
        # 综合判定：轮动质量（动量×funding）+ 交叉验证五项证据一句话
        rotation["cross_summary"] = cross["summary"]

    # 规则引擎叙事（LLM 预留：同构 dict 可直接覆盖）
    parts: list[str] = []
    if mom30 is not None:
        if mom30 < -1:
            parts.append(
                f"价比 30 日动量 {mom30:+.1f}%（ETH 跑赢 BTC）：风险偏好自 BTC 外移，"
                "牛市中后段特征；动量持续走低是山寨季信号。"
            )
        elif mom30 > 1:
            parts.append(f"价比 30 日动量 {mom30:+.1f}%（BTC 跑赢）：避险回流 BTC，回调期典型。")
        else:
            parts.append(f"价比 30 日动量 {mom30:+.1f}%，横盘无明确轮动。")
    if z is not None and pctile is not None:
        parts.append(f"价比 {cur:.2f}，近 1 年 z-score {z:+.2f}（第 {pctile:g} 百分位）。")
    if rsi14 is not None:
        if rsi14 <= 30:
            parts.append(f"价比 RSI(14) {rsi14:.0f} 超卖，ETH 相对动能超跌。")
        elif rsi14 >= 70:
            parts.append(f"价比 RSI(14) {rsi14:.0f} 超买，BTC 相对动能超买。")
    if rotation:
        parts.append(rotation["text"])
    if cross.get("summary"):
        parts.append(f"交叉验证：{cross['summary']}")

    # 图表序列：近 1 年（7×24 标的 365 行 ≈ 1 日历年）
    tail = r.tail(365)

    def _rnd(s: pd.Series) -> list:
        return [round(float(v), 2) if pd.notna(v) else None for v in s]

    return {
        "as_of": str(r.index[-1].date()),
        "last": round(cur, 2),
        "ma20": round(float(ma20.iloc[-1]), 2) if pd.notna(ma20.iloc[-1]) else None,
        "ma50": round(float(ma50.iloc[-1]), 2) if pd.notna(ma50.iloc[-1]) else None,
        "bias_ma20": round(bias20, 2) if bias20 is not None else None,
        "bias_ma50": round(bias50, 2) if bias50 is not None else None,
        "z_1y": z,
        "pctile_1y": pctile,
        "pct_label": _pct_label(len(win), pctile),
        "rsi14": rsi14,
        "mom_7d": round(mom7, 2) if mom7 is not None else None,
        "mom_30d": round(mom30, 2) if mom30 is not None else None,
        "funding": funding,
        "rotation": rotation,
        "cross": cross,
        "narrative": " ".join(parts) or None,
        "dates": [str(d.date()) for d in tail.index],
        "series": _rnd(tail),
        "ma20_series": _rnd(ma20.reindex(tail.index)),
        "ma50_series": _rnd(ma50.reindex(tail.index)),
    }


def crypto() -> dict:
    """加密货币页：BTC/ETH 卡片 + 净流动性溢出 + 价比面板。

    口径：NL = WALCL − TGA − RRP（市场通行标准口径）。注意 timsun /assets/crypto
    用的是剔除外国官方回购池的调整口径（≈准备金+流通货币），其 Fed 腿会比本页
    低 ~0.38T，两边数值不可直接对照。窗口一律按日历日：pulse_20d 为 20 日历日
    绝对变化（B）、divergence 双腿同为 30 日历日、beta 为 90 日历日回归。
    """
    p = asset_prices()
    out = {
        "cards": _price_rows(p, CRYPTO_ROWS),
        "recent": _recent_prices(p, [k for k, _ in CRYPTO_ROWS]),
    }
    # BTC/ETH 价比分析块（指标层 + funding 差交叉 + 规则引擎叙事）
    out["ratio"] = _ratio_block(p)
    # 净流动性溢出
    liq = _csv("fred/liquidity/liquidity.csv")
    btc = p["BTC"].dropna() if "BTC" in p.columns else pd.Series(dtype=float)
    out["liquidity"] = {}
    if {"WALCL", "RRPONTSYD", "WTREGEN"}.issubset(liq.columns):
        wide = pd.DataFrame(index=liq.index)
        for c in ("WALCL", "WTREGEN"):
            wide[c] = liq[c].ffill()
        wide["RRP"] = liq["RRPONTSYD"]
        wide["NL"] = wide["WALCL"] - wide["RRP"] * 1000 - wide["WTREGEN"]
        nl = wide["NL"].dropna()  # 百万美元
        # 90 日回归（Beta / R²；SPX 同样口径用于 β 对比）
        # 180 日历日网格（timsun 同款：日网格含周末，NL ffill 成连续线；
        # 而非 180 个交易日——否则窗口跨度变 260+ 天、形状错位）。
        # 脉冲/背离/回归的窗口也一律按日历日在此网格上取：NL 观测是周频
        # WALCL + 日频 TGA/RRP 的混合网格，直接数观测行会虚增窗口（20 观测
        # ≈ 28 日历日），且与 BTC 的日频报价对不齐。
        end = nl.index[-1]
        grid = pd.date_range(end - pd.Timedelta(days=179), end)
        nld = nl.reindex(grid).ffill().dropna()
        btc_al = btc.reindex(nld.index)
        # 90 日历日回归（Beta / R²；SPX 同样口径用于 β 对比）
        beta, r2 = _reg_beta(nl, btc)
        spx = p["SPX"].dropna() if "SPX" in p.columns else pd.Series(dtype=float)
        spx_beta, _ = _reg_beta(nl, spx)
        # 20 日脉冲：日历日绝对变化（B）
        pulse = (float(nld.iloc[-1]) - float(nld.iloc[-21])) / 1000 if len(nld) >= 21 else None
        # 30 日背离：NL 与 BTC 双腿同为 30 日历日。
        # 判定带幅度豁免，对齐行业标准：netliquidity.org 认为只有 ≥$100B
        # 的变动才实质改变市场条件（"moves of $100B or more"）；其 BTC 腿
        # 背离定义也用「BTC 持稳」而非单看符号，故配 5% 豁免。低于阈值
        # 归「无明显背离」，避免 FRED 修订级噪声让警告闪现。
        div = None
        if len(nld) >= 31 and pd.notna(btc_al.iloc[-31]) and pd.notna(btc_al.iloc[-1]):
            nl_chg = round((float(nld.iloc[-1]) - float(nld.iloc[-31])) / 1e6, 2)
            btc_chg = round((float(btc_al.iloc[-1]) / float(btc_al.iloc[-31]) - 1) * 100, 1)
            if abs(nl_chg) >= 0.1 and abs(btc_chg) >= 5:
                if nl_chg < 0 < btc_chg:
                    verdict = "净流动性收缩而 BTC 上涨，注意回撤风险"
                elif nl_chg > 0 > btc_chg:
                    verdict = "BTC 回调但流动性扩张，下跌或为技术性"
                else:
                    verdict = "净流动性与 BTC 同向"
            else:
                verdict = "流动性与 BTC 同向，无明显背离"
            div = {
                "nl": nl_chg,
                "btc": btc_chg,
                "verdict": verdict,
                "warn": "回撤风险" in verdict or "技术性" in verdict,
            }
        # 交易含义（规则引擎；LLM 预留接 _llm_generate 后替换）
        parts: list[str] = []
        # R² 门控：回归无线性关系时不下「敏感度 X 倍」的结论（纯噪声）
        if beta is not None and spx_beta and (r2 or 0) >= 0.15:
            parts.append(f"BTC 对美元流动性变化的敏感度约是标普的 {beta / spx_beta:.1f} 倍。")
        if pulse is not None:
            if pulse < 0:
                parts.append(f"当前脉冲为负（{round(pulse):.0f}B），期间不新增仓位（规则设定）。")
            else:
                parts.append(f"当前脉冲为正（+{round(pulse):.0f}B），加密流动性顺风延续。")
        if div and "回撤风险" in div.get("verdict", ""):
            parts.append("净流动性收缩但 BTC 上涨，警惕回撤风险。")
        out["liquidity"] = {
            "net": round(float(nl.iloc[-1]) / 1e6, 2),  # T
            "fed": round(float(wide["WALCL"].dropna().iloc[-1]) / 1e6, 2),  # T
            "tga": round(float(wide["WTREGEN"].dropna().iloc[-1]) / 1000, 1),  # B
            "rrp": round(float(wide["RRP"].dropna().iloc[-1]), 2),  # B（FRED 已是 B）
            "pulse_20d": round(pulse) if pulse is not None else None,
            "pulse_state": "收缩"
            if pulse is not None and pulse < 0
            else ("扩张" if pulse is not None else None),
            "beta": round(beta, 2) if beta is not None else None,
            "r2": round(r2, 2) if r2 is not None else None,
            "spx_beta": round(spx_beta, 2) if spx_beta is not None else None,
            "divergence": div,
            "trading": " ".join(parts) or None,
            "nl_series": [round(float(v) / 1e6, 2) for v in nld],
            "nl_dates": [str(d.date()) for d in nld.index],
            "btc_series": [round(float(v), 0) if pd.notna(v) else None for v in btc_al],
            "btc_dates": [str(d.date()) for d in nld.index],
        }
    return out


# ── etfs 子页 ────────────────────────────────────────────────────────────────


def etfs() -> dict:
    pool = _csv("etf/pool_prices.csv")

    out: dict = {"pool": [], "universe": None, "note": "", "as_of": ""}
    if not pool.empty:
        out["as_of"] = str(pool.index[-1].date())
        for ticker, (name, cat) in ETF_POOL.items():
            if ticker not in pool.columns:
                continue
            s = pool[ticker].dropna()
            if len(s) < 25:
                continue
            w1, m1, m3 = _chg(s, 7), _chg(s, 30), _chg(s, 90)
            vol = None
            rets = s.pct_change().dropna().tail(20)
            if len(rets) >= 15:
                vol = float(rets.std() * np.sqrt(252) * 100)
            dd = None
            if len(s) >= 63:
                hi3 = s.tail(63).max()
                dd = (float(s.iloc[-1]) / float(hi3) - 1) * 100
            trend = (
                "趋势向上"
                if m1 is not None and m3 is not None and m1 > 0 and m3 > 0
                else (
                    "趋势向下"
                    if m1 is not None and m3 is not None and m1 < 0 and m3 < 0
                    else "趋势分化"
                )
            )
            out["pool"].append(
                {
                    "ticker": ticker,
                    "name": name,
                    "category": cat,
                    "last": round(float(s.iloc[-1]), 2),
                    "w1": round(w1, 2) if w1 is not None else None,
                    "m1": round(m1, 2) if m1 is not None else None,
                    "m3": round(m3, 2) if m3 is not None else None,
                    "vol20d": round(vol, 1) if vol is not None else None,
                    "dd3m": round(dd, 2) if dd is not None else None,
                    "trend": trend,
                }
            )
    uni = _read("etf/universe.csv")
    if not uni.empty:
        cat_counts = uni["category"].value_counts().to_dict()
        out["universe"] = {
            "total": int(len(uni)),
            "categories": {k: int(v) for k, v in cat_counts.items()},
        }
    return out


# ── analytics（期权/加密衍生品页公共入口） ───────────────────────────────────


def options_board() -> dict | None:
    """读取最新期权结构快照，附加每标的规则引擎结构解读与巨头池 Wheel 雷达。"""
    files = sorted((ROOT / "data" / "options_structure").glob("20*.json"))
    if not files:
        return None
    snap_key = files[-1].stem  # 快照日 = Wheel 看板落盘文件的键（也是 DTE/事件倒计时锚点）
    board = json.loads(files[-1].read_text(encoding="utf-8"))
    board["snapshot_date"] = datetime.strptime(snap_key, "%Y%m%d").strftime("%Y-%m-%d")
    for s in board.get("symbols", {}).values():
        normalize_directional_walls(s)
        s["narrative"] = _options_narrative(s)
    # Wheel 雷达直接内嵌本端点（零新增 API 端点）：扫描失败不拖垮期权结构看板
    board["wheel"] = _wheel_board(snap_key)
    # 池成员单独下发，不依赖看板是否生成：前端的分组筛选/下拉要按池内池外分档，
    # 而看板可能因 `wheel_scanner --dump` 失败而缺失（那步不阻断流程）。若让前端从
    # board["wheel"] 派生，看板一缺，「Wheel 池」这一档就静默变成 0 —— 池子定义是
    # 静态配置（WHEEL_POOL），根本不该跟当日看板绑定。
    board["wheel_pool"] = [
        {"symbol": spec.opt_symbol or spec.symbol, "tier": spec.tier} for spec in WHEEL_POOL
    ]
    return board


def _wheel_board(snap_key: str) -> dict | None:
    """Wheel 看板：只读数据班次落盘的 data/wheel/{快照日}.json。

    为什么不在这里现场扫描：选点要读 data/options_structure/raw_{sym}_{date}.csv
    （真实期权链，含 bid/ask/OI），而那个文件被 .gitignore 挡掉（~1MB/天）。GitHub
    runner 上不存在它，现场扫描会静默退化成 BSM 理论估算，四道闸门（点差 ≤35% /
    OI 深度 / 月度 OpEx / 期权墙）全部失效 —— 线上曾因此推荐过点差过宽的合约。

    所以缺文件时返回 None（前端显示"暂无数据"），而不是拿理论估算充数：宁可空着，
    也不给人一张挂不进去的报价。看板由 daily-full 的 `wheel_scanner --dump` 产出。
    """
    board_file = ROOT / "data" / "wheel" / f"{snap_key}.json"
    if not board_file.exists():
        logger.warning(
            "Wheel 看板缺失: %s —— 需先跑 `python -m src.wheel_scanner --dump`"
            "（daily-full 会自动跑）。不现场扫描：runner 上没有 raw 期权链，"
            "扫描结果会退化成 BSM 理论估算且闸门失效。",
            board_file,
        )
        return None
    try:
        return json.loads(board_file.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("读 Wheel 看板失败: %s（不现场扫描，理由同上）", e)
        return None


def _options_narrative(s: dict) -> dict:
    """Timsun 风格结构解读（规则引擎；LLM 预留——接入后同构 dict 直接覆盖）。

    以 Gamma Flip、墙位、Regime 为骨架生成 6 块结论：gamma 定调 / 区间结构 /
    波动率结构 / 关键监控水平 / 当前环境下不宜 / 跨资产联动 + P/C 提示。
    """
    flip = s.get("gamma_flip")
    flip_pct = s.get("flip_dist")  # 正=现价在 Flip 上方（局部正 Gamma）
    cw = (s.get("call_wall") or {}).get("strike")
    pw = (s.get("put_wall") or {}).get("strike")
    net_gex = s.get("net_gex")
    net_dex = s.get("net_dex")
    pcr = s.get("pcr_oi_atm") or s.get("pcr_oi")
    iv_slope = s.get("iv_slope")
    near7 = s.get("charm_near7")
    name = s.get("symbol", "")

    # 现价在 Flip 上方 → 局部正 Gamma；现价 ±30% 内无负转正穿越点时回退
    # net_gex 符号，与前端 REGIME 卡口径保持一致
    local_pos = flip_pct >= 0 if flip_pct is not None else (net_gex or 0) >= 0
    flip_txt = f"{flip:.0f}" if flip else "—"

    def fv(x: float | None, unit: str = "") -> str:
        return "—" if x is None else f"{x:,.0f}{unit}"

    # 置信度按「关键字段是否都有值」计分，不再写死字面量（原先 30 个标的恒定
    # 显示"区间 高 / 波动 中"，哪怕 gamma_flip 为 None、IV 曲线只有 2 个点）。
    # 区间结构依赖：翻转点 + 双侧墙位 + PCR；波动结构依赖：IV 斜率 + IV 曲线点数 + 到期集中度。
    iv_pts = len(s.get("iv_curve") or [])
    range_score = sum([flip is not None, pw is not None, cw is not None, pcr is not None])
    vol_score = sum([iv_slope is not None, iv_pts >= 3, bool(s.get("buckets")), near7 is not None])

    def _conf(score: int, total: int) -> str:
        ratio = score / total
        if ratio >= 0.95:
            return "高"
        if ratio >= 0.6:
            return "中"
        return "低"

    # 1) Gamma 定调
    gamma_title = "正 Gamma：波动更容易被压制" if local_pos else "负 Gamma：波动更容易放大"
    range_a, range_b = (pw, cw) if pw is not None and cw is not None else (flip, cw)
    range_text = (
        f"{range_a:.0f}–{range_b:.0f}"
        if range_a is not None and range_b is not None
        else "墙位区间"
    )
    gex_text = "—" if net_gex is None else f"{net_gex:+.2f}B"
    if flip is None:
        has_bounds = range_a is not None and range_b is not None
        anchor = f"{range_text} 区间内以墙位为界观察" if has_bounds else "以现有墙位为界观察"
        gamma_text = (
            f"{name} 现价 ±30% 内无可用 Gamma Flip（净 GEX 未发生负转正穿越），{anchor}："
            f"Net GEX（全合约合计）{gex_text}"
            + ("，价格更易围绕墙位震荡" if local_pos else "，价格更易放大波动")
            + "。局部 Gamma 方向由 Net GEX 符号回退推断，仅供参考"
        )
    elif local_pos:
        gamma_text = (
            f"{name} 现价位于 Gamma Flip 上方，局部处于正 Gamma 环境。"
            f"Net GEX（全合约合计）{gex_text} 只作强度参考，价格更容易"
            f"围绕关键墙位震荡，优先观察 {range_text}"
        )
    else:
        gamma_text = (
            f"{name} 现价位于 Gamma Flip 下方，局部处于负 Gamma 环境。"
            f"Net GEX（全合约合计）{gex_text} 只作强度参考，价格更容易"
            f"放大波动，跌破关键支撑后波动扩散风险上升，优先观察 {range_text}"
        )

    # 2) 区间结构
    # flip 取不到时（无穿越 / 取位落空 / 30% 距离护栏）不能让 8 处 `Gamma Flip —`
    # 句式把「—」当价位用（实测 3 个字段上屏、12~37 个标的命中）。统一换成一个
    # 指向墙位的短语：flip 缺失时结构边界只能靠 Put/Call Wall 来给。
    # 无 flip 时的替身短语：句子骨架是「跌破/站上 {X}」，X 要能读成一条位置线，
    # 所以用「最近墙位」而不是「墙位边界」（后者接「站上」读不通）。
    flip_ph = f"Gamma Flip {flip_txt}" if flip is not None else "最近墙位"
    if local_pos:
        meaning = (
            f"Put Wall {fv(pw)} 与 Call Wall {fv(cw)} "
            "更适合被当作结构边界观察，突破前的贴边波动不算趋势。"
        )
        invalid = f"跌破{flip_ph}后切换为负 Gamma 框架"
        risk = f"若跌破{flip_ph}，原有区间压制逻辑失效"
        direction = (
            f"接近 Call Wall {fv(cw)} 时上行动能容易放缓；"
            f"接近 Put Wall {fv(pw)} 时下方支撑需要重新验证"
        )
        avoid = [
            f"站上 {fv(cw)} 前的贴边波动不算有效突破",
            "低波动不等于宏观风险消失；正 Gamma 只是短期结构压制",
            "区间中部给不出强方向结论，要看价格相对 Flip 和墙位的位置",
        ]
        vol_meaning = (
            "正 Gamma 且远离 Flip 时，隐含波动率通常更容易被压制；"
            "若价格重新靠近 Flip 或 VIX 抬升，低波动假设需要降权。"
        )
        vol_risk = "VIX 突然抬升或跌破" + flip_ph + "时，正 Gamma 解释力下降"
    else:
        meaning = f"现价位于{flip_ph}下方，负 Gamma 环境下波动易被放大；突破前的贴边波动不算趋势。"
        invalid = f"站上{flip_ph}后切换为正 Gamma 框架"
        risk = f"若站上{flip_ph}，原有波动放大逻辑失效"
        direction = (
            f"跌破 Put Wall {fv(pw)} 后波动扩散风险上升；"
            f"接近 Call Wall {fv(cw)} 时关注负 Gamma 带来的快速反弹"
        )
        avoid = [
            "负 Gamma 贴近墙位处追空风险大，反弹可以很快",
            f"跌破{flip_ph}后的加速下跌不算趋势确认",
            (
                "负 Delta 与负 Gamma 叠加时下行加速风险上升，警惕流动性缺口"
                if net_dex is not None and net_dex < 0
                else "别忽略正 Delta 敞口的支撑；负 Gamma 放大的是双向波动"
            ),
        ]
        vol_meaning = (
            "负 Gamma 环境中隐含波动率通常被放大；"
            "若价格站上 Flip 或 IV 开始回落，高波动假设需要降权。"
        )
        vol_risk = "价格站上" + flip_ph + "或 IV 快速回落时，负 Gamma 解释力下降"

    # 3) 波动率结构
    vol_direction = (
        "波动率回落更像结构结果，不等同于基本面风险消失"
        if (iv_slope or 0) >= 0
        else "IV 期限结构倒挂，短期事件定价高，注意到期后的回落"
    )

    # 4) 跨资产联动
    if pcr is not None and pcr >= 1.3:
        cross = (
            f"Put/Call OI 比 {pcr:.2f} 偏高 — 防御性仓位重，若这些 put 集中到期，"
            "对冲平仓可能释放正 Gamma，但需要结合到期日和价格位置验证"
        )
    elif pcr is not None:
        cross = f"Put/Call OI 比 {pcr:.2f}（ATM ±10% 口径）中性 — 市场多空仓位相对均衡"
    else:
        cross = "Put/Call OI 比暂无数据"

    return {
        "gamma": {"title": gamma_title, "text": gamma_text},
        "range": {
            "title": "区间结构（Range Regime）",
            "confidence": _conf(range_score, 4),
            "meaning": meaning,
            "watch": "观察：现价、Gamma Flip、Call Wall、Put Wall、VIX",
            "direction": direction,
            "invalid": invalid,
            "risk": risk,
        },
        "vol": {
            "title": "波动率结构",
            "confidence": _conf(vol_score, 4),
            "meaning": vol_meaning,
            "watch": "观察：IV 期限结构、VIX、Gamma Flip 距离、到期日 Gamma 集中度",
            "direction": vol_direction,
            "risk": vol_risk,
        },
        "levels": [
            {
                "value": flip_txt,
                "label": "Gamma Flip",
                "desc": "正/负 Gamma 分界线。穿越此价位后结构解释需要切换",
            },
            {
                "value": fv(cw),
                "label": "Call Wall",
                "desc": "上方期权敞口集中位。接近时观察上涨动能是否放缓",
            },
            {
                "value": fv(pw),
                "label": "Put Wall",
                "desc": "下方期权敞口集中位。跌破后观察波动是否扩散",
            },
        ],
        "avoid": avoid,
        "cross": cross,
        "near7": near7,
    }


ETF_COLS = [
    "IBIT",
    "FBTC",
    "BITB",
    "ARKB",
    "BTCO",
    "EZBC",
    "BRRR",
    "HODL",
    "BTCW",
    "MSBT",
    "GBTC",
    "BTC",
    "Total",
]


def _etf_flows() -> dict:
    """Farside BTC 现货 ETF 资金流聚合（衍生日页 ETF FLOWS 模块）。

    数据源 data/etf_flows/etf_flows.csv（M USD 日频，观测日 key）。
    返回：最近有效值 / 5d·30d 累计 / 累计 AUM / Top 3 / 时效标记。
    stale 定义：最新数据日距今天交易日间隔 > 3（覆盖周末，含 Farside
    每日 21:00 UTC 更新的 1 天滞后）。
    """
    df = _csv("etf_flows/etf_flows.csv")
    if df.empty:
        return {"available": False}
    df = df[[c for c in ETF_COLS if c in df.columns]]
    last = df.dropna(subset=["Total"]).iloc[-1]
    latest = last.name
    # 交易日间隔（weekday 计数）
    trade_days = pd.bdate_range(latest, pd.Timestamp.today())
    stale = len(trade_days) > 3  # 周五数据周一跑 = 3 天（含更新滞后 1 天）
    recent = df.loc[:latest].tail(30)  # 30d 窗口（含 NaN 行保持日序）

    def _sum5() -> float | None:
        s = df.loc[:latest].tail(8).dropna(subset=["Total"]).tail(5)["Total"]
        return float(s.sum() / 1000) if len(s) else None  # M→B USD

    def _sum30() -> float | None:
        s = recent.dropna(subset=["Total"])["Total"]
        return float(s.sum() / 1000) if len(s) else None

    cum = df["Total"].cumsum()  # 自 2024-01-11 起累计净流入（M USD）
    top = []
    if len(cum):
        per = df.drop(columns=["Total"]).sum()
        top = [str(k) for k in per.sort_values(ascending=False).head(3).index]
    return {
        "available": True,
        "latest": str(latest.date()),
        "last_flow_musd": float(last["Total"]),
        "sum5d_busd": _sum5(),
        "sum30d_busd": _sum30(),
        "cum_aum_busd": round(float(cum.iloc[-1] / 1000), 1),
        "top": top,
        "stale": stale,
    }


def _crypto_basis() -> dict:
    """CME BTC 基差日序列聚合（衍生日页机构基差专题 + LAYER 1 KPI）。

    数据源 data/crypto_basis/basis.csv（Yahoo BTC=F proxy 日频，观测日 key）。
    返回：当前值 / 30d 均值 / 60d EMA / 距到期 / 百分位 + SOFR Spread。
    """
    df = _csv("crypto_basis/basis.csv")
    if df.empty or "basis_pct" not in df.columns:
        return {"available": False}
    basis = df["basis_pct"].dropna()
    if basis.empty:
        return {"available": False}
    cur = float(basis.iloc[-1])
    last_date = basis.index[-1]
    ma30 = float(basis.tail(30).mean())
    ema60 = float(basis.ewm(span=60, adjust=False).mean().iloc[-1])
    pct_rank = float((basis <= cur).mean() * 100)
    # SOFR（FRED），Spread = 基差 60d EMA − SOFR
    sofa = _csv("fred/rates/rates.csv")
    sofr = None
    if "SOFR" in sofa.columns:
        s = sofa["SOFR"].dropna()
        if len(s):
            sofr = float(s.iloc[-1])
    spread = ema60 - sofr if sofr is not None else None
    return {
        "available": True,
        "current": cur,
        "latest": str(last_date.date()),
        "ma30": round(ma30, 2),
        "ema60": round(ema60, 2),
        "pct_rank": round(pct_rank, 1),
        "spread": round(spread, 2) if spread is not None else None,
        "sofr": sofr,
    }


def _coinglass_series() -> list[dict]:
    """Coinglass 快照序列（日期升序），跳过空快照（抓取失败只剩 ts/title）。"""
    out: list[dict] = []
    for f in sorted((ROOT / "data" / "coinglass").glob("20*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not (j.get("ls_ratio") or j.get("all_open_interest_usd")):
            continue
        j["_date"] = f.stem
        out.append(j)
    return out


def _chg_nd(series: list[dict], get, days: int = 7) -> float | None:
    """最新快照 vs 距 N 天最近的快照，get() 取值的变化率（%）。不足返回 None。"""
    if len(series) < 2:
        return None
    last_v = get(series[-1])
    if not last_v:
        return None
    target = datetime.strptime(series[-1]["_date"], "%Y%m%d") - timedelta(days=days)
    ref = min(series[:-1], key=lambda s: abs(datetime.strptime(s["_date"], "%Y%m%d") - target))
    ref_v = get(ref)
    if not ref_v:
        return None
    return (last_v / ref_v - 1) * 100


def _cme_oi(j: dict) -> float | None:
    """Coinglass exchanges 列表里的 CME OI（BTC）。"""
    for e in j.get("exchanges") or []:
        if str(e.get("name", "")).upper() == "CME":
            return e.get("oi_btc")
    return None


def _perp_oi_series() -> list[dict]:
    """crypto_derivatives 快照的 OKX BTC 永续 oi_usd 序列（永续 OI 7d 变化用）。"""
    out: list[dict] = []
    for f in sorted((ROOT / "data" / "crypto_derivatives").glob("20*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        oi = ((j.get("perp") or {}).get("BTC") or {}).get("oi_usd")
        if oi:
            out.append({"_date": f.stem, "oi": float(oi)})
    return out


def _coinglass() -> dict:
    """Coinglass 全市场聚合（衍生日页 Coinglass 模块）。

    取最近**非空**快照：抓取失败日只写 ts/title，直接取 files[-1] 会静默失效，
    须回退到前一有效日（雷达/多空比都靠它）。
    """
    series = _coinglass_series()
    if not series:
        return {"available": False}
    return series[-1]


# ── LAYER 1 · NOW（8 个核心 KPI：当前值 + 1 年百分位 + 1d 变化） ──────────────


def _latest_snapshot() -> dict | None:
    """加密衍生品最新快照（data/crypto_derivatives/ 文件名按日期排序取最新）。"""
    files = sorted((ROOT / "data" / "crypto_derivatives").glob("20*.json"))
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("读取快照失败: %s", e)
        return None


def _okx_funding_history() -> list[float]:
    """OKX 永续 BTC funding-rate-history（8h 一条，翻页拉近 3 个月上限，返回 %）。

    独立函数便于测试 monkeypatch；失败/无数据返回 []（不抛异常，KPI 降级"历史不足"）。
    """
    try:
        from src.fetchers.crypto_derivatives_fetcher import _okx

        # (fundingTime, rate%)，保留时间戳按时间排序
        rates: list[tuple[int, float]] = []
        seen: set[int] = set()
        after: str | None = None
        while len(rates) < 300:  # OKX 上限近 3 个月（实测 ~291 条）+ 余量
            params: dict = {"instId": "BTC-USDT-SWAP", "limit": "100"}
            if after:
                params["after"] = after
            rows = _okx("public/funding-rate-history", **params)
            if not rows:
                break
            before = len(rates)
            for r in rows:
                t = int(r["fundingTime"])
                if t not in seen:
                    seen.add(t)
                    rates.append((t, float(r["fundingRate"]) * 100))
            after = str(rows[-1]["fundingTime"])
            if len(rates) == before:  # 翻页无新数据，防死循环
                break
        # 按时间升序（旧→新），与 fetcher fetch_funding_history 口径一致
        rates.sort(key=lambda x: x[0])
        return [r for _, r in rates]
    except Exception as e:
        logger.warning("OKX funding history 拉取失败: %s", e)
        return []


def _okx_taker_history() -> list[float]:
    """OKX rubik taker-volume（BTC 合约日频，近 10 日，返回每日 buy/sell 比）。

    独立函数便于测试 monkeypatch；失败返回 []。
    """
    try:
        from src.fetchers.crypto_derivatives_fetcher import _okx

        rows = _okx("rubik/stat/taker-volume", ccy="BTC", instType="CONTRACTS", period="1D")
        out: list[float] = []
        for r in rows[:10]:
            sell = float(r[2])
            if sell:
                out.append(float(r[1]) / sell)
        return out
    except Exception as e:
        logger.warning("OKX taker history 拉取失败: %s", e)
        return []


def _pcr_history() -> list[float]:
    """历史快照 options_BTC.pcr 收集（现在只有 2 个文件，<30 点 → 百分位 None）。"""
    out: list[float] = []
    for f in sorted((ROOT / "data" / "crypto_derivatives").glob("20*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
            pcr = (j.get("options_BTC") or {}).get("pcr")
            if pcr is not None:
                out.append(float(pcr))
        except Exception:
            continue
    return out


def _window_1y(s: pd.Series) -> pd.Series:
    """近 1 个日历年窗口（按 index 日期切；稀疏序列不把观测数当“天数”）。"""
    if s.empty:
        return s
    return s[s.index >= s.index[-1] - pd.Timedelta(days=365)]


def _rank_pct(s: pd.Series, cur: float | None, min_n: int = 30) -> tuple[float | None, str | None]:
    """百分位 rank（考虑小样本）：(series <= cur).mean()×100 保留 1 位小数。

    样本 < min_n → (None, 说明文字)。
    """
    if cur is None:
        return None, "当前值缺失"
    v = s.dropna()
    if len(v) < min_n:
        return None, f"样本 {len(v)} 个"
    return round(float((v <= cur).mean() * 100), 1), None


def _quartiles(s: pd.Series, nd: int = 2) -> list[float] | None:
    """P25/P50/P75（前端小柱刻度）；样本 <5 返回 None。"""
    v = s.dropna()
    if len(v) < 5:
        return None
    q = v.quantile([0.25, 0.5, 0.75])
    return [round(float(q[k]), nd) for k in (0.25, 0.5, 0.75)]


def _dir_chg(delta: float | None, unit: str = "", nd: int = 2) -> str | None:
    """1d 变化：↑/↓/→ + 幅度字符串（delta 为 None 返回 None）。"""
    if delta is None:
        return None
    arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
    return f"{arrow} {delta:+.{nd}f}{unit}"


def _pct_label(n_pts: int, rank: float | None, unit: str = "天") -> str:
    if rank is None:
        return "历史不足"
    return f"过去 {n_pts} {unit} · 第 {rank:g} 百分位"


def _layer1_kpis() -> dict:
    """LAYER 1 · NOW：8 个核心 KPI（当前值 + 1 年百分位 + 1d 变化方向）。

    timsun /assets/crypto/derivatives 口径。每 KPI：
      label / value（字符串含单位）/ pct_rank（0-100 或 None）/ pct_label /
      chg（↑↓→ 方向 + 幅度）/ quartiles（P25/P50/P75 小柱刻度）/ note。
    网络拉取（OKX funding/taker 历史）失败 → 对应 KPI 降级 None，不阻断。
    """
    snap = _latest_snapshot() or {}
    perp = (snap.get("perp") or {}).get("BTC") or {}
    opt = snap.get("options_BTC") or {}
    taker_snap = (snap.get("taker") or {}).get("BTC") or []

    kpis: list[dict] = []
    N = 365  # 1 年窗口（日频/8h 序列）

    def add(**kw) -> None:
        kpis.append(
            {
                "label": kw["label"],
                "value": kw.get("value", "数据不足"),
                "pct_rank": kw.get("pct_rank"),
                "pct_label": kw.get("pct_label", "历史不足"),
                "chg": kw.get("chg"),
                "quartiles": kw.get("quartiles"),
                "note": kw.get("note"),
            }
        )

    # 1) BTC 现价（当前 = OKX perp last 优先，Deribit spot_anchor 兜底）
    px = asset_prices()
    btc = px["BTC"].dropna() if "BTC" in px.columns else pd.Series(dtype=float)
    cur_px = perp.get("last") or opt.get("spot_anchor")
    win = btc.tail(N)
    rank, note = _rank_pct(win, cur_px)
    chg = None
    if len(btc) >= 2:
        chg = _dir_chg((float(btc.iloc[-1]) / float(btc.iloc[-2]) - 1) * 100, "%")
    add(
        label="BTC 现价",
        value=f"${cur_px:,.0f}" if cur_px is not None else "数据不足",
        pct_rank=rank,
        pct_label=_pct_label(len(win), rank),
        chg=chg,
        quartiles=_quartiles(win),
        note=note,
    )

    # 2) BTC 30d 已实现波动率（日收益率 30d 滚动标准差，简单总体 std，年化 ×√365）
    vol = pd.Series(dtype=float)
    if len(btc) >= 31:
        rets = btc.pct_change().dropna()
        vol = (rets.rolling(30).std(ddof=0) * np.sqrt(365) * 100).dropna()
    cur_vol = float(vol.iloc[-1]) if len(vol) else None
    winv = vol.tail(N)
    rank, note = _rank_pct(winv, cur_vol)
    chg = None
    if cur_vol is not None and len(vol) >= 2:
        chg = _dir_chg(cur_vol - float(vol.iloc[-2]), "pp")
    add(
        label="BTC 30d 已实现波动率",
        value=f"{cur_vol:.1f}%" if cur_vol is not None else "数据不足",
        pct_rank=rank,
        pct_label=_pct_label(len(winv), rank),
        chg=chg,
        quartiles=_quartiles(winv),
        note=note,
    )

    # 3) 基差 60d EMA（crypto_basis/basis.csv，basis_pct 列；稀疏序列 ~35% 完整）：
    #    百分位窗口 = 近 1 个日历年（不以观测数充当“天数”）
    ema60 = pd.Series(dtype=float)
    bz = _csv("crypto_basis/basis.csv")
    if "basis_pct" in bz.columns:
        basis = bz["basis_pct"].dropna()
        if len(basis):
            ema60 = basis.ewm(span=60, adjust=False).mean().dropna()
    cur_ema = float(ema60.iloc[-1]) if len(ema60) else None
    win_ema = _window_1y(ema60)
    rank, note = _rank_pct(win_ema, cur_ema)
    chg = None
    if cur_ema is not None and len(ema60) >= 2:
        chg = _dir_chg(cur_ema - float(ema60.iloc[-2]), "pp")
    add(
        label="基差 60d EMA",
        value=f"{cur_ema:.2f}%" if cur_ema is not None else "数据不足",
        pct_rank=rank,
        pct_label=(f"近 1 年 · 第 {rank:g} 百分位" if rank is not None else "历史不足"),
        chg=chg,
        quartiles=_quartiles(win_ema),
        note=note,
    )

    # 4) Spread = 基差 60d EMA − SOFR（逐观测日配对当日 SOFR，ffill；缺失 → 数据不足）
    rates = _csv("fred/rates/rates.csv")
    sofr = None
    spread = pd.Series(dtype=float)
    if "SOFR" in rates.columns:
        sr = rates["SOFR"].dropna()
        if len(sr):
            sofr = float(sr.iloc[-1])
            if len(ema60):
                spread = (ema60 - sr.reindex(ema60.index, method="ffill")).dropna()
    cur_sp = float(spread.iloc[-1]) if len(spread) else None
    win_sp = _window_1y(spread)
    rank, note = _rank_pct(win_sp, cur_sp)
    chg = None
    if cur_sp is not None and len(spread) >= 2:
        chg = _dir_chg(cur_sp - float(spread.iloc[-2]), "pp")
    add(
        label="Spread（基差−SOFR）",
        value=f"{cur_sp:+.2f}%" if cur_sp is not None else "数据不足",
        pct_rank=rank,
        pct_label=(f"近 1 年 · 第 {rank:g} 百分位" if rank is not None else "历史不足"),
        chg=chg,
        quartiles=_quartiles(win_sp),
        note=note if sofr is not None else "SOFR 缺失",
    )

    # 5) 永续资金费率 8h（当前 = 快照 funding_rate；历史 = 快照 funding_hist 升序，
    #    无则现场拉 OKX（降级，不阻断））
    cur_fr = perp.get("funding_rate")
    cur_fr_pct = float(cur_fr) * 100 if cur_fr is not None else None
    snap_hist = snap.get("funding_hist")
    fund_hist = pd.Series(snap_hist or _okx_funding_history(), dtype=float)
    rank, note = _rank_pct(fund_hist, cur_fr_pct)
    chg = None
    if snap_hist and cur_fr_pct is not None and len(fund_hist) >= 4:
        # 升序序列：24h 参照 = hist[-3]。cur 来自 funding-rate（fundingTime=
        # 下一结算点，如 03:46 时取 08:00），hist[-1] 为上一结算点（如 00:00），
        # 两者结构化相差 1 格（8h）→ 当前费率 24h 前 = hist[-3]（不是 [-4]，
        # 那是相对 hist[-1] 的 24h）。仅快照自带 hist 时对齐有效：
        # 降级路径（现场拉）的 hist 是分析时刻结算点，与快照时刻 cur 跨 ≥1
        # 周期无法对齐 → chg 置 None（与 pct 降级口径一致）。
        chg = _dir_chg(cur_fr_pct - float(fund_hist.iloc[-3]), "pp", nd=4)
    add(
        label="永续资金费率 8h",
        value=f"{cur_fr_pct:.4f}%" if cur_fr_pct is not None else "数据不足",
        pct_rank=rank,
        pct_label=_pct_label(int(len(fund_hist) * 8 / 24), rank, unit="天"),
        chg=chg,
        quartiles=_quartiles(fund_hist, nd=4) if len(fund_hist) else None,
        # funding_rate 为下一结算周期预测值（OKX：实际结算以 settFundingRate 为准）
        note=(note + " · " if note else "") + "当前费率为预测值",
    )

    # 6) CME BTC OI（口径统一：当前与历史都用 CFTC COT 周频全合约 OI；
    #    快照 fut_oi 是近月单合约，与聚合口径不可直接比 → 不作为 KPI 当前值）
    cot = _csv("cot/cot.csv")
    cot_oi = cot["BTC_OI"].dropna() if "BTC_OI" in cot.columns else pd.Series(dtype=float)
    cur_oi = float(cot_oi.iloc[-1]) if len(cot_oi) else None
    win_oi = cot_oi.tail(52) if len(cot_oi) else cot_oi  # 近 1 年（周频 52 个观测）
    rank, note = _rank_pct(win_oi, cur_oi)
    chg = None
    if len(cot_oi) >= 2:
        chg = _dir_chg((float(cot_oi.iloc[-1]) / float(cot_oi.iloc[-2]) - 1) * 100, "%")
    add(
        label="CME BTC OI",
        value=f"{cur_oi:,.0f} 份" if cur_oi is not None else "数据不足",
        pct_rank=rank,
        pct_label=(f"近 1 年 · 第 {rank:g} 百分位" if rank is not None else "历史不足"),
        chg=chg,
        quartiles=_quartiles(win_oi, nd=0),
        note=(((note + " · ") if note else "") + "周频 · COT 全合约口径" if len(cot_oi) else note),
    )

    # 7) 永续多空比（当前 = 快照 taker 3 日 buy/sell 比；历史 = OKX 近 10 日）
    cur_ls = None
    if len(taker_snap) >= 3:
        buy = sum(r["buy"] for r in taker_snap[:3])
        sell = sum(r["sell"] for r in taker_snap[:3])
        cur_ls = buy / sell if sell else None
    # 优先用快照自带日序列（降序），**不要先联网**：导出端每次部署都会跑这个函数，
    # 现场拉 OKX 的成败取决于导出机器的网络（本地可通、CI 不一定），两条路径的百分位
    # 与 chg 口径完全不同，而页面上长得一模一样。实测联网失败时要白等 20 秒。
    # 快照缺 taker 序列（老快照 / 抓取降级）才回落到现场拉。
    taker_hist = (
        [r["buy"] / r["sell"] for r in taker_snap if r.get("sell")] if len(taker_snap) >= 2 else []
    )
    if not taker_hist:
        taker_hist = _okx_taker_history()  # 降序（最新在前）
    th = pd.Series(taker_hist, dtype=float)
    rank, note = _rank_pct(th, cur_ls, min_n=7)  # OKX taker 仅近 10 日，>30 永不可达
    chg = None
    if len(th) >= 2:  # 降序：最新=iloc[0]，前一日=iloc[1]
        chg = _dir_chg((float(th.iloc[0]) / float(th.iloc[1]) - 1) * 100, "%")

    add(
        label="永续多空比",
        value=f"{cur_ls:.2f}" if cur_ls is not None else "数据不足",
        pct_rank=rank,
        pct_label=_pct_label(len(th), rank, unit="日"),
        chg=chg,
        quartiles=_quartiles(th),
        note=note,
    )

    # 8) 期权 Put/Call OI（当前 = 最新快照 pcr；历史 = 全部快照收集，<30 点注明）
    pcrs = _pcr_history()
    cur_pcr = opt.get("pcr")
    rank, note = _rank_pct(pd.Series(pcrs), cur_pcr)
    chg = None
    if len(pcrs) >= 2:
        chg = _dir_chg(float(pcrs[-1]) - float(pcrs[-2]), nd=2)
    add(
        label="期权 Put/Call OI",
        value=f"{cur_pcr:.2f}" if cur_pcr is not None else "数据不足",
        pct_rank=rank,
        pct_label=_pct_label(len(pcrs), rank, unit="个快照"),
        chg=chg,
        quartiles=_quartiles(pd.Series(pcrs)),
        note=(f"快照积累中 · {len(pcrs)} 个快照" if len(pcrs) and note else note),
    )

    return {"kpis": kpis}


def _cme_futures() -> dict:
    """CME BTC 期货仓位（衍生日页 CME 机构卡）；读取最新快照 json。

    读取侧校验同 fetcher 端 snapshot_plausible（total_oi>0 + 主力结算价 vs
    BTC 现价区间），不合格按 unavailable 处理。附加 OI 日变化（vs 前一快照）。
    """
    from src.fetchers.cme_futures_fetcher import _btc_spot, snapshot_plausible

    files = sorted((ROOT / "data" / "cme_futures").glob("20*.json"))
    if not files:
        return {"available": False}
    try:
        snap = json.loads(files[-1].read_text(encoding="utf-8"))
    except Exception:
        return {"available": False}
    if not snap.get("months") or not snapshot_plausible(snap, _btc_spot()):
        return {"available": False, "reason": "快照未通过合理性校验"}
    # OI 日变化（前一快照同口径合计；无则 None）
    snap["oi_chg_1d"] = None
    if len(files) >= 2:
        try:
            prev = json.loads(files[-2].read_text(encoding="utf-8"))
            if prev.get("total_oi"):
                snap["oi_chg_1d"] = snap["total_oi"] - prev["total_oi"]
        except Exception:
            pass
    snap["available"] = True
    return snap


# ── Polymarket 加密价位触及（衍生日页 Polymarket 模块）───────────────────


# 隐含价位趋势图上的「现价」锚线来源（yfinance 日线收盘，与全站价格面板同源）
_CRYPTO_SPOT_COLS = {"BTC": "BTC", "ETH": "ETH"}


def _crypto_spot_series(days: int = 90) -> dict[str, list[dict]]:
    """BTC/ETH 日线收盘近 N 天 → {标的: [{date, value}]}；无文件返回 {}。"""
    df = _csv("yfinance/asset_prices.csv")
    if df.empty:
        return {}
    cols = {k: v for k, v in _CRYPTO_SPOT_COLS.items() if v in df.columns}
    tail = df[list(cols)].tail(days)
    return {
        k: [
            {"date": str(d.date()), "value": round(float(v), 2)}
            for d, v in tail[k].dropna().items()
        ]
        for k in cols
    }


def _polymarket() -> dict | None:
    """Polymarket 价位阶梯总览（委托共享分析层）+ 现价锚线。"""
    from src.polymarket_analysis import crypto_hit_overview

    out = crypto_hit_overview()
    if out:
        out["spot_series"] = _crypto_spot_series()
    return out


def crypto_derivatives() -> dict | None:
    files = sorted((ROOT / "data" / "crypto_derivatives").glob("20*.json"))
    if not files:
        return None
    snap = json.loads(files[-1].read_text(encoding="utf-8"))
    snap["etf"] = _etf_flows()
    snap["basis"] = _crypto_basis()
    snap["coinglass"] = _coinglass()
    snap["cme_futures"] = _cme_futures()
    snap["polymarket"] = _polymarket()  # None 不阻断（独立数据源）
    snap["layer1"] = _layer1_kpis()
    snap["funding_hist_series"] = _funding_hist_series(snap)
    snap["radar"] = crypto_radar(snap)
    snap["consensus"] = crypto_consensus(snap, snap["radar"])
    return snap


def _funding_hist_series(snap: dict) -> list[dict]:
    """快照 funding_hist（8h 一条升序 float，% 单位）→ [{date, value}] 图表序列。

    fetcher 只存数值不存时间戳（KPI 百分位够用）；时间轴按 OKX 8h 结算网格
    （00/08/16 UTC）从快照 ts 回推重建——8h 粒度的潜在偏移在 ~90 天趋势图上不可见。
    """
    fh = snap.get("funding_hist") or []
    if not fh:
        return []
    try:
        end = datetime.fromisoformat(str(snap["ts"]).replace("Z", "+00:00"))
    except Exception:
        return []
    end = end.replace(minute=0, second=0, microsecond=0)
    end = end - timedelta(hours=end.hour % 8)
    return [
        {
            "date": (end - timedelta(hours=8 * (len(fh) - 1 - i))).strftime("%Y-%m-%d %H:%M"),
            "value": round(v, 4),
        }
        for i, v in enumerate(fh)
    ]


# ── 机构 vs 散户对照（衍生品页；规则引擎，LLM 预留） ──────────────────────────


# 散户通道的双侧阈值。PCR 与多空账户比都不是零中心量，_stance 的 ±thr 对称带
# 只适合可正可负的差值（CME 变化率、资金费率），这两条必须双侧判定。
# PCR：Deribit BTC 期权 call OI 结构性大于 put，91 天实测 0.52–0.83（p10 0.55 /
# p90 0.74），阈值按自身分布取 p10/p90；低 PCR = call 需求强 = 看多。
PCR_LOW, PCR_HIGH = 0.55, 0.74
# 多空账户比：Coinglass 24h 多空账户比中心在 0.97（不在 1.0），截至 2026-11 共 71 个
# 观测实测 0.83–1.29（p10 0.93 / p90 1.06），阈值取整到 0.90/1.10（约 p6 / p93）。
LS_LOW, LS_HIGH = 0.90, 1.10
# 基差 spread（60d EMA − SOFR）死亡带：ema60 相邻日变化中位 0.17，
# spread 在 0 附近属噪声。历史 257 个观测范围 -2.30~+5.15，中位 +0.60。
BASIS_BAND = 0.25
# taker 3 日买卖比（OKX 逐笔）：78 个快照实测 0.910–1.102（p10 0.967 / p90 1.071），
# 取整到 0.97/1.07。只给前端「散户仓位读数」用，后端不参与判定。
TAKER_LOW, TAKER_HIGH = 0.97, 1.07


def _stance(value: float | None, thr: float) -> str:
    """阈值含端点：value >= thr 判偏多、<= -thr 判偏空（与雷达 add() 同口径）。"""
    if value is None:
        return "中性"
    return "偏多" if value >= thr else ("偏空" if value <= -thr else "中性")


def crypto_consensus(snap: dict, radar: dict) -> dict:
    """机构 vs 散户方向对照：机构=CME 头寸信号（直接复用雷达结果，不另算一套）+ETF；
    散户=资金费率 + 多空账户比（Coinglass） + PCR。返回双方立场与对照结论。"""
    cme_sig = next((s for s in (radar or {}).get("signals", []) if s["name"] == "CME 机构头寸"), {})
    chg = cme_sig.get("value")  # 雷达已吸附中性带：要么 None，要么 0 / ±10%（CFTC）/ ±1%（OI）
    inst_stance = "偏多" if chg and chg > 0 else ("偏空" if chg and chg < 0 else "中性")

    perp = (snap.get("perp") or {}).get("BTC") or {}
    opt = snap.get("options_BTC") or {}
    ann = perp.get("funding_annual")
    # 年化 >15% 视为多头拥挤（decimal → %）
    fr_stance = _stance((ann or 0) * 100 if ann is not None else None, 15)
    # 多空账户比（Coinglass，与雷达同源）：双侧阈值，多头账户拥挤 = 散户立场偏多
    lsr = (snap.get("coinglass") or {}).get("ls_ratio") or {}
    ls = (
        lsr["long_pct"] / lsr["short_pct"] if lsr.get("long_pct") and lsr.get("short_pct") else None
    )
    ls_stance = (
        ("偏多" if ls >= LS_HIGH else ("偏空" if ls <= LS_LOW else "中性"))
        if ls is not None
        else "中性"
    )
    pcr = opt.get("pcr")
    pcr_stance = "中性"
    if pcr is not None:
        # 低 PCR = call 拥挤 = 偏多（与雷达口径一致）
        pcr_stance = "偏多" if pcr <= PCR_LOW else ("偏空" if pcr >= PCR_HIGH else "中性")

    # ETF 通道（Farside；stale 不投票；方向按净流符号，无中性带——
    # 5 日累计本身已是平滑量，±0.05B 的带在历史上只影响 4.2% 的观测）
    etf = snap.get("etf") or {}
    etf_stance = "中性"
    if etf.get("available") and not etf.get("stale"):
        v5 = etf.get("sum5d_busd")
        # v5 缺失时不折成中性票（与 has_data 口径一致）
        etf_stance = (
            "中性" if v5 is None else ("偏多" if v5 > 0 else ("偏空" if v5 < 0 else "中性"))
        )
    # 基差 carry 通道（Spread = 60d EMA − SOFR；与雷达共用 BASIS_BAND 死区）
    bz = snap.get("basis") or {}
    spread = bz.get("spread")
    bz_stance = (
        ("偏多" if spread >= BASIS_BAND else ("偏空" if spread <= -BASIS_BAND else "中性"))
        if spread is not None
        else "中性"
    )

    # 通道明细单源：读数 + 判定阈值 + 立场 + 是否有数据。缺数据的通道不计票
    # （历史上缺失被当「中性」混进票型，会得出「散户未反向 → 同向」的假结论）。
    etf_live = bool(etf.get("available") and not etf.get("stale"))
    etf_has = etf_live and etf.get("sum5d_busd") is not None
    inst_channels = [
        {
            "name": "CME 头寸",
            "short": "CME",
            "stance": inst_stance,
            "reading": f"{chg:+.1f}%" if chg is not None else None,
            "band": cme_sig.get("band") or "4 周变化 · ±10% 中性带",
            "detail": cme_sig.get("desc") or "CME 头寸数据待积累",
            "has_data": chg is not None,
        },
        {
            "name": "ETF 资金流",
            "short": "ETF",
            "stance": etf_stance,
            "reading": (
                f"{etf.get('sum5d_busd'):+.2f} B" if etf.get("sum5d_busd") is not None else None
            ),
            "band": "5 日净流 · 0 为界",
            "detail": f"Farside 截至 {etf.get('latest')}" if etf_live else "Farside 数据缺失或过期",
            "has_data": etf_has,
        },
        {
            "name": "基差 Spread",
            "short": "基差",
            "stance": bz_stance,
            "reading": f"{spread}%" if spread is not None else None,
            "band": f"EMA − SOFR · ±{BASIS_BAND} 死区",
            "detail": f"EMA {bz.get('ema60')}% − SOFR {bz.get('sofr')}%",
            "has_data": spread is not None,
        },
    ]
    retail_channels = [
        {
            "name": "资金费率",
            "short": "资金费率",
            "stance": fr_stance,
            "reading": f"{ann * 100:.1f}%" if ann is not None else None,
            "band": "年化 · ±15% 拥挤带",
            "detail": "OKX BTC 永续 8h 折算" if ann is not None else "永续费率不可用",
            "has_data": ann is not None,
        },
        {
            "name": "多空账户比",
            "short": "多空比",
            "stance": ls_stance,
            "reading": f"{ls:.2f}" if ls is not None else None,
            "band": f"全市场 · ≥{LS_HIGH:.2f} 多 / ≤{LS_LOW:.2f} 空",
            "detail": "Coinglass 全局" if ls is not None else "Coinglass 多空比不可用",
            "has_data": ls is not None,
        },
        {
            "name": "期权 PCR",
            "short": "PCR",
            "stance": pcr_stance,
            "reading": f"{pcr:.2f}" if pcr is not None else None,
            "band": f"Put/Call · ≤{PCR_LOW:.2f} 多 / ≥{PCR_HIGH:.2f} 空",
            "detail": "Deribit BTC 期权" if pcr is not None else "期权链不可用",
            "has_data": pcr is not None,
        },
    ]
    inst_stances = [c["stance"] for c in inst_channels if c["has_data"]]
    retail_stances = [c["stance"] for c in retail_channels if c["has_data"]]
    note_inst = " / ".join(c["short"] for c in inst_channels if c["has_data"]) or "CME 数据待积累"
    note_retail = " / ".join(c["short"] for c in retail_channels if c["has_data"]) or "数据待积累"
    short = {"偏多": "多", "偏空": "空", "中性": "中性"}

    # 立场口径单源：非中性票同向 → 取之；无方向票 → 中性；对立 → 分化。
    # 卡片 stance、votes、verdict 三处必须同口径（历史上 stance 看 CME 单信号、
    # verdict 看 lean，曾出现「机构中性 + 同向偏多」自相矛盾）。
    def lean_of(stances: list[str]) -> str:
        dirs = [s for s in stances if s != "中性"]
        if not dirs:
            return "中性"
        return dirs[0] if len(set(dirs)) == 1 else "分化"

    inst_lean = lean_of(inst_stances)
    retail_lean = lean_of(retail_stances)
    inst_dirs = [s for s in inst_stances if s != "中性"]
    retail_dirs = [s for s in retail_stances if s != "中性"]
    short_inst = short.get(inst_lean, "分化")  # 分化时避免 KeyError

    def lean_text(lean: str) -> str:
        """立场 → 文案短语：「分化」不是方向，不能写成「偏分化」。"""
        return "内部分歧" if lean == "分化" else ("中性" if lean == "中性" else f"偏{short[lean]}")

    if not retail_stances and not inst_stances:
        # 两侧全缺：写「仅机构单侧可读」会与实际上两侧都空对不上
        verdict = "两侧通道数据均缺失 — 对照不成立"
        detail = (
            "机构（CME/ETF/Spread）与散户（资金费率/多空比/PCR）本次都取不到数据。"
            "手动补 ./bin/fetch_crypto_derivatives 与 ./bin/fetch_coinglass。"
        )
    elif not retail_stances:
        # 散户三条通道全缺 → 单侧可读，不能靠「空集未反向」冒充同向
        verdict = "散户侧数据缺失 — 仅机构单侧可读"
        detail = (
            f"机构（{note_inst}）{lean_text(inst_lean)}；资金费率/多空比/PCR 三条散户通道"
            "本次都取不到，对照不成立。手动补 ./bin/fetch_crypto_derivatives。"
        )
    elif not inst_stances:
        verdict = "机构侧数据缺失 — 仅散户单侧可读"
        detail = (
            f"散户（资金费率/多空比/PCR）{lean_text(retail_lean)}；"
            "CME/ETF/Spread 三条机构通道本次都取不到。散户信号仅作反向拥挤度参考。"
        )
    else:
        both_neutral = not inst_dirs and not retail_dirs
        if both_neutral:
            verdict = "双方都按兵不动 — 等待新催化"
            detail = "机构与散户立场均中性，无方向性持仓变化。等待宏观或链上新催化打破僵局。"
        elif not inst_dirs:
            verdict = "机构按兵不动，散户有方向 — 看散户拥挤度"
            detail = (
                f"机构（{note_inst}）全体中性，散户（{note_retail}）"
                f"{lean_text(retail_lean)}——散户信号仅作反向拥挤度参考。"
            )
        elif inst_lean == "分化":
            verdict = f"机构内部分歧 — 以通道对立为线索（{note_inst}）"
            detail = (
                f"机构通道分歧（{note_inst}），散户{lean_text(retail_lean)}。"
                "通道对立时以 ETF 现货通道为锚，Spread 作 carry 参考。"
            )
        elif all(s == inst_lean or s == "中性" for s in retail_stances):
            verdict = f"机构与散户同向偏{short_inst[:1]} — 立场一致"
            detail = f"机构（{note_inst}）偏{short_inst}且散户未反向，方向性信号同向。"
        else:
            verdict = f"机构{lean_text(inst_lean)}，散户{lean_text(retail_lean)} — 分歧看定价权"
            detail = (
                f"机构与散户立场不一致：以机构（{note_inst}）定价权为锚，"
                "散户信号仅作反向拥挤度参考。"
            )
    return {
        "inst": {
            "stance": inst_lean,
            "note": note_inst,
            "channels": inst_channels,
        },
        "retail": {
            "stance": retail_lean,
            "note": note_retail,
            "channels": retail_channels,
        },
        "verdict": verdict,
        "detail": detail,
        "bands": {
            "pcr": [PCR_LOW, PCR_HIGH],
            "ls": [LS_LOW, LS_HIGH],
            "basis": BASIS_BAND,
            "taker": [TAKER_LOW, TAKER_HIGH],
        },
        "generator": "rules",
    }


# ── BTC 前瞻雷达（衍生品页；信号来自快照 + CFTC COT） ────────────────────────


def crypto_radar(snap: dict) -> dict:
    """7 信号加权雷达（规则引擎；LLM 预留——_llm_generate 返回 dict 则直接使用）。

    信号权重（缺失信号不纳入评分，合计 95）：ETF 资金流 25（SSRN 2026：唯一有
    次日预测力的信号）/ 基差 carry 20 / CME 机构头寸 15（CFTC 大投机净头寸 4 周
    变化，回退 Coinglass OI 7d）/ 期权牵引 10（Gamma Flip，回退 Max Pain）/
    永续 OI 10 / 散户多空比 10（Coinglass 多空账户比，反向）/ 资金费率 5
    （Presto 2024：无方向预测力，仅年化 ±15% 超出时反向计分）。
    总分 = Σsign(信号)·权重 / Σ权重，映射到 -4..+4。
    """
    llm = _llm_generate("radar")
    if llm:
        return llm

    signals: list[dict] = []
    score = 0.0
    weight_total = 0.0

    def add(
        name: str, weight: int, value: float | None, desc: str, band: str | None = None
    ) -> None:
        nonlocal score, weight_total
        if value is None:
            signals.append(
                {
                    "name": name,
                    "weight": weight,
                    "dir": 0,
                    "desc": desc + "（数据不可用，不计入评分）",
                    "band": band,
                }
            )
            return
        d = 1 if value > 0 else (-1 if value < 0 else 0)
        signals.append(
            {
                "name": name,
                "weight": weight,
                "dir": d,
                "value": round(value, 3),
                "desc": desc,
                "band": band,
            }
        )
        score += d * weight
        weight_total += weight

    perp = (snap.get("perp") or {}).get("BTC") or {}
    opt = snap.get("options_BTC") or {}
    cme = snap.get("cme") or {}

    # CME 机构头寸：CFTC 大投机（leveraged funds）净头寸 4 周变化——OI 是双边
    # 匹配持仓无方向含义，净头寸才有；COT 缺失时回退 Coinglass CME OI 7d 变化
    cme_val: float | None = None
    cme_desc = ""
    cme_band: str | None = None
    cot = _csv("cot/cot.csv")
    if {"BTC_ASSET_L", "BTC_ASSET_S"} <= set(cot.columns):
        net = (cot["BTC_ASSET_L"] - cot["BTC_ASSET_S"]).dropna()
        if len(net) >= 5:
            chg = float(net.iloc[-1]) - float(net.iloc[-5])
            pct = chg / max(abs(float(net.iloc[-5])), 1.0) * 100
            cme_val = pct if abs(pct) >= 10 else 0.0  # ±10% 中性带
            cme_desc = f"CFTC 大投机净头寸 4 周变化 {chg:+,.0f} 张（{pct:+.0f}%）"
            cme_band = "4 周变化 · ±10% 中性带"
    if cme_val is None:
        chg = _chg_nd(_coinglass_series(), _cme_oi)
        if chg is not None:
            cme_val = chg if abs(chg) >= 1 else 0.0
            cme_desc = f"CME OI 7d 变化 {chg:+.1f}%（Coinglass，±1% 中性带）"
            cme_band = "7d 变化 · ±1% 中性带"
    add("CME 机构头寸", 15, cme_val, cme_desc or "CFTC/Coinglass 数据待积累", cme_band)

    # 杠杆风险（资金费率年化；timsun 口径：>30% 高 / >15% 中 / 其余低）
    fr = perp.get("funding_annual") or 0
    lev_risk = "高" if abs(fr * 100) >= 30 else ("中" if abs(fr * 100) >= 15 else "低")
    # 主导力量（timsun 口径：机构增减仓 vs 现货驱动）
    # 拆成「名 / 态」两字段：合成一个长字符串会让展示层只能当大数字值渲染，折行又挤
    if cme_val is None:
        driver_name, driver_state = "现货驱动", "CME 头寸数据待积累"
    else:
        cme_move = "机构增仓" if cme_val > 0 else ("机构减仓" if cme_val < 0 else "头寸稳定")
        driver_name, driver_state = "CME 机构头寸", cme_move

    # 资金费率（Presto 2024：对下一期无方向预测力 → 降权为拥挤度过滤器，
    # 仅年化 ±15% 超出时反向计分）
    funding = perp.get("funding_annual")
    ann_pct = (funding or 0) * 100
    add(
        "资金费率",
        5,
        None if funding is None else (-1.0 if ann_pct >= 15 else (1.0 if ann_pct <= -15 else 0.0)),
        f"Funding {(perp.get('funding_rate') or 0) * 100:.4f}%/8h，"
        f"年化约 {ann_pct:.1f}%（仅年化 ±15% 超出时反向计分）",
    )

    # 基差 carry（Spread = EMA60 − SOFR 判向：>0 机构 carry 有吸引力 → 正分；
    # ±BASIS_BAND 内视为噪声、不计方向）；SOFR 缺失时不计票（绝对基差不减
    # 融资成本，方向含义不同，且结构性为正会恒投多头票）
    basis = cme.get("basis_pct")
    bz = snap.get("basis") or {}
    if bz.get("available"):
        spread_v = bz.get("spread")
        if spread_v is None:
            add("基差 carry", 20, None, f"基差 60d EMA {bz.get('ema60')}%（SOFR 不可用）")
        else:
            add(
                "基差 carry",
                20,
                0.0 if abs(spread_v) < BASIS_BAND else spread_v,
                f"Spread {spread_v:+.2f}% ({bz.get('ema60')}% EMA − SOFR {bz.get('sofr')}%，"
                f"±{BASIS_BAND} 死区)",
            )
    else:
        add(
            "基差 carry",
            20,
            basis,
            f"Spread {basis:.2f}%，CME ${cme.get('fut_price')} vs 现货 ${cme.get('spot')}"
            "（回退口径，0 为界）"
            if basis is not None
            else "CME 基差不可用",
        )

    # 期权牵引（FRL 2026：到期效应由 gamma 暴露驱动，max pain 被证伪）：
    # 现价在 Gamma Flip 上方 → 正 gamma 稳定区计正分；
    # 旧快照无 gex → 回退 Max Pain 距现价
    spot_a = opt.get("spot_anchor")
    gex = opt.get("gex") or {}
    flip = gex.get("gamma_flip")
    if flip and spot_a:
        dist = (spot_a / flip - 1) * 100
        add(
            "期权牵引",
            10,
            1.0 if dist > 0.5 else (-1.0 if dist < -0.5 else 0.0),
            f"Gamma Flip ${flip:,.0f}，现价 {dist:+.1f}%"
            f"（Net GEX {gex.get('net_gex_musd'):,.0f} M/1%）",
        )
    else:
        near_mp = opt.get("near_max_pain")
        mp_dist = (near_mp / spot_a - 1) * 100 if near_mp and spot_a else None
        if mp_dist is None:
            add("期权牵引", 10, None, "GEX/Max Pain 数据不足")
        else:
            add(
                "期权牵引",
                10,
                mp_dist if abs(mp_dist) >= 0.5 else 0.0,
                f"Max Pain ${near_mp:,.0f} 距现价 {mp_dist:+.1f}%（GEX 待积累，回退旧口径）",
            )

    # 永续 OI：OKX BTC 永续 OI 7d 变化（±5% 中性带，大幅增减杠杆才计方向）
    oi_usd = perp.get("oi_usd")
    perp_oi_chg = _chg_nd(_perp_oi_series(), lambda j: j["oi"])
    if perp_oi_chg is None:
        add(
            "永续 OI",
            10,
            None,
            f"OI ${(oi_usd or 0) / 1e9:.1f}B（历史快照不足 7d）" if oi_usd else "永续 OI 不可用",
        )
    else:
        add(
            "永续 OI",
            10,
            perp_oi_chg if abs(perp_oi_chg) >= 5 else 0.0,
            f"永续 OI 7d 变化 {perp_oi_chg:+.1f}%（±5% 中性带）",
        )

    # 散户多空比（Coinglass 全局多空账户比，反向拥挤度：多头账户拥挤 → 负分，
    # 空头账户拥挤 → 正分，中间中性；阈值与对照卡共用 LS_LOW/LS_HIGH）
    lsr = (snap.get("coinglass") or {}).get("ls_ratio") or {}
    ls_ratio = (
        lsr["long_pct"] / lsr["short_pct"] if lsr.get("long_pct") and lsr.get("short_pct") else None
    )
    if ls_ratio is None:
        add("散户多空比", 10, None, "Coinglass 多空账户比不可用")
    else:
        cg_date = (snap.get("coinglass") or {}).get("_date") or ""
        crowd = (
            "多头拥挤，反向信号"
            if ls_ratio >= LS_HIGH
            else ("空头拥挤，反向信号" if ls_ratio <= LS_LOW else "中性带内")
        )
        add(
            "散户多空比",
            10,
            -1.0 if ls_ratio >= LS_HIGH else (1.0 if ls_ratio <= LS_LOW else 0.0),
            f"L/S {ls_ratio:.2f}，约 {lsr['long_pct']:.0f}% 多头"
            f"（Coinglass 全局{cg_date[:4]}-{cg_date[4:6]}-{cg_date[6:]}，{crowd}）"
            if cg_date
            else f"L/S {ls_ratio:.2f}（Coinglass 全局，{crowd}）",
        )

    # ETF 资金流（Farside：5d 净流入，B USD；stale 时不计分）
    # SSRN 2026：解释 21% 日收益变动且 Granger 预测次日 → 雷达里证据最强，权重最高
    etf = snap.get("etf") or {}
    if etf.get("available") and not etf.get("stale"):
        v = etf.get("sum5d_busd")
        add(
            "ETF 资金流",
            25,
            v,
            f"近 5 日净流入 {v:+.2f} B USD（Farside，截至 {etf.get('latest')}）"
            if v is not None
            else "ETF 资金流数据不可用",
        )
    else:
        reason = (
            "超过时效阈值，不纳入方向评分" if etf.get("stale") else "公开免费源未接入（Farside）"
        )
        add("ETF 资金流", 25, None, reason)

    total = round(score / weight_total * 100 / 25) if weight_total else None
    verdict = (
        None
        if total is None
        else ("偏多" if total >= 3 else ("偏空" if total <= -3 else "震荡等待确认"))
    )
    return {
        "total": total,
        "confidence": round(weight_total / 95 * 100) if weight_total else 0,
        "verdict": verdict,
        "structure": "偏多结构"
        if total is not None and total >= 2
        else ("偏空结构" if total is not None and total <= -2 else "现货通道待确认"),
        "lev_risk": lev_risk,
        "driver_name": driver_name,
        "driver_state": driver_state,
        "signals": signals,
    }
