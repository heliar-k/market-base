from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.analysis_utils import clean_series, read_csv_or_empty, round_opt
from src.config import (
    CN_A_LEADERS,
    CN_BROAD_INDICES,
    HK_ADR_PAIRS,
    HK_INDICES,
    HK_LEADERS,
    ROOT,
    US_CN_ADRS,
)


def _metric_row(
    code: str,
    name: str,
    market: str,
    sector: str,
    currency: str,
    df: pd.DataFrame,
    *,
    pe_override: float | None = None,
) -> dict[str, object]:
    close = clean_series(df, "close")
    if close.empty:
        return {}
    last = float(close.iloc[-1])
    obs = close.index[-1]

    def _ret(n: int) -> float | None:
        if len(close) <= n:
            return None
        base = float(close.iloc[-(n + 1)])
        return round((last / base - 1.0) * 100.0, 2) if base > 0 else None

    ytd_base = close.loc[close.index < pd.Timestamp(f"{obs.year}-01-01")]
    ytd = (
        round((last / float(ytd_base.iloc[-1]) - 1.0) * 100.0, 2)
        if not ytd_base.empty and float(ytd_base.iloc[-1]) > 0
        else None
    )
    w52 = close.tail(252)
    lo52, hi52 = float(w52.min()), float(w52.max())
    pct52 = round((last - lo52) / (hi52 - lo52) * 100.0, 1) if hi52 > lo52 else None
    peak = float(close.max())
    dd = round((last / peak - 1.0) * 100.0, 2) if peak > 0 else None
    ma60 = float(close.rolling(60).mean().iloc[-1]) if len(close) >= 60 else None
    ma20 = float(close.rolling(20).mean().iloc[-1]) if len(close) >= 20 else None

    pe = pe_override
    if pe is None and "pe" in df.columns:
        pe_s = clean_series(df, "pe")
        if not pe_s.empty:
            pe = round(float(pe_s.iloc[-1]), 2)
    amount_100m = None
    if "amount" in df.columns:
        amt_s = clean_series(df, "amount")
        if not amt_s.empty:
            amount_100m = round(float(amt_s.iloc[-1]) / 1e8, 2)
    return {
        "code": code,
        "name": name,
        "market": market,
        "sector": sector,
        "currency": currency,
        "date": obs.strftime("%Y-%m-%d"),
        "close": round(last, 4),
        "chg_1d_pct": _ret(1),
        "chg_5d_pct": _ret(5),
        "chg_20d_pct": _ret(20),
        "ytd_pct": ytd,
        "pct_52w": pct52,
        "drawdown_pct": dd,
        "above_ma60": bool(ma60 is not None and last > ma60),
        "ma20_above_ma60": bool(ma20 is not None and ma60 is not None and ma20 > ma60),
        "pe": pe,
        "amount_100m_cny": amount_100m,
    }


def _norm_series(mapping: dict[str, Path], tail_days: int = 252) -> dict[str, object]:
    frames: dict[str, pd.Series] = {}
    for name, path in mapping.items():
        s = clean_series(read_csv_or_empty(path), "close").tail(tail_days)
        if len(s) >= 5:
            frames[name] = s
    if not frames:
        return {"series": {}}
    combined = pd.DataFrame(frames).sort_index().ffill()
    valid_start = combined.dropna(how="any").index
    if not valid_start.empty:
        combined = combined.loc[valid_start[0] :]
    out: dict[str, list[list[object]]] = {}
    for name in frames:
        s = combined[name].dropna()
        if s.empty or float(s.iloc[0]) <= 0:
            continue
        base = float(s.iloc[0])
        out[name] = [
            [dt.strftime("%Y-%m-%d"), round(float(v) / base * 100.0, 2)] for dt, v in s.items()
        ]
    return {"series": out}


def _turnover_series(root: Path) -> tuple[list[list[object]], dict[str, object]]:
    """沪深两市日成交额（上证 + 深证，亿元），计算 MA5 / MA60 交投热度。"""
    s_sh = clean_series(read_csv_or_empty(root / "data/china/indices/000001.SS.csv"), "amount")
    s_sz = clean_series(read_csv_or_empty(root / "data/china/indices/399001.SZ.csv"), "amount")
    if s_sh.empty or s_sz.empty:
        return [], {"latest": None, "ma5": None, "ma60": None, "ratio": None, "as_of": None}
    total = (s_sh + s_sz).dropna().sort_index() / 1e8  # 亿元
    if total.empty:
        return [], {"latest": None, "ma5": None, "ma60": None, "ratio": None, "as_of": None}
    ma5 = float(total.tail(5).mean()) if len(total) >= 5 else float(total.iloc[-1])
    ma60 = float(total.tail(60).mean()) if len(total) >= 60 else float(total.mean())
    ratio = round(ma5 / ma60, 2) if ma60 > 0 else None
    series = [[dt.strftime("%Y-%m-%d"), round(float(v), 1)] for dt, v in total.tail(500).items()]
    return series, {
        "latest": round(float(total.iloc[-1]), 1),
        "ma5": round(ma5, 1),
        "ma60": round(ma60, 1),
        "ratio": ratio,
        "as_of": total.index[-1].strftime("%Y-%m-%d"),
    }


