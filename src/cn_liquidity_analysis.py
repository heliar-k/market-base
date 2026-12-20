from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.analysis_utils import (
    clean_series,
    read_csv_or_empty,
    round_opt,
    series_pairs,
    value_days_ago,
)
from src.config import ROOT

SHIBOR_SPEC = [
    ("shibor_on", "O/N"),
    ("shibor_1w", "1W"),
    ("shibor_2w", "2W"),
    ("shibor_1m", "1M"),
    ("shibor_3m", "3M"),
    ("shibor_6m", "6M"),
    ("shibor_9m", "9M"),
    ("shibor_1y", "1Y"),
]


def generate_cn_liquidity(root: Path = ROOT) -> dict[str, object]:
    ib = read_csv_or_empty(root / "data/china/liquidity/interbank_rates.csv")
    omo = read_csv_or_empty(root / "data/china/liquidity/pbc_omo.csv")

    if ib.empty and omo.empty:
        return {"generator": "rules", "as_of": None, "cards": {}, "signals": [], "summary_line": ""}

    fdr001 = clean_series(ib, "fdr001")
    fdr007 = clean_series(ib, "fdr007")
    fr007 = clean_series(ib, "fr007")
    shibor_1w = clean_series(ib, "shibor_1w")
    shibor_3m = clean_series(ib, "shibor_3m")
    lpr_1y = clean_series(ib, "lpr_1y")
    lpr_5y = clean_series(ib, "lpr_5y")

    omo_7d_rate = clean_series(omo, "omo_7d_rate")
    omo_on_rate = clean_series(omo, "omo_on_rate")
    if not omo_7d_rate.empty:
        policy_rate = float(omo_7d_rate.iloc[-1])
        policy_label = "7天逆回购"
        policy_series = omo_7d_rate
    elif not omo_on_rate.empty:
        policy_rate = float(omo_on_rate.iloc[-1])
        policy_label = "隔夜逆回购"
        policy_series = omo_on_rate
    else:
        policy_rate = None
        policy_label = "逆回购"
        policy_series = pd.Series(dtype="float64")

    layering_bp = (fr007 - fdr007).dropna() * 100.0
    term_bp = (shibor_3m - fdr007).dropna() * 100.0

    fdr007_cur = float(fdr007.iloc[-1]) if not fdr007.empty else None
    fdr007_ma5 = float(fdr007.tail(5).mean()) if len(fdr007) >= 5 else fdr007_cur
    fdr_vs_policy_bp = (
        round((fdr007_ma5 - policy_rate) * 100.0, 1)
        if fdr007_ma5 is not None and policy_rate is not None
        else None
    )
    layer_cur = float(layering_bp.iloc[-1]) if not layering_bp.empty else None
    lpr_1y_cur = float(lpr_1y.iloc[-1]) if not lpr_1y.empty else None
    lpr_5y_cur = float(lpr_5y.iloc[-1]) if not lpr_5y.empty else None

    shibor_curve: list[dict[str, object]] = []
    for col, label in SHIBOR_SPEC:
        s = clean_series(ib, col)
        cur = float(s.iloc[-1]) if not s.empty else None
        m1 = value_days_ago(s, 30)
        shibor_curve.append(
            {
                "tenor": label,
                "latest": round_opt(cur, 4),
                "m1": round_opt(m1, 4),
                "chg_1m_bp": (
                    round_opt((cur - m1) * 100.0, 1) if cur is not None and m1 is not None else None
                ),
            }
        )

    omo_rows: list[dict[str, object]] = []
    omo_net_5d = None
    omo_latest_net = None
    if not omo.empty:
        for dt, row in omo.tail(30).iterrows():
            omo_rows.append(
                {
                    "date": dt.strftime("%Y-%m-%d"),
                    "rate_7d": round_opt(row.get("omo_7d_rate"), 2),
                    "rate_on": round_opt(row.get("omo_on_rate"), 2),
                    "total_100m_cny": round_opt(row.get("omo_total_100m_cny"), 1),
                    "maturity_100m_cny": round_opt(row.get("omo_maturity_100m_cny"), 1),
                    "net_100m_cny": round_opt(row.get("omo_net_100m_cny"), 1),
                }
            )
        net_s = clean_series(omo, "omo_net_100m_cny")
        if not net_s.empty:
            omo_latest_net = round(float(net_s.iloc[-1]), 1)
            omo_net_5d = round(float(net_s.tail(5).sum()), 1)

    signals: list[dict[str, str]] = []
    if fdr007_cur is not None:
        stance = (
            "银行间资金面宽松，资金价格低于或贴近政策锚"
            if fdr_vs_policy_bp is not None and fdr_vs_policy_bp <= 5
            else (
                "银行间资金面偏紧，短端利率高于政策锚"
                if fdr_vs_policy_bp is not None and fdr_vs_policy_bp >= 15
                else "银行间资金价格处于中性区间"
            )
        )
        policy_txt = (
            f"相对{policy_label}利率（{policy_rate:.2f}%）利差 {fdr_vs_policy_bp:+.1f}bp；"
            if policy_rate is not None and fdr_vs_policy_bp is not None
            else ""
        )
        signals.append(
            {
                "title": "资金面与政策走廊",
                "text": (
                    f"FDR007 最新 {fdr007_cur:.3f}%（5日均值 {fdr007_ma5:.3f}%），"
                    f"{policy_txt}{stance}。"
                ),
            }
        )
    if layer_cur is not None:
        stress = (
            "非银机构融资分层扩大，存在跨月/跨季摩擦"
            if layer_cur >= 25
            else ("非银分层极低，流动性传导顺畅" if layer_cur <= 10 else "非银融资溢价处于常态")
        )
        signals.append(
            {
                "title": "非银流动性分层",
                "text": f"FR007 − FDR007 利差报 {layer_cur:.1f}bp，{stress}。",
            }
        )
    if omo_net_5d is not None:
        lpr_tail = (
            f"；1Y / 5Y LPR 维持 {lpr_1y_cur}% / {lpr_5y_cur}%。"
            if lpr_1y_cur is not None and lpr_5y_cur is not None
            else "。"
        )
        signals.append(
            {
                "title": "公开市场操作节奏",
                "text": (
                    f"央行最新单日逆回购净投放 {omo_latest_net:+.0f} 亿元，"
                    f"近 5 个交易日累计净投放 {omo_net_5d:+.0f} 亿元{lpr_tail}"
                ),
            }
        )

    dates = []
    if not ib.empty:
        dates.append(ib.index[-1].strftime("%Y-%m-%d"))
    if not omo.empty:
        dates.append(omo.index[-1].strftime("%Y-%m-%d"))
    as_of = max(dates) if dates else None

    summary_line = (
        f"FDR007 报 {fdr007_cur:.2f}%，FR007−FDR007 分层 {layer_cur:.0f}bp，"
        f"1Y/5Y LPR {lpr_1y_cur}%/{lpr_5y_cur}%"
        if fdr007_cur is not None and layer_cur is not None and lpr_1y_cur is not None
        else (signals[0]["text"].rstrip("。") if signals else "")
    )

    return {
        "generator": "rules",
        "as_of": as_of,
        "omo_as_of": omo.index[-1].strftime("%Y-%m-%d") if not omo.empty else None,
        "summary_line": summary_line,
        "cards": {
            "policy_label": policy_label,
            "policy_rate": round_opt(policy_rate, 2),
            "lpr_1y": round_opt(lpr_1y_cur, 2),
            "lpr_5y": round_opt(lpr_5y_cur, 2),
            "fdr001": round_opt(float(fdr001.iloc[-1]), 4) if not fdr001.empty else None,
            "fdr007": round_opt(fdr007_cur, 4),
            "fdr007_ma5": round_opt(fdr007_ma5, 4),
            "fdr_vs_policy_bp": fdr_vs_policy_bp,
            "fr007": round_opt(float(fr007.iloc[-1]), 4) if not fr007.empty else None,
            "layering_bp": round_opt(layer_cur, 1),
            "omo_latest_net_100m_cny": omo_latest_net,
            "omo_net_5d_100m_cny": omo_net_5d,
        },
        "shibor_curve": shibor_curve,
        "omo_recent": omo_rows,
        "series": {
            "fdr001": series_pairs(fdr001, digits=4),
            "fdr007": series_pairs(fdr007, digits=4),
            "fr007": series_pairs(fr007, digits=4),
            "shibor_1w": series_pairs(shibor_1w, digits=4),
            "shibor_3m": series_pairs(shibor_3m, digits=4),
            "lpr_1y": series_pairs(lpr_1y, digits=2),
            "policy_rate": series_pairs(policy_series, digits=2),
            "layering_bp": series_pairs(layering_bp, digits=1),
            "term_bp": series_pairs(term_bp, digits=1),
        },
        "signals": signals,
    }
