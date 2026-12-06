"""信用市场研判规则引擎 — 复刻 timsun.net/credit 风格的确定性研判生成。

全部结论由本地 CSV 确定性推导，无 LLM 依赖、可测试。数据源：
  fred/volatility.csv      VIX / HY_OAS / IG_OAS（日频）
  fred/credit.csv          BBB/BB/B/CCC OAS 分层 + IG/HY 有效收益率 + SLOOS + 贷款质量
  fred/rates.csv           DGS10 / FEDFUNDS
  fred/liquidity.csv       NFCI / ANFCI / 子指数（周频）
  fred/sentiment.csv       STLFSI4（周频）
  ofr/fsi.csv              OFR 金融压力指数（日频）
  yfinance/asset_prices.csv MOVE / DXY / SPX / KBWB / HYG / LQD（日频快照）

LLM 预留同波动率模块：各 generate_*() 是唯一入口，先尝试 `_llm_generate()`
（当前返回 None = 未启用），None 则回落规则引擎。

输出：
  generate_credit_overview()  总览：OAS 分层 + all-in 成本 + SLOOS + 贷款质量 + 研判
  generate_credit_cds()       CDS：主权代理（10Y UST）+ 银行风险代理（KBWB vs SPX）
  generate_credit_stress()    压力仪表盘：5 分量合成指数 + 跨资产对照 + 历史曲线
"""

from __future__ import annotations

import pandas as pd

from src.analysis_utils import chg_pct as _chg_pct
from src.analysis_utils import chg_prev as _chg_prev
from src.analysis_utils import (
    clean_snapshot,
    read_csv_or_empty,
    release_dates,
    trading_only,
    zone,
)
from src.analysis_utils import latest as _latest
from src.config import ROOT, config
from src.llm import rewrite_sections

FRED_DIR = ROOT / "data" / "fred"

# 分位窗口（交易日）：1Y / 3Y / 10Y，样本不足时用可用历史并标记
W1Y, W3Y, W10Y = 250, 750, 2500
# 压力指数分位窗口：对齐 timsun v2「最长 10 年滚动历史（3650 天），
# 样本不足时按实际可用历史计算」（原 250 天为 v1 口径，审计 P1-⑨）
STRESS_W = 3650

# 压力指数分量权重（与 timsun 一致）
STRESS_WEIGHTS = {"hy": 0.30, "ig": 0.20, "mom": 0.20, "vix": 0.15, "div": 0.15}

# 压力分档（只给语义名；色由前端按名查两档制映射，见 credit/index.astro）
STRESS_ZONES = [
    ("宽松", 0, 30),
    ("中性", 30, 70),
    ("压力", 70, 101),
]


def _read(category: str) -> pd.DataFrame:
    return read_csv_or_empty(ROOT / "data" / "fred" / category / f"{category}.csv")


def _read_yf() -> pd.DataFrame:
    """yfinance 日频快照宽表，已剥掉周末占位行（见 analysis_utils.trading_only）。

    本页所有涨跌幅/分位/动量都按交易日口径算，直接读原文件会把快照续写的
    周末行当观测（credit CDS 页因此把 14 日分歧度算成 9 个交易日）。
    """
    return clean_snapshot(read_csv_or_empty(ROOT / "data" / "yfinance" / "asset_prices.csv"))


def _read_ofr() -> pd.DataFrame:
    return read_csv_or_empty(ROOT / "data" / "ofr" / "fsi.csv")


def _latest_card(
    df: pd.DataFrame, col: str, ndigits: int, scale: float = 1
) -> tuple[dict, pd.Series]:
    """列最新值卡片 {value, as_of} + 清洗后序列；列缺失/全 NaN 时卡片为 {}。"""
    s = df[col].dropna() if col in df else pd.Series(dtype=float)
    if s.empty:
        return {}, s
    return {
        "value": round(float(s.iloc[-1]) * scale, ndigits),
        "as_of": s.index[-1].strftime("%Y-%m-%d"),
    }, s


def _pct(s: pd.Series, window: int, obs: dict | None = None) -> float | None:
    """当前值在序列最近 window 条中的分位 %（0-100）。

    严格小于口径（审计 P1-⑧）：FRED OAS 为整 bp 离散数据、并列值极多，
    用 <= 会把当前值自身及全部并列值计入，虚高 5~18pp；对齐原站用 <。
    """
    s = s.dropna()
    if s.empty:
        return None
    tail = s.tail(window)
    if obs is not None:
        obs["n"] = len(tail)
        obs["full"] = len(tail) >= window
    return round((tail < tail.iloc[-1]).mean() * 100, 1)


def _chg_bp(s: pd.Series, n: int) -> float | None:
    """最近值相对 n 个交易日前的变化（bp）。"""
    pair = _chg_prev(s, n)
    return None if pair is None else round((pair[0] - pair[1]) * 100, 1)