def _fx_latest(root: Path, col: str) -> float | None:
    s = clean_series(read_csv_or_empty(root / "data/fx/fx_pairs.csv"), col)
    return float(s.iloc[-1]) if not s.empty else None


def _build_hk_adr_spreads(by_code: dict[str, dict], root: Path) -> list[dict[str, object]]:
    """计算同公司港股与美股 ADR 折溢价（缺乏实时 USDHKD 汇率时不回退常量，直接返回空）。"""
    usdhkd = _fx_latest(root, "USDHKD")
    if usdhkd is None or usdhkd <= 0:
        return []
    rows: list[dict[str, object]] = []
    for name, hk_code, adr_code, ratio in HK_ADR_PAIRS:
        hk = by_code.get(hk_code)
        adr = by_code.get(adr_code)
        if not hk or not adr or not hk.get("close") or not adr.get("close"):
            continue
        hk_px, adr_px = float(hk["close"]), float(adr["close"])
        adr_in_hkd = (adr_px * usdhkd) / ratio
        prem = round((hk_px / adr_in_hkd - 1.0) * 100.0, 2)
        rows.append(
            {
                "name": name,
                "hk_code": hk_code,
                "hk_price": round_opt(hk_px, 2),
                "adr_code": adr_code,
                "adr_price": round_opt(adr_px, 2),
                "ratio": ratio,
                "adr_implied_hkd": round(adr_in_hkd, 2),
                "hk_premium_pct": prem,
                "hk_date": hk.get("date"),
                "adr_date": adr.get("date"),
            }
        )
    return rows


