from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.analysis_utils import (
    clean_series,
    pct_rank,
    read_csv_or_empty,
    round_opt,
    series_pairs,
    value_days_ago,
)
from src.config import ROOT

TENOR_SPEC: list[tuple[str, str]] = [
    ("cgb_3m", "3M"),
    ("cgb_6m", "6M"),
    ("cgb_1y", "1Y"),
    ("cgb_2y", "2Y"),
    ("cgb_3y", "3Y"),
    ("cgb_5y", "5Y"),
    ("cgb_7y", "7Y"),
    ("cgb_10y", "10Y"),
    ("cgb_30y", "30Y"),
]


def _align_spread_bp(cn_s: pd.Series, us_s: pd.Series) -> pd.Series:
    if cn_s.empty or us_s.empty:
        return pd.Series(dtype="float64")
    idx = cn_s.index.union(us_s.index)
    sp = (cn_s.reindex(idx).ffill() - us_s.reindex(idx).ffill()).dropna() * 100.0
    return sp.loc[cn_s.index.min() :]


def generate_cn_rates(root: Path = ROOT) -> dict[str, object]:
    cgb = read_csv_or_empty(root / "data/china/rates/cgb_curve.csv")
    us_rates = read_csv_or_empty(root / "data/fred/rates/rates.csv")
    fx = read_csv_or_empty(root / "data/fx/fx_pairs.csv")
    cfets = read_csv_or_empty(root / "data/fred/liquidity/cfets_swap_points.csv")

    if cgb.empty:
        return {"generator": "rules", "as_of": None, "cards": {}, "signals": [], "summary_line": ""}

    as_of = cgb.index[-1].strftime("%Y-%m-%d")

    curve_rows: list[dict[str, object]] = []
    for col, label in TENOR_SPEC:
        s = clean_series(cgb, col)
        cur = float(s.iloc[-1]) if not s.empty else None
        w1 = value_days_ago(s, 7)
        m1 = value_days_ago(s, 30)
        y1 = value_days_ago(s, 365)
        curve_rows.append(
            {
                "col": col,
                "tenor": label,
                "latest": round_opt(cur, 4),
                "w1": round_opt(w1, 4),
                "m1": round_opt(m1, 4),
                "y1": round_opt(y1, 4),
                "chg_1m_bp": (
                    round_opt((cur - m1) * 100.0, 1) if cur is not None and m1 is not None else None
                ),
            }
        )

    s1y = clean_series(cgb, "cgb_1y")
    s2y = clean_series(cgb, "cgb_2y")
    s3y = clean_series(cgb, "cgb_3y")
    s5y = clean_series(cgb, "cgb_5y")
    s10y = clean_series(cgb, "cgb_10y")
    s30y = clean_series(cgb, "cgb_30y")

    cgb_10y = float(s10y.iloc[-1]) if not s10y.empty else None
    cgb_30y = float(s30y.iloc[-1]) if not s30y.empty else None
    cgb_1y = float(s1y.iloc[-1]) if not s1y.empty else None
    cgb_2y = float(s2y.iloc[-1]) if not s2y.empty else None

    spread_1s10s = (s10y - s1y).dropna() * 100.0
    spread_10s30s = (s30y - s10y).dropna() * 100.0
    spread_2s10s_val = (
        round((cgb_10y - cgb_2y) * 100.0, 1) if cgb_10y is not None and cgb_2y is not None else None
    )

    dgs2 = clean_series(us_rates, "DGS2")
    dgs10 = clean_series(us_rates, "DGS10")
    dgs30 = clean_series(us_rates, "DGS30")

    us_cn_2y = _align_spread_bp(s2y, dgs2)
    us_cn_10y = _align_spread_bp(s10y, dgs10)
    us_cn_30y = _align_spread_bp(s30y, dgs30)

    us_cn_10y_cur = float(us_cn_10y.iloc[-1]) if not us_cn_10y.empty else None
    us_cn_10y_1m = value_days_ago(us_cn_10y, 30)
    us_cn_10y_chg1m = (
        round(us_cn_10y_cur - us_cn_10y_1m, 1)
        if us_cn_10y_cur is not None and us_cn_10y_1m is not None
        else None
    )
    us_cn_2y_cur = float(us_cn_2y.iloc[-1]) if not us_cn_2y.empty else None
    us_cn_30y_cur = float(us_cn_30y.iloc[-1]) if not us_cn_30y.empty else None

    usdcnh = clean_series(fx, "USDCNH")
    swap_1y_col = next(
        (c for c in ("USDCNH_1Y", "USDCNY_1Y", "CNY_1Y", "CNH_1Y") if c in cfets.columns),
        None,
    )
    swap_1y = clean_series(cfets, swap_1y_col) if swap_1y_col else pd.Series(dtype="float64")

    cp3_sp = (clean_series(cgb, "aaa_cp_3y") - s3y).dropna() * 100.0
    cp5_sp = (clean_series(cgb, "aaa_cp_5y") - s5y).dropna() * 100.0
    bk3_sp = (clean_series(cgb, "aaa_bank_3y") - s3y).dropna() * 100.0
    bk5_sp = (clean_series(cgb, "aaa_bank_5y") - s5y).dropna() * 100.0

    cp3_cur = float(cp3_sp.iloc[-1]) if not cp3_sp.empty else None
    cp3_1m = value_days_ago(cp3_sp, 30)
    cp3_chg1m = round(cp3_cur - cp3_1m, 1) if cp3_cur is not None and cp3_1m is not None else None

    signals: list[dict[str, str]] = []
    if cgb_10y is not None and cgb_30y is not None:
        slope_1s10s = float(spread_1s10s.iloc[-1]) if not spread_1s10s.empty else None
        shape = (
            "曲线偏陡、宽货币向长端传导受阻"
            if slope_1s10s is not None and slope_1s10s >= 60
            else (
                "曲线偏平、债市定价偏谨慎"
                if slope_1s10s is not None and slope_1s10s <= 25
                else "期限斜率处于常规区间"
            )
        )
        signals.append(
            {
                "title": "中债收益率曲线形态",
                "text": (
                    f"中债 10Y 报 {cgb_10y:.3f}%、30Y 报 {cgb_30y:.3f}%，"
                    f"1s10s 利差 {slope_1s10s:.1f}bp（2s10s {spread_2s10s_val}bp）；{shape}。"
                    if slope_1s10s is not None
                    else f"中债 10Y 报 {cgb_10y:.3f}%、30Y 报 {cgb_30y:.3f}%。"
                ),
            }
        )
    if us_cn_10y_cur is not None:
        if us_cn_10y_chg1m is None or abs(us_cn_10y_chg1m) < 10:
            trend = "近 1 月利差变动温和"
        elif us_cn_10y_cur < 0:
            trend = (
                f"倒挂幅度近 1 月收窄 {abs(us_cn_10y_chg1m):.1f}bp，汇率外部约束边际缓和"
                if us_cn_10y_chg1m > 0
                else f"倒挂幅度近 1 月走阔 {abs(us_cn_10y_chg1m):.1f}bp，汇率与资金外流约束加大"
            )
        else:
            trend = (
                f"正利差近 1 月走阔 {abs(us_cn_10y_chg1m):.1f}bp，在岸收益优势扩大"
                if us_cn_10y_chg1m > 0
                else f"正利差近 1 月收窄 {abs(us_cn_10y_chg1m):.1f}bp，收益优势收敛"
            )
        extra = []
        if us_cn_2y_cur is not None:
            extra.append(f"2Y {us_cn_2y_cur:.0f}bp")
        if us_cn_30y_cur is not None:
            extra.append(f"30Y {us_cn_30y_cur:.0f}bp")
        tail = f"（{' / '.join(extra)}）" if extra else ""
        signals.append(
            {
                "title": "中美利差与汇率约束",
                "text": f"中美 10Y 利差（中−美）报 {us_cn_10y_cur:.0f}bp{tail}，{trend}。",
            }
        )
    if cp3_cur is not None:
        pct = pct_rank(cp3_sp)
        pct_txt = (
            f"（近 1 月 {cp3_chg1m:+.1f}bp，样本分位 {pct:.0f}%）"
            if cp3_chg1m is not None and pct is not None
            else ""
        )
        signals.append(
            {
                "title": "境内高等级信用利差",
                "text": (
                    f"3Y AAA 中短票相对国债利差 {cp3_cur:.1f}bp{pct_txt}，"
                    "反映境内高等级信用定价松紧。"
                ),
            }
        )

    chg1m_txt = ""
    if us_cn_10y_chg1m is not None:
        chg1m_int = 0 if abs(us_cn_10y_chg1m) < 0.5 else round(us_cn_10y_chg1m)
        chg1m_txt = f"（1M {chg1m_int:+d}bp）" if chg1m_int != 0 else "（1M 0bp）"
    summary_line = (
        f"中债 10Y {cgb_10y:.2f}% / 30Y {cgb_30y:.2f}%，中美 10Y 利差 {us_cn_10y_cur:.0f}bp"
        + chg1m_txt
        if cgb_10y is not None and cgb_30y is not None and us_cn_10y_cur is not None
        else (signals[0]["text"].rstrip("。") if signals else "")
    )

    return {
        "generator": "rules",
        "as_of": as_of,
        "us_as_of": dgs10.index[-1].strftime("%Y-%m-%d") if not dgs10.empty else None,
        "fx_as_of": usdcnh.index[-1].strftime("%Y-%m-%d") if not usdcnh.empty else None,
        "swap_as_of": swap_1y.index[-1].strftime("%Y-%m-%d") if not swap_1y.empty else None,
        "summary_line": summary_line,
        "cards": {
            "cgb_1y": round_opt(cgb_1y, 4),
            "cgb_2y": round_opt(cgb_2y, 4),
            "cgb_10y": round_opt(cgb_10y, 4),
            "cgb_30y": round_opt(cgb_30y, 4),
            "spread_1s10s_bp": round_opt(float(spread_1s10s.iloc[-1]), 1)
            if not spread_1s10s.empty
            else None,
            "spread_2s10s_bp": spread_2s10s_val,
            "spread_10s30s_bp": round_opt(float(spread_10s30s.iloc[-1]), 1)
            if not spread_10s30s.empty
            else None,
            "us_cn_2y_bp": round_opt(us_cn_2y_cur, 1),
            "us_cn_10y_bp": round_opt(us_cn_10y_cur, 1),
            "us_cn_10y_chg1m_bp": us_cn_10y_chg1m,
            "us_cn_30y_bp": round_opt(us_cn_30y_cur, 1),
            "swap_1y_pips": round_opt(float(swap_1y.iloc[-1]), 1) if not swap_1y.empty else None,
            "aaa_cp_3y_spread_bp": round_opt(cp3_cur, 1),
            "aaa_cp_3y_chg1m_bp": cp3_chg1m,
            "aaa_cp_3y_pct": pct_rank(cp3_sp),
            "aaa_bank_3y_spread_bp": round_opt(float(bk3_sp.iloc[-1]), 1)
            if not bk3_sp.empty
            else None,
            "usdcnh": round_opt(float(usdcnh.iloc[-1]), 4) if not usdcnh.empty else None,
        },
        "curve": curve_rows,
        "series": {
            "cgb_1y": series_pairs(s1y, limit=520, digits=3),
            "cgb_10y": series_pairs(s10y, limit=520, digits=3),
            "cgb_30y": series_pairs(s30y, limit=520, digits=3),
            "spread_1s10s_bp": series_pairs(spread_1s10s, limit=520, digits=1),
            "spread_10s30s_bp": series_pairs(spread_10s30s, limit=520, digits=1),
            "us_cn_2y_bp": series_pairs(us_cn_2y, limit=520, digits=1),
            "us_cn_10y_bp": series_pairs(us_cn_10y, limit=520, digits=1),
            "us_cn_30y_bp": series_pairs(us_cn_30y, limit=520, digits=1),
            "usdcnh": series_pairs(usdcnh, limit=520, digits=4),
            "swap_1y": series_pairs(swap_1y, limit=520, digits=1),
            "aaa_cp_3y_spread_bp": series_pairs(cp3_sp, limit=520, digits=1),
            "aaa_cp_5y_spread_bp": series_pairs(cp5_sp, limit=520, digits=1),
            "aaa_bank_3y_spread_bp": series_pairs(bk3_sp, limit=520, digits=1),
            "aaa_bank_5y_spread_bp": series_pairs(bk5_sp, limit=520, digits=1),
        },
        "signals": signals,
    }