def _latest_date(df: pd.DataFrame) -> str | None:
    """最新观测日（YYYY-MM-DD），空表返回 None。"""
    return df.index.max().strftime("%Y-%m-%d") if len(df) else None


# ── 分位工具（分层 OAS / SLOOS / 贷款质量卡片共用）─────────────────────


def _oas_card(s: pd.Series) -> dict:
    """单条利差序列卡片：当前值 + 1Y/3Y/10Y 分位 + 1 月变化（bp）。"""
    s = s.dropna()
    v = _latest(s)
    if v is None:
        return {}
    p10 = {}
    prev = s[s.index <= s.index[-1] - pd.Timedelta(days=30)]
    return {
        "value": round(v * 100, 1),  # bp
        "as_of": s.index[-1].strftime("%Y-%m-%d"),
        "chg_1m": None if prev.empty else round((v - float(prev.iloc[-1])) * 100, 1),
        "pct_1y": _pct(s, W1Y),
        "pct_3y": _pct(s, W3Y),
        "pct_10y": _pct(s, W10Y, p10),
        "obs": p10["n"],
        "full_10y": p10["full"],
    }


def _oas_hist(s: pd.Series) -> dict:
    """利差日频走势 {dates, values}（bp）：IG / HY 量纲差 ~4 倍，前端分两张图不共 y 轴。"""
    s = s.dropna()
    return {
        "dates": [d.strftime("%Y-%m-%d") for d in s.index],
        "values": [round(float(v) * 100, 1) for v in s],
    }


# ── 总览 ─────────────────────────────────────────────────────────────────


# ── Credit Regime Score ─────────────────────────────────────────────────
# 对齐 timsun.net/credit 的 7 子分合成面板（口径逆向自原站页面数据）：
#   Spread Level      = 0.5*(IG_OAS + HY_OAS) 10Y 分位      （原站 21.6 ≈ (20+23)/2）
#   Spread Momentum   = 50 + HY_OAS 22 日变化bp/2（带符号）  （原站 55：走阔方向为正）
#   Funding Cost      = 0.5*(IG_YIELD + HY_YIELD) 3Y 分位   （原站 70，假设混入 IG）
#   Credit Supply     = max(0, SLOOS C&I 标准净百分比)      （原站 0：-5.7% 放松=
#                       无压力，非数据缺失）
#   Credit Quality    = 5 项逾期/核销率 近 10Y（40 条季度）分位平均（原站 82.1：
#                       87/84/71/95/74 平均 82.2 ✓ 已用本地数据验证 tail(40) 口径）
#   Market Liquidity  = 50 - HYG/LQD 22 日动量%（跌=流动性紧=高分）
#   Cross-Asset       = 0.5*(VIX + HY_OAS) 10Y 分位       （本地 34.0 = (41+27)/2
#                       ≈ 原站 34.8）
# 综合分 = 7 子分等权平均（原站 46.0 = (21.6+55+70+0+82.1+58.8+34.8)/7 ✓ 验证等权）。
# 子分数据不足（<样本下限）时置 None 并降级为可用子分平均；
# 各百分位窗口样本不足时按可用历史计算（同原站降级口径），仅 Market Liquidity
# 要求 ≥23 条以避免单点动量噪声。原站公式细节不公开，数值偏差属可接受口径假设。
REGIME_ZONES = [
    ("宽松", 0, 25),
    ("中性偏松", 25, 50),
    ("中性偏紧", 50, 75),
    ("收紧", 75, 101),
]


def _regime_zone(score: float) -> str:
    for label, lo, hi in REGIME_ZONES:
        if lo <= score < hi:
            return label
    return REGIME_ZONES[-1][0]


