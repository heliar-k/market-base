from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.analysis_utils import (
    clean_series,
    month_change,
    read_csv_or_empty,
    round_opt,
    series_pairs,
)
from src.config import ROOT


def generate_cn_credit(root: Path = ROOT) -> dict[str, object]:
    df = read_csv_or_empty(root / "data/china/credit/tsf_money.csv")
    if df.empty:
        return {"generator": "rules", "as_of": None, "cards": {}, "signals": [], "summary_line": ""}

    as_of = df.index[-1].strftime("%Y-%m-%d")
    tsf_yoy = clean_series(df, "tsf_stock_yoy_pct")
    tsf_stk = clean_series(df, "tsf_stock_t_cny")
    tsf_flow = clean_series(df, "tsf_flow_100m_cny")
    rmb_loan = clean_series(df, "rmb_loan_flow_100m_cny")
    gov_bond = clean_series(df, "gov_bond_flow_100m_cny")
    m2_yoy = clean_series(df, "m2_yoy_pct")
    m1_yoy = clean_series(df, "m1_yoy_pct")
    gap = clean_series(df, "m1_m2_gap_pp")
    hh_mlt = clean_series(df, "household_mlt_loan_flow_100m_cny")
    corp_mlt = clean_series(df, "corp_mlt_loan_flow_100m_cny")

    tsf_yoy_cur = float(tsf_yoy.iloc[-1]) if not tsf_yoy.empty else None
    tsf_yoy_3m = month_change(tsf_yoy, months=3)
    m2_cur = float(m2_yoy.iloc[-1]) if not m2_yoy.empty else None
    m1_cur = float(m1_yoy.iloc[-1]) if not m1_yoy.empty else None
    gap_cur = float(gap.iloc[-1]) if not gap.empty else None
    gap_3m = month_change(gap, months=3)

    flow_cur = float(tsf_flow.iloc[-1]) if not tsf_flow.empty else None
    gov_cur = float(gov_bond.iloc[-1]) if not gov_bond.empty else None
    loan_cur = float(rmb_loan.iloc[-1]) if not rmb_loan.empty else None
    gov_share_pct = (
        round(gov_cur / flow_cur * 100.0, 1)
        if flow_cur and flow_cur > 0 and gov_cur is not None
        else None
    )

    flow_rows: list[dict[str, object]] = []
    for dt, row in df.tail(24).iterrows():
        if pd.isna(row.get("tsf_flow_100m_cny")):
            continue
        flow_rows.append(
            {
                "date": dt.strftime("%Y-%m-%d"),
                "tsf_flow": round_opt(row.get("tsf_flow_100m_cny"), 0),
                "rmb_loan": round_opt(row.get("rmb_loan_flow_100m_cny"), 0),
                "gov_bond": round_opt(row.get("gov_bond_flow_100m_cny"), 0),
                "corp_bond": round_opt(row.get("corp_bond_flow_100m_cny"), 0),
                "shadow": round_opt(row.get("shadow_credit_flow_100m_cny"), 0),
                "equity": round_opt(row.get("equity_flow_100m_cny"), 0),
            }
        )

    mlt_rows: list[dict[str, object]] = []
    for dt, row in df.tail(24).iterrows():
        if pd.isna(row.get("household_mlt_loan_flow_100m_cny")) and pd.isna(
            row.get("corp_mlt_loan_flow_100m_cny")
        ):
            continue
        mlt_rows.append(
            {
                "date": dt.strftime("%Y-%m-%d"),
                "household_mlt": round_opt(row.get("household_mlt_loan_flow_100m_cny"), 0),
                "corp_mlt": round_opt(row.get("corp_mlt_loan_flow_100m_cny"), 0),
            }
        )

    signals: list[dict[str, str]] = []
    if tsf_yoy_cur is not None:
        pulse = (
            "信用脉冲边际抬升"
            if tsf_yoy_3m is not None and tsf_yoy_3m >= 0.2
            else (
                "信用增速延续放缓"
                if tsf_yoy_3m is not None and tsf_yoy_3m <= -0.2
                else "信用增速总体走平"
            )
        )
        stk_txt = f"（余额 {float(tsf_stk.iloc[-1]):.2f} 万亿）" if not tsf_stk.empty else ""
        chg_txt = (
            f"，近 3 月变动 {tsf_yoy_3m:+.2f}pp，{pulse}。"
            if tsf_yoy_3m is not None
            else f"，{pulse}。"
        )
        signals.append(
            {
                "title": "社融存量与信用脉冲",
                "text": f"社融存量同比 {tsf_yoy_cur:.1f}%{stk_txt}{chg_txt}",
            }
        )
    if flow_cur is not None and gov_share_pct is not None:
        driver = (
            "财政政府债发行是社融主要支撑，私人部门信贷需求仍弱"
            if gov_share_pct >= 50
            else "实体信贷与财政融资相对均衡"
        )
        signals.append(
            {
                "title": "社融结构：政府债 vs 实体信贷",
                "text": (
                    f"当月新增社融 {flow_cur:.0f} 亿元，其中政府债 {gov_cur:.0f} 亿元"
                    f"（占比 {gov_share_pct:.1f}%）、实体人民币贷款 {loan_cur:.0f} 亿元；{driver}。"
                ),
            }
        )
    if m1_cur is not None and m2_cur is not None and gap_cur is not None:
        act = (
            "M1−M2 剪刀差近 3 月收窄，资金活化度边际改善"
            if gap_3m is not None and gap_3m >= 0.5
            else (
                "M1−M2 剪刀差继续走阔，企业与居民活期资金活化偏弱"
                if gap_3m is not None and gap_3m <= -0.5
                else "货币活化度基本持平"
            )
        )
        signals.append(
            {
                "title": "货币供应与资金活化度",
                "text": (
                    f"M2 同比 {m2_cur:.1f}%、M1 同比 {m1_cur:.1f}%，"
                    f"M1−M2 剪刀差 {gap_cur:+.2f}pp；{act}。"
                ),
            }
        )

    summary_line = (
        f"社融存量同比 {tsf_yoy_cur:.1f}%，新增 {flow_cur:.0f} 亿"
        f"（政府债占 {gov_share_pct:.0f}%），M1−M2 {gap_cur:+.1f}pp"
        if tsf_yoy_cur is not None
        and flow_cur is not None
        and gov_share_pct is not None
        and gap_cur is not None
        else (signals[0]["text"].rstrip("。") if signals else "")
    )

    return {
        "generator": "rules",
        "as_of": as_of,
        "summary_line": summary_line,
        "cards": {
            "tsf_stock_t_cny": round_opt(float(tsf_stk.iloc[-1]), 2) if not tsf_stk.empty else None,
            "tsf_stock_yoy_pct": round_opt(tsf_yoy_cur, 2),
            "tsf_yoy_chg3m_pp": tsf_yoy_3m,
            "tsf_flow_100m_cny": round_opt(flow_cur, 0),
            "gov_bond_flow_100m_cny": round_opt(gov_cur, 0),
            "gov_share_pct": gov_share_pct,
            "rmb_loan_flow_100m_cny": round_opt(loan_cur, 0),
            "m2_yoy_pct": round_opt(m2_cur, 2),
            "m1_yoy_pct": round_opt(m1_cur, 2),
            "m1_m2_gap_pp": round_opt(gap_cur, 2),
            "m1_m2_chg3m_pp": gap_3m,
            "household_mlt_flow_100m_cny": (
                round_opt(float(hh_mlt.iloc[-1]), 0) if not hh_mlt.empty else None
            ),
            "corp_mlt_flow_100m_cny": (
                round_opt(float(corp_mlt.iloc[-1]), 0) if not corp_mlt.empty else None
            ),
        },
        "flow_breakdown": flow_rows,
        "mlt_loans": mlt_rows,
        "series": {
            "tsf_stock_yoy_pct": series_pairs(tsf_yoy, limit=48),
            "m2_yoy_pct": series_pairs(m2_yoy, limit=48),
            "m1_yoy_pct": series_pairs(m1_yoy, limit=48),
            "m1_m2_gap_pp": series_pairs(gap, limit=48),
        },
        "signals": signals,
    }