def generate_cn_equities(root: Path = ROOT) -> dict[str, object]:
    fund_df = read_csv_or_empty(root / "data/china/equities/fundamentals.csv", index_col="ticker")
    val_df = read_csv_or_empty(
        root / "data/china/ai_supply_chain_valuation.csv", index_col="ticker"
    )

    def _pe_for(ticker: str) -> float | None:
        if not fund_df.empty and ticker in fund_df.index:
            v = round_opt(fund_df.loc[ticker].get("pe_ttm"), 1)
            if v is not None:
                return v
        if not val_df.empty and ticker in val_df.index:
            return round_opt(val_df.loc[ticker].get("pe_ttm"), 1)
        return None

    by_code: dict[str, dict[str, object]] = {}
    broad: list[dict[str, object]] = []
    for code, (name, _src, _raw) in CN_BROAD_INDICES.items():
        df = read_csv_or_empty(root / f"data/china/indices/{code}.csv")
        row = _metric_row(code, name, "cn_index", "A股宽基", "CNY", df)
        if row:
            broad.append(row)
            by_code[code] = row

    hk_idx: list[dict[str, object]] = []
    for code, (name, _src, _raw) in HK_INDICES.items():
        df = read_csv_or_empty(root / f"data/china/indices/{code}.csv")
        row = _metric_row(code, name, "hk_index", "港股宽基", "HKD", df)
        if row:
            hk_idx.append(row)
            by_code[code] = row

    def _load_group(
        mapping: dict[str, tuple[str, str]], market: str, currency: str
    ) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        for ticker, (name, sector) in mapping.items():
            df = read_csv_or_empty(root / f"data/china/equities/{ticker}.csv")
            row = _metric_row(
                ticker, name, market, sector, currency, df, pe_override=_pe_for(ticker)
            )
            if row:
                items.append(row)
                by_code[ticker] = row
        return items

    a_leaders = _load_group(CN_A_LEADERS, "cn_a", "CNY")
    hk_leaders = _load_group(HK_LEADERS, "hk", "HKD")
    us_adrs = _load_group(US_CN_ADRS, "us_adr", "USD")

    # 补充二次上市港股对照（仅用于港股/ADR 折溢价计算）
    for label, hk_code, _adr, _ratio in HK_ADR_PAIRS:
        if hk_code not in by_code:
            df = read_csv_or_empty(root / f"data/china/equities/{hk_code}.csv")
            row = _metric_row(hk_code, label, "hk_pair", "双地对照", "HKD", df)
            if row:
                by_code[hk_code] = row

    turnover_series, turnover_meta = _turnover_series(root)
    hk_adr_spreads = _build_hk_adr_spreads(by_code, root)

    above_ma60 = sum(1 for r in broad if r.get("above_ma60"))
    breadth_pct = round(above_ma60 / len(broad) * 100.0, 1) if broad else None

    csi300 = by_code.get("000300.SS", {})
    chinext = by_code.get("399006.SZ", {})
    hstech = by_code.get("HSTECH", {})

    broad_norm = _norm_series(
        {
            "沪深300": root / "data/china/indices/000300.SS.csv",
            "中证1000": root / "data/china/indices/000852.SS.csv",
            "创业板指": root / "data/china/indices/399006.SZ.csv",
            "科创50": root / "data/china/indices/000688.SS.csv",
            "恒生科技": root / "data/china/indices/HSTECH.csv",
        }
    )
    hk_us_norm = _norm_series(
        {
            "恒生指数": root / "data/china/indices/HSI.csv",
            "恒生科技": root / "data/china/indices/HSTECH.csv",
            "纳指100": root / "data/indices/NDX.csv",
        }
    )

    signals: list[dict[str, str]] = []
    if csi300 and hstech:
        c20 = csi300.get("chg_20d_pct")
        h20 = hstech.get("chg_20d_pct")
        rel = (
            "在岸 A 股近 20 日跑赢离岸科技"
            if (c20 is not None and h20 is not None and c20 >= h20)
            else "离岸港股科技近 20 日领涨在岸大盘"
        )
        signals.append(
            {
                "title": "在岸与离岸强弱",
                "text": (
                    f"沪深300 报 {csi300.get('close')}（20D {c20:+.2f}%），"
                    f"恒生科技报 {hstech.get('close')}（20D {h20:+.2f}%）；{rel}。"
                    if c20 is not None and h20 is not None
                    else f"沪深300 报 {csi300.get('close')}，恒生科技报 {hstech.get('close')}。"
                ),
            }
        )
    if broad:
        trend_desc = (
            "多头结构共振。"
            if breadth_pct is not None and breadth_pct >= 75
            else (
                "结构偏弱、多数宽基位于中期均线下方。"
                if breadth_pct is not None and breadth_pct <= 25
                else "大小盘与成长价值分化。"
            )
        )
        signals.append(
            {
                "title": "宽基趋势广度",
                "text": (
                    f"8 大 A 股宽基中有 {above_ma60}/{len(broad)} 只站上 MA60（{breadth_pct}%），"
                    f"{trend_desc}"
                ),
            }
        )
    if turnover_meta["latest"] is not None:
        ratio = turnover_meta["ratio"]
        heat = (
            "交投显著放量"
            if ratio is not None and ratio >= 1.15
            else ("量能偏冷缩量" if ratio is not None and ratio <= 0.85 else "交投处于常态区间")
        )
        signals.append(
            {
                "title": "两市交投热度",
                "text": (
                    f"沪深两市最新成交额 {turnover_meta['latest']:.0f} 亿元，"
                    f"5 日均值 {turnover_meta['ma5']:.0f} 亿元 / "
                    f"60 日均值 {turnover_meta['ma60']:.0f} 亿元（比值 {ratio}x），{heat}。"
                ),
            }
        )

    dates = [str(r["date"]) for r in by_code.values() if r.get("date")]
    as_of = max(dates) if dates else None
    summary_line = (
        f"沪深300 报 {csi300.get('close')}（1D {csi300.get('chg_1d_pct'):+.2f}%），"
        f"{above_ma60}/{len(broad)} 宽基高于 MA60，两市成交 {turnover_meta['latest']:.0f} 亿"
        if csi300.get("close") is not None
        and csi300.get("chg_1d_pct") is not None
        and turnover_meta["latest"] is not None
        else (signals[0]["text"].rstrip("。") if signals else "")
    )

    return {
        "generator": "rules",
        "as_of": as_of,
        "summary_line": summary_line,
        "cards": {
            "csi300": csi300,
            "chinext": chinext,
            "hstech": hstech,
            "turnover": turnover_meta,
            "breadth": {"above_ma60": above_ma60, "total": len(broad), "pct": breadth_pct},
        },
        "broad_indices": broad,
        "hk_indices": hk_idx,
        "a_leaders": a_leaders,
        "hk_leaders": hk_leaders,
        "us_adrs": us_adrs,
        "hk_adr_spreads": hk_adr_spreads,
        "series": {
            "broad_norm": broad_norm,
            "hk_us_norm": hk_us_norm,
            "turnover": turnover_series,
        },
        "signals": signals,
    }