def _regime_score(df_vol: pd.DataFrame, df_cr: pd.DataFrame, df_yf: pd.DataFrame) -> dict:
    """7 子分 Credit Regime Score 合成（口径见模块注释，高分 = 更大信用压力）。"""
    hy = df_vol["HY_OAS"].dropna() if "HY_OAS" in df_vol else pd.Series(dtype=float)
    ig = df_vol["IG_OAS"].dropna() if "IG_OAS" in df_vol else pd.Series(dtype=float)
    vix = df_vol["VIX"].dropna() if "VIX" in df_vol else pd.Series(dtype=float)

    def _liq_mom(col: str) -> float | None:
        s = df_yf[col].dropna() if col in df_yf else pd.Series(dtype=float)
        chg = _chg_pct(s, 22)
        if chg is None:
            return None
        return round(min(100, max(0, 50 - chg * 10)), 1)

    # 各子分
    spread_level = None
    p_ig, p_hy = _pct(ig, W10Y), _pct(hy, W10Y)
    if p_ig is not None and p_hy is not None:
        spread_level = round((p_ig + p_hy) / 2, 1)

    spread_mom = None
    if (chg := _chg_bp(hy, 22)) is not None:
        spread_mom = round(min(100, max(0, 50 + chg / 2)), 1)

    funding = None
    fy, iy = None, None
    if "HY_YIELD" in df_cr:
        fy = _pct(df_cr["HY_YIELD"].dropna(), W3Y)
    if "IG_YIELD" in df_cr:
        iy = _pct(df_cr["IG_YIELD"].dropna(), W3Y)
    if fy is not None and iy is not None:
        funding = round((fy + iy) / 2, 1)

    supply = None
    if "SLOOS_CI_STD" in df_cr:
        v = _latest(df_cr["SLOOS_CI_STD"])
        supply = round(max(0.0, v), 1) if v is not None else None

    quality = None
    q_cols = ["DELINQ_CI", "DELINQ_CRE", "DELINQ_CC", "CHGOFF_BUS", "CHGOFF_CONS"]
    q_pcts = [_pct(df_cr[c].dropna(), 40) for c in q_cols if c in df_cr]
    if len(q_pcts) == len(q_cols) and all(p is not None for p in q_pcts):
        quality = round(sum(q_pcts) / len(q_pcts), 1)

    liq = None
    l_hyg, l_lqd = _liq_mom("HYG"), _liq_mom("LQD")
    if l_hyg is not None and l_lqd is not None:
        liq = round((l_hyg + l_lqd) / 2, 1)

    cross = None
    p_vix = _pct(vix, W10Y)
    if p_vix is not None and p_hy is not None:
        cross = round((p_vix + p_hy) / 2, 1)

    comps = [
        ("spread_level", "Spread Level", spread_level),
        ("spread_mom", "Spread Momentum", spread_mom),
        ("funding_cost", "Funding Cost", funding),
        ("credit_supply", "Credit Supply", supply),
        ("credit_quality", "Credit Quality", quality),
        ("market_liq", "Market Liquidity", liq),
        ("cross_asset", "Cross-Asset Confirmation", cross),
    ]
    values = [v for _, _, v in comps if v is not None]
    total = round(sum(values) / len(values), 1) if values else None
    label = _regime_zone(total) if total is not None else "—"

    return {
        "score": total,
        "regime": label,
        "components": [{"key": k, "name": n, "value": v} for k, n, v in comps],
        "missing": [n for _, n, v in comps if v is None],
    }


def _liq_etf_cards(df_yf: pd.DataFrame) -> dict:
    """市场流动性代理：HYG / LQD 价格 + 成交量（存量 CSV 无 volume 列时容忍）。"""
    out = {}
    for key, col in [("hyg", "HYG"), ("lqd", "LQD")]:
        card, _ = _latest_card(df_yf, col, 2)
        if card:
            vcol = f"{col}_volume"
            v = _latest(df_yf[vcol]) if vcol in df_yf else None
            out[key] = {**card, "volume": round(v) if v is not None else None}
    return out


def overview(
    df_vol: pd.DataFrame,
    df_cr: pd.DataFrame,
    df_rates: pd.DataFrame,
    df_liq: pd.DataFrame,
    df_sent: pd.DataFrame,
    df_ofr: pd.DataFrame,
    df_yf: pd.DataFrame,
) -> dict:
    ig = _oas_card(df_vol["IG_OAS"]) if "IG_OAS" in df_vol else {}
    hy = _oas_card(df_vol["HY_OAS"]) if "HY_OAS" in df_vol else {}
    hy_ig = {}
    if hy and ig:
        diff = (df_vol["HY_OAS"] - df_vol["IG_OAS"]).dropna()
        d = _oas_card(diff)
        hy_ig = {
            "value": d["value"],
            "as_of": d["as_of"],
            "pct_1y": d["pct_1y"],
            "pct_3y": d["pct_3y"],
            "pct_10y": d["pct_10y"],
        }

    # 各明细行的发布时间（FRED 系列 → last_updated 日期）
    rel = release_dates(FRED_DIR)
    sid = {m: s for cat in config.fred_series.values() for m, s in cat.items()}

    def _rel(metric: str) -> str:
        return (rel.get(sid.get(metric, "")) or "")[:10]

    # OAS 分层表
    layers = []
    for name, col in [
        ("IG", "IG_OAS"),
        ("BBB", "BBB_OAS"),
        ("HY", "HY_OAS"),
        ("BB", "BB_OAS"),
        ("B", "B_OAS"),
        ("CCC", "CCC_OAS"),
    ]:
        if col == "IG_OAS":
            layers.append({**ig, "name": name})
        elif col == "HY_OAS":
            layers.append({**hy, "name": name})
        elif col in df_cr:
            c = _oas_card(df_cr[col])
            layers.append({**c, "name": name})
        if layers:
            layers[-1]["released"] = _rel(col)
    spread_ccbb = _spread(df_cr, "CCC_OAS", "BB_OAS", "CCC − BB")
    # IG_OAS 存在 volatility.csv（df_vol），BBB_OAS 在 credit.csv：先对齐再作差
    if "BBB_OAS" in df_cr and "IG_OAS" in df_vol:
        spread_bbig = _spread(
            df_cr[["BBB_OAS"]].join(df_vol[["IG_OAS"]], how="outer"),
            "BBB_OAS",
            "IG_OAS",
            "BBB − IG",
        )
    else:
        spread_bbig = {}

    # All-in 融资成本
    funding = {}
    for key, col in [("ig", "IG_YIELD"), ("hy", "HY_YIELD")]:
        card, _ = _latest_card(df_cr, col, 1, scale=100)
        if card:
            card["released"] = _rel(col)
            funding[key] = card
    ff = _latest(df_rates["FEDFUNDS"]) if "FEDFUNDS" in df_rates else None
    d10 = _latest(df_rates["DGS10"]) if "DGS10" in df_rates else None
    if funding.get("hy"):
        hv = funding["hy"]["value"]
        if ff is not None:
            funding["hy_ff"] = round(hv - ff * 100, 1)
        if d10 is not None:
            funding["hy_10y"] = round(hv - d10 * 100, 1)

    # SLOOS（季度）
    sloos = []
    for name, col in [
        ("C&I 贷款标准", "SLOOS_CI_STD"),
        ("C&I 贷款需求", "SLOOS_CI_DEM"),
        ("CRE 贷款标准", "SLOOS_CRE_STD"),
        ("消费贷款标准", "SLOOS_CC_STD"),
    ]:
        card, _ = _latest_card(df_cr, col, 1)
        if card:
            # DRTSCREL 等停更系列：最新观测早于 2020 则当前值置空，
            # 避免拿 2013 年旧数据冒充最新
            if card["as_of"] < "2020-01-01":
                card["value"] = None
            sloos.append({"name": name, **card, "released": _rel(col)})

    # 贷款质量（季度，滞后但硬）
    quality = []
    for name, col in [
        ("C&I 逾期率", "DELINQ_CI"),
        ("CRE 逾期率", "DELINQ_CRE"),
        ("信用卡逾期率", "DELINQ_CC"),
        ("商业贷款核销率", "CHGOFF_BUS"),
        ("消费贷款核销率", "CHGOFF_CONS"),
    ]:
        card, s = _latest_card(df_cr, col, 2)
        if card:
            p10 = {}
            quality.append(
                {
                    "name": name,
                    **card,
                    "pct_10y": _pct(s, W10Y, p10),
                    "obs": p10["n"],
                    "full_10y": p10["full"],
                    "released": _rel(col),
                }
            )

    # 金融条件
    fincond = {}
    for key, df_src, col in [
        ("nfci", df_liq, "NFCI"),
        ("anfci", df_liq, "ANFCI"),
        ("nfci_risk", df_liq, "NFCIRISK"),
        ("nfci_credit", df_liq, "NFCICREDIT"),
        ("nfci_leverage", df_liq, "NFCILEVERAGE"),
        ("stlfsi", df_sent, "STLFSI4"),
        ("ofr_fsi", df_ofr, "OFR_FSI"),
    ]:
        card, _ = _latest_card(df_src, col, 3)
        if card:
            fincond[key] = {**card, "released": _rel(col)}

    # 市场流动性代理：HYG / LQD 价格 + 成交量
    liq_etf = _liq_etf_cards(df_yf)

    return {
        "regime": _regime_score(df_vol, df_cr, df_yf),
        "ig": ig,
        "hy": hy,
        "hy_ig": hy_ig,
        "spread_hist": {
            "ig": _oas_hist(df_vol["IG_OAS"]) if "IG_OAS" in df_vol else {},
            "hy": _oas_hist(df_vol["HY_OAS"]) if "HY_OAS" in df_vol else {},
        },
        "layers": layers,
        "spreads": {"ccc_bb": spread_ccbb, "bbb_ig": spread_bbig, "hy_ig": hy_ig},
        "funding": funding,
        "sloos": sloos,
        "quality": quality,
        "fincond": fincond,
        "liq_etf": liq_etf,
        "signals": _overview_signals(hy, funding, sloos, fincond),
    }


def household_quality(df: pd.DataFrame) -> list[dict]:
    """纽约联储/Equifax 家庭债务口径，与商业银行贷款质量分行展示。"""
    rows = []
    for name, col in [
        ("信用卡严重逾期率（90+ 天）", "CREDIT_CARD_90PLUS_DELINQ_PCT"),
        ("信用卡新增逾期（30+ 天，四季流量）", "CREDIT_CARD_30PLUS_FLOW_4Q_SUM_PCT"),
    ]:
        card, series = _latest_card(df, col, 2)
        if not card:
            continue
        obs: dict = {}
        prev = _chg_prev(series, 1)
        rows.append(
            {
                "name": name,
                **card,
                "source": "NY Fed / Equifax",
                "chg_pp": round(prev[0] - prev[1], 2) if prev else None,
                "pct_10y": _pct(series, 40, obs),
                "obs": obs["n"],
                "full_10y": obs["full"],
                "released": "",
            }
        )
    return rows


def _spread(df: pd.DataFrame, a: str, b: str, name: str) -> dict:
    if a not in df or b not in df:
        return {}
    diff = (df[a] - df[b]).dropna()
    c = _oas_card(diff)
    if not c:
        return {}
    return {"name": name, **c, "as_of": c["as_of"]}


def _overview_signals(hy: dict, funding: dict, sloos: list[dict], fincond: dict) -> dict:
    """三段式研判：What changed / Why it matters / What to watch next。

    对齐原站 timsun.net/credit 的 AI 分析框架（rule-based · no direct price
    forecast），全部由规则确定性生成。"""
    std = next((s for s in sloos if "标准" in s["name"]), None) if sloos else None
    hy_p = hy.get("pct_10y") if hy else None

    # ── What changed：最新事实 ──
    changed: list[str] = []
    hy_yield = funding["hy"]["value"] / 100 if funding.get("hy") else None
    if hy:
        # 水平值与分位不复述（上方 .oas-card 已给 HY OAS 值 + 1Y/3Y/10Y 分位），
        # 「发生了什么变化」只说变化
        chg = hy.get("chg_1m")
        changed.append(
            f"HY OAS 近 1 个月{'走扩' if chg >= 0 else '收窄'} {abs(chg):.0f}bp"
            if chg is not None
            else "HY OAS 无近 1 个月变化数据"
        )
    if hy_yield is not None:
        changed.append(f"HY 有效收益率 {hy_yield:.2f}%")
    if std:
        dirn = "收紧" if std["value"] > 0 else ("放松" if std["value"] < 0 else "持平")
        changed.append(f"SLOOS 银行信贷标准净百分比 {std['value']:+.1f}%（{dirn}）")
    what_changed = "；".join(changed) + "。" if changed else "信用数据缺失。"

    # ── Why it matters：解读 ──
    why_parts: list[str] = []
    if hy_yield is not None:
        why_parts.append(f"企业融资的绝对成本仍处于高位（HY all-in yield {hy_yield:.2f}%）")
    if hy_p is not None and hy_p < 30:
        why_parts.append("利差水位偏低，尾部风险定价不足")
    if std:
        if std["value"] > 0:
            why_parts.append("银行信贷正在收紧，企业融资可得性恶化")
        elif std["value"] < 0:
            why_parts.append("银行信贷未确认系统性收紧")
    if why_parts:
        why = "，".join(why_parts) + "。"
    else:
        why = "信用数据不足以形成判断。"
    if std and std["value"] > 0 and funding.get("hy"):
        why += "融资成本高位叠加银行收紧，估值端先承压。"
    elif why_parts and std and std["value"] <= 0:
        why += "信用端未确认压力时，风险偏好暂有支撑。"

    # ── What to watch next：前瞻 ──
    watch: list[str] = []
    if std:
        if std["value"] > 0:
            watch.append(f"SLOOS 是否继续确认银行收紧（当前 {std['value']:+.1f}%）")
        elif std["value"] < 0:
            watch.append(f"SLOOS 是否转正确认银行收紧（当前 {std['value']:+.1f}% 放松）")
        else:
            watch.append("SLOOS 是否转正确认银行收紧（当前持平）")
    nf = fincond.get("nfci")
    if nf:
        watch.append(f"NFCI 是否从 {nf['value']:+.2f} 附近上行")
    if hy_p is not None and hy_p >= 30:
        watch.append(f"HY OAS 分位是否从 {hy_p:.0f}% 继续上行")
    if watch:
        what_to_watch = (
            "下一步看 "
            + "、".join(watch[:-1])
            + ("，以及 " if len(watch) > 1 else "")
            + watch[-1]
            + "。"
        )
    else:
        what_to_watch = "下一步看 SLOOS 与 HY OAS 是否延续当前方向。"

    return {
        "framework": "What changed / Why it matters / What to watch next",
        "what_changed": what_changed,
        "why_it_matters": why,
        "what_to_watch": what_to_watch,
    }


# ── CDS 专题 ─────────────────────────────────────────────────────────────


def cds(df_rates: pd.DataFrame, df_yf: pd.DataFrame) -> dict:
    out = {}
    # 主权 CDS 代理：10Y UST 收益率
    s10 = df_rates["DGS10"].dropna() if "DGS10" in df_rates else pd.Series(dtype=float)
    v10 = _latest(s10)
    if v10 is not None:
        out["sovereign"] = {
            "value": round(v10 * 100, 2),
            # DGS10 本身是百分数，×100 后存的是 bp（5.24% → 524.0）。
            # 不带单位字段时，下一个消费者会当它是 % 再乘一次 100。
            "unit": "bp",
            "as_of": s10.index[-1].strftime("%Y-%m-%d"),
        }

    # 银行系统风险代理：KBWB vs SPX 14 个交易日收益偏离
    # 这里再过一道 trading_only：_read_yf() 已洗过，但 cds() 也被测试/脚本直接
    # 喂原始快照调用——口径守在算数的地方，不靠调用方记得洗。
    for col in ("KBWB", "SPX"):
        if col not in df_yf:
            return out
    kb = trading_only(df_yf["KBWB"])
    sp = trading_only(df_yf["SPX"])
    days = min(14, max(1, min(len(kb), len(sp)) - 1))
    if days >= 1:
        kb_chg = _chg_pct(kb, days)
        sp_chg = _chg_pct(sp, days)
        if kb_chg is not None and sp_chg is not None:
            out["bank"] = {
                "divergence": round(kb_chg - sp_chg, 2),
                # unit 说的是本卡片的头条值 divergence：两个涨跌幅之差 = 百分点（pp）；
                # kbwb_chg / spx_chg 则是 %。前端不再硬编码单位文案。
                # （原先下发 "pct"，与上方注释矛盾：-5.84 渲染成「-5.84pct」）
                "unit": "pp",
                "kbwb_chg": kb_chg,
                "spx_chg": sp_chg,
                "days": days,
                # 快照末点日期：前端标注，避免停更时用户当成近期行情
                "as_of": kb.index[-1].strftime("%Y-%m-%d"),
            }
            # 近 30 个交易日归一化序列（起点 = 100），供双线图。
            # 窗口是「交易日」而不是日历日：周末占位行已在上面剥掉，否则标称 30 日
            # 只画得出 20 个交易日，且 1/3 的线是水平假台阶。
            n = min(30, len(kb), len(sp))
            kb_t = kb.tail(n)
            sp_t = sp.tail(n)
            base = min(kb_t.index[0], sp_t.index[0])
            kb_t = kb[kb.index >= base]
            sp_t = sp[sp.index >= base]
            idx = kb_t.index.union(sp_t.index)
            # 不回灌 ffill：缺值就留 null（图上断开），把停牌日画成平线是造假数据
            kb_n = kb_t.reindex(idx)
            sp_n = sp_t.reindex(idx)
            first_kb = kb_n.dropna().iloc[0] if not kb_n.dropna().empty else None
            first_sp = sp_n.dropna().iloc[0] if not sp_n.dropna().empty else None
            if first_kb and first_sp:
                out["bank"]["chart"] = {
                    "dates": [d.strftime("%Y-%m-%d") for d in idx],
                    # 归一化起点：前端写「起于 {base_date} = 100」，否则读者不知道
                    # 谁 = 100、也不知道从哪天算起
                    "base_date": idx[0].strftime("%Y-%m-%d"),
                    "trading_days": len(idx),
                    "kbwb": [
                        round(float(v / first_kb * 100), 2) if pd.notna(v) else None for v in kb_n
                    ],
                    "spx": [
                        round(float(v / first_sp * 100), 2) if pd.notna(v) else None for v in sp_n
                    ],
                }
    return out


# ── 信用压力仪表盘 ────────────────────────────────────────────────────────


def _rolling_pct(s: pd.Series, window: int, min_periods: int = 60) -> pd.Series:
    """滚动分位序列：每个时点相对前 window 条的分位（0-100）。"""
    s = s.dropna()
    if len(s) < min_periods:
        return pd.Series(dtype=float)
    return s.rolling(window, min_periods=min_periods).apply(
        lambda x: (x < x[-1]).mean() * 100, raw=True
    )


def stress(
    df_vol: pd.DataFrame,
    df_rates: pd.DataFrame,
    df_yf: pd.DataFrame,
    df_fx: pd.DataFrame,
) -> dict:
    hy = df_vol["HY_OAS"].dropna() if "HY_OAS" in df_vol else pd.Series(dtype=float)
    ig = df_vol["IG_OAS"].dropna() if "IG_OAS" in df_vol else pd.Series(dtype=float)
    vix = df_vol["VIX"].dropna() if "VIX" in df_vol else pd.Series(dtype=float)

    # 当前分量（分位窗口 STRESS_W，对齐 timsun 365 天）
    hy_pct = _pct(hy, STRESS_W) or 0
    ig_pct = _pct(ig, STRESS_W) or 0
    vix_pct = _pct(vix, STRESS_W) or 0
    chg = _chg_bp(hy, 22)  # 30 天 ≈ 22 交易日
    mom = round(min(100, max(0, (chg or 0) / 2)), 1)  # ±200bp 满量程
    div = round(abs(hy_pct - vix_pct), 1)
    comp = round(
        STRESS_WEIGHTS["hy"] * hy_pct
        + STRESS_WEIGHTS["ig"] * ig_pct
        + STRESS_WEIGHTS["mom"] * mom
        + STRESS_WEIGHTS["vix"] * vix_pct
        + STRESS_WEIGHTS["div"] * div,
        1,
    )
    zone_name = zone(comp, STRESS_ZONES)

    components = [
        {
            "key": "hy",
            "name": "HY OAS 百分位",
            "weight": 30,
            "value": hy_pct,
            "raw": round(float(hy.iloc[-1]) * 100, 1) if not hy.empty else None,
            "unit": "bp",
        },
        {
            "key": "ig",
            "name": "IG OAS 百分位",
            "weight": 20,
            "value": ig_pct,
            "raw": round(float(ig.iloc[-1]) * 100, 1) if not ig.empty else None,
            "unit": "bp",
        },
        {
            "key": "mom",
            "name": "HY 30 天变化速率",
            "weight": 20,
            "value": mom,
            "raw": chg,
            "unit": "bp",
        },
        {
            "key": "vix",
            "name": "VIX 百分位",
            "weight": 15,
            "value": vix_pct,
            "raw": round(float(vix.iloc[-1]), 2) if not vix.empty else None,
            "unit": "",
        },
        {
            "key": "div",
            "name": "股信用背离度",
            "weight": 15,
            "value": div,
            "raw": round(abs(hy_pct - vix_pct), 1),
            "unit": "",
        },
    ]

    # 跨资产对照（百分位 + 与 HY 偏离）
    cross = [{"metric": "HY OAS", "pct": hy_pct, "dev": 0.0, "note": "主指标"}]
    for metric, s, note in [
        ("VIX", vix, "股市 vs 信用"),
        (
            "MOVE",
            df_yf["MOVE"].dropna() if "MOVE" in df_yf else pd.Series(dtype=float),
            "利率波动 vs 信用",
        ),
        (
            "DXY",
            df_fx["DXY"].dropna() if "DXY" in df_fx else pd.Series(dtype=float),
            "美元 vs 信用",
        ),
        (
            "10Y UST",
            df_rates["DGS10"].dropna() if "DGS10" in df_rates else pd.Series(dtype=float),
            "无风险 vs 信用",
        ),
    ]:
        p = _pct(s, STRESS_W) or 0
        cross.append(
            {
                "metric": metric,
                "pct": p,
                "dev": round(p - hy_pct, 1),
                "note": note,
                "obs": len(s.dropna()),
            }
        )

    # 历史合成指数（近 2 年，滚动分位）
    hist = None
    if not hy.empty and not ig.empty and not vix.empty:
        h = _rolling_pct(hy, STRESS_W)
        i = _rolling_pct(ig, STRESS_W)
        v = _rolling_pct(vix, STRESS_W)
        m = hy.diff(22) / 2 * 100  # 动量分量
        m = m.clip(0, 100)
        aligned = pd.concat(
            [h.rename("hy"), i.rename("ig"), v.rename("vix"), m.rename("mom")],
            axis=1,
            join="inner",
        ).dropna()
        if not aligned.empty:
            d = (aligned["hy"] - aligned["vix"]).abs()  # 背离
            comp_series = (
                0.30 * aligned["hy"]
                + 0.20 * aligned["ig"]
                + 0.20 * aligned["mom"]
                + 0.15 * aligned["vix"]
                + 0.15 * d
            )
            comp_series = comp_series.tail(500)
            hist = {
                "dates": [d_.strftime("%Y-%m-%d") for d_ in comp_series.index],
                "values": [round(float(v_), 1) for v_ in comp_series],
            }

    return {
        "composite": comp,
        "zone": zone_name,
        "components": components,
        "cross": cross,
        "history": hist,
        "as_of": _latest_date(df_vol),
    }


# ── 欧元区主权利差（CNBC 日频，非 FRED 源）──────────────────────────────
# 数据在 data/euro_sovereign/yields.csv（src/fetchers/euro_sovereign_fetcher.py）。
# 与 credit 其余读数的差别只在数据源：欧洲官方体系没有分国日频 10Y（Eurostat /
# ECB 只有欧元区聚合，Bundesbank / BdI 端点冻结或上登录墙），口径差异写页面注脚。
EURO_SPREADS = {"FR": "法国 OAT", "IT": "意大利 BTP", "ES": "西班牙 Bono"}


def euro_sovereign(df: pd.DataFrame) -> dict:
    """各国 10Y 减德国 Bund 的利差（bp，与收益率 % ×100 等价）+ 当前值/分位/1 月变化。"""
    df = df.dropna(subset=["DE"]).sort_index()
    if df.empty:
        return {}
    cards: dict[str, dict] = {}
    series: dict[str, list] = {}
    for code, name in EURO_SPREADS.items():
        if code not in df.columns:
            continue
        spread = (df[code] - df["DE"]).dropna()
        if spread.empty:
            continue
        # 序列与日期轴等长（某国缺值留 None → 前端断线，不 ffill 造假台阶）
        series[code] = [
            None if pd.isna(v) else round(float(v) * 100, 1) for v in (df[code] - df["DE"])
        ]
        cards[code] = {
            "name": name,
            "yield": None if pd.isna(df[code].iloc[-1]) else round(float(df[code].iloc[-1]), 3),
            "value": round(float(spread.iloc[-1]) * 100, 1),
            "chg_1m": _chg_bp(spread, 21),
            "pct_1y": _pct(spread, W1Y),
            "pct_3y": _pct(spread, W3Y),
        }
    if not cards:
        return {}
    bund = df["DE"]
    return {
        "as_of": df.index[-1].strftime("%Y-%m-%d"),
        "start": df.index[0].strftime("%Y-%m-%d"),
        "dates": [d.strftime("%Y-%m-%d") for d in df.index],
        "series": series,
        "cards": cards,
        "bund": {"value": round(float(bund.iloc[-1]), 3), "chg_1m": _chg_bp(bund, 21)},
    }


def generate_euro_sovereign() -> dict:
    df = read_csv_or_empty(ROOT / "data" / "euro_sovereign" / "yields.csv")
    if df.empty or "DE" not in df.columns:
        return {"error": "euro_sovereign/yields.csv 缺失，先运行 ./bin/fetch_euro_sovereign"}
    return euro_sovereign(df)


# ── LLM 改写 + 统一入口 ──────────────────────────────────────────────────

_CREDIT_PROMPT_HINT = """\
这是美股宏观研究站「观澜台」的信用市场三段式研判（发生了什么变化 / 为什么重要 / 下一步看什么）。
要求：
1. 三段各自紧扣标题定位，把 HY/IG 利差、实际融资成本（all-in yield）、
   SLOOS 银行信贷标准与金融条件串成清晰因果；
2. 保留输入中的所有关键读数与方向判断，不复述上方卡片已单独展示的静态分位表，不给出买卖建议；
3. 严禁编造输入事实之外的任何数字。"""

_CREDIT_SIGNAL_KEYS = (
    ("what_changed", "发生了什么变化"),
    ("why_it_matters", "为什么重要"),
    ("what_to_watch", "下一步看什么"),
)


def _llm_rewrite_signals(sig: dict, facts: dict) -> tuple[dict, str]:
    """将信用三段研判交给 LLM 受控改写，失败回落规则底稿。"""
    secs = [
        {"title": title, "body": sig[key]} for key, title in _CREDIT_SIGNAL_KEYS if sig.get(key)
    ]
    if len(secs) != len(_CREDIT_SIGNAL_KEYS):
        return sig, "rules"
    rew, gen = rewrite_sections("credit", secs, _CREDIT_PROMPT_HINT, facts=facts)
    merged = {**sig}
    for (key, _), item in zip(_CREDIT_SIGNAL_KEYS, rew):
        merged[key] = item["body"]
    return merged, gen


def generate_credit_overview() -> dict:
    df_vol, df_cr, df_rates = _read("volatility"), _read("credit"), _read("rates")
    df_liq, df_sent = _read("liquidity"), _read("sentiment")
    df_ofr, df_yf = _read_ofr(), _read_yf()
    if df_vol.empty or "HY_OAS" not in df_vol:
        return {"error": "fred/volatility.csv 缺 HY_OAS，先运行 ./bin/fetch_fred"}
    out = overview(df_vol, df_cr, df_rates, df_liq, df_sent, df_ofr, df_yf)
    household = read_csv_or_empty(ROOT / "data" / "nyfed_household" / "household_credit.csv")
    out["household_quality"] = household_quality(household)
    as_of = _latest_date(df_vol)
    out["as_of"] = as_of
    sig, gen = _llm_rewrite_signals(
        out["signals"],
        {"as_of": as_of, "regime": (out.get("regime") or {}).get("label")},
    )
    out["signals"] = sig
    out["generator"] = gen
    return out


def generate_credit_cds() -> dict:
    df_rates, df_yf = _read("rates"), _read_yf()
    if df_rates.empty or "DGS10" not in df_rates:
        return {"error": "fred/rates.csv 缺 DGS10，先运行 ./bin/fetch_fred"}
    out = cds(df_rates, df_yf)
    out["generator"] = "rules"
    out["as_of"] = _latest_date(df_rates)
    return out


def generate_credit_stress() -> dict:
    df_vol, df_rates, df_yf = _read("volatility"), _read("rates"), _read_yf()
    df_fx = _read("fx")
    if df_vol.empty or "HY_OAS" not in df_vol:
        return {"error": "fred/volatility.csv 缺 HY_OAS，先运行 ./bin/fetch_fred"}
    out = stress(df_vol, df_rates, df_yf, df_fx)
    out["generator"] = "rules"
    return out


if __name__ == "__main__":
    # 自检：跑通 + 打印渲染结果
    import json

    for fn in (generate_credit_overview, generate_credit_cds, generate_credit_stress):
        out = fn()
        print(json.dumps(out, ensure_ascii=False, indent=1)[:1200])
        print("─" * 40)
