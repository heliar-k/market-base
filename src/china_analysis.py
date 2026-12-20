from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.analysis_utils import read_csv_or_empty, round_opt, series_pairs
from src.config import CN_AI_SUPPLY_CHAIN, ROOT
from src.cycle_utils import drawdown, quarterly_yoy, true_streak
from src.inflation_analysis import real_demand_block

_round = round_opt


def household_block(root: Path = ROOT) -> dict[str, object]:
    frame = read_csv_or_empty(root / "data" / "china" / "nbs_household.csv")
    required = {"nbs_income_real_yoy_ytd_pct", "nbs_consumption_real_yoy_ytd_pct"}
    if frame.empty or not required <= set(frame.columns):
        return {}
    growth = frame[list(required)].dropna().copy()
    growth["gap"] = (
        growth["nbs_income_real_yoy_ytd_pct"] - growth["nbs_consumption_real_yoy_ytd_pct"]
    )
    latest = frame.iloc[-1]
    streak = true_streak(growth["gap"] > 2)
    history = frame.tail(44).copy()
    history["gap"] = (
        history["nbs_income_real_yoy_ytd_pct"] - history["nbs_consumption_real_yoy_ytd_pct"]
    )
    r = lambda v: _round(v)  # noqa: E731
    return {
        "as_of": frame.index[-1].strftime("%Y-%m-%d"),
        "income_ytd_cny": r(latest.get("nbs_income_per_capita_ytd_cny")),
        "consumption_ytd_cny": r(latest.get("nbs_consumption_per_capita_ytd_cny")),
        "income_real_yoy_pct": r(latest["nbs_income_real_yoy_ytd_pct"]),
        "consumption_real_yoy_pct": r(latest["nbs_consumption_real_yoy_ytd_pct"]),
        "gap_pp": r(growth["gap"].iloc[-1]),
        "gap_above_2pp_quarters": streak,
        "triggered": streak >= 2,
        "history": {
            "dates": [d.strftime("%Y-%m-%d") for d in history.index],
            "income": [r(v) for v in history["nbs_income_real_yoy_ytd_pct"]],
            "consumption": [r(v) for v in history["nbs_consumption_real_yoy_ytd_pct"]],
            "gap": [r(v) for v in history["gap"]],
        },
    }


def index_drawdown(series: pd.Series) -> dict[str, object]:
    return drawdown(series, history_start="2010-06-01")


def _yoy(series: pd.Series) -> float | None:
    series = series.dropna().sort_index()
    if series.empty:
        return None
    return _round(quarterly_yoy(series).iloc[-1])


def a_share_block(root: Path = ROOT) -> dict[str, object]:
    index = read_csv_or_empty(root / "data" / "china" / "399006.SZ_daily.csv")
    index_out = index_drawdown(index["close"]) if not index.empty and "close" in index else {}
    valuation = read_csv_or_empty(
        root / "data" / "china" / "ai_supply_chain_valuation.csv", index_col="ticker"
    )
    rows: list[dict[str, object]] = []
    for ticker, company in CN_AI_SUPPLY_CHAIN.items():
        daily = read_csv_or_empty(root / "data" / "china" / f"{ticker}_daily.csv")
        quarterly = read_csv_or_empty(root / "data" / "china" / f"{ticker}_quarterly.csv")
        row: dict[str, object] = {"ticker": ticker, "company": company}
        if not daily.empty and "close" in daily:
            drawdown = index_drawdown(daily["close"])
            row.update(
                {
                    "price_cny": drawdown.get("current"),
                    "price_date": drawdown.get("as_of"),
                    "drawdown_pct": drawdown.get("drawdown_pct"),
                    "peak_date": drawdown.get("peak_date"),
                    "history_start": drawdown.get("history_start"),
                }
            )
        if ticker in valuation.index:
            current = valuation.loc[ticker]
            row.update(
                {
                    "pe_ttm": _round(current.get("pe_ttm")),
                    "eps_ttm_cny": _round(current.get("diluted_eps_ttm_cny")),
                    "eps_period_end": current.get("eps_period_end") or None,
                }
            )
        if not quarterly.empty:
            latest = quarterly.iloc[-1]
            row.update(
                {
                    "financial_as_of": quarterly.index[-1].strftime("%Y-%m-%d"),
                    "revenue_yoy_pct": _yoy(quarterly["revenue_cny"]),
                    "net_income_yoy_pct": _yoy(quarterly["net_income_cny"]),
                    "inventory_yoy_pct": _yoy(quarterly["inventory_cny"]),
                    "revenue_b": _round(latest.get("revenue_cny") / 1e9, 3),
                    "inventory_b": _round(latest.get("inventory_cny") / 1e9, 3),
                }
            )
        rows.append(row)
    return {"index": index_out, "rows": rows}


def _us_comparison(root: Path) -> dict[str, object]:
    consumption = read_csv_or_empty(root / "data" / "fred" / "consumption" / "consumption.csv")
    growth = read_csv_or_empty(root / "data" / "fred" / "growth" / "growth.csv")
    inflation = read_csv_or_empty(root / "data" / "fred" / "inflation" / "inflation.csv")
    producer = read_csv_or_empty(root / "data" / "fred" / "producer_prices" / "producer_prices.csv")
    demand = real_demand_block(consumption, growth)
    cards = demand.get("cards", {})
    result: dict[str, object] = {
        "real_dpi_yoy_pct": cards.get("real_dpi_yoy"),
        "real_pce_yoy_pct": cards.get("real_pce_yoy"),
        "demand_as_of": demand.get("as_of"),
    }
    for key, frame, column in [
        ("cpi_yoy_pct", inflation, "CPI"),
        ("ppi_yoy_pct", producer, "PPI_FD"),
    ]:
        if not frame.empty and column in frame:
            series = frame[column].dropna()
            if len(series) >= 13:
                result[key] = _round((float(series.iloc[-1]) / float(series.iloc[-13]) - 1) * 100)
                result[f"{key.split('_')[0]}_as_of"] = series.index[-1].strftime("%Y-%m-%d")
    return result


def generate_china_overview(root: Path = ROOT) -> dict[str, object]:
    household = household_block(root)
    monthly_path = root / "data" / "china" / "nbs_monthly.csv"
    monthly = read_csv_or_empty(monthly_path) if monthly_path.exists() else pd.DataFrame()
    monthly_out: dict[str, object] = {}
    if not monthly.empty:
        latest = monthly.iloc[-1]
        monthly_out = {
            "as_of": monthly.index[-1].strftime("%Y-%m-%d"),
            **{column: _round(latest[column]) for column in monthly.columns},
        }
    a_shares = a_share_block(root)
    us = _us_comparison(root)
    signals = []
    if household:
        signals.append(
            {
                "title": "居民收入与消费",
                "text": (
                    f"实际收入累计同比 {household['income_real_yoy_pct']}%，实际消费累计同比 "
                    f"{household['consumption_real_yoy_pct']}%，差值 {household['gap_pp']}pp；"
                    f"差值连续 {household['gap_above_2pp_quarters']} 个季度超过 2pp。"
                ),
            }
        )
    if a_shares["index"]:
        signals.append(
            {
                "title": "A 股价格确认",
                "text": (
                    f"创业板指{a_shares['index']['scope']}回撤 "
                    f"{a_shares['index']['drawdown_pct']}%，"
                    f"已完成月线回撤 {a_shares['index']['monthly_drawdown_pct']}%。"
                ),
            }
        )
    dates = [household.get("as_of"), monthly_out.get("as_of"), a_shares["index"].get("as_of")]
    return {
        "generator": "rules",
        "as_of": max((value for value in dates if value), default=None),
        "household": household,
        "monthly": monthly_out,
        "a_shares": a_shares,
        "us": us,
        "signals": signals,
    }


def _series_pairs(s: pd.Series, limit: int = 140, digits: int = 2) -> list[list[object]]:
    return series_pairs(s, limit=limit, digits=digits)


def generate_cn_inflation(root: Path = ROOT) -> dict[str, object]:
    """中国通胀与内需专题（CPI/PPI 剪刀差、社零、季度居民收支、房地产、中美对照）。"""
    household = household_block(root)
    monthly = read_csv_or_empty(root / "data" / "china" / "nbs_monthly.csv")
    us = _us_comparison(root)

    cards: dict[str, object] = {}
    series: dict[str, list[list[object]]] = {}
    monthly_as_of = None
    if not monthly.empty:
        monthly_as_of = monthly.index[-1].strftime("%Y-%m-%d")
        for col in (
            "nbs_cpi_yoy_pct",
            "nbs_ppi_yoy_pct",
            "nbs_retail_sales_yoy_pct",
            "nbs_retail_sales_ytd_yoy_pct",
            "nbs_real_estate_investment_ytd_yoy_pct",
            "nbs_new_commercial_floor_space_sold_ytd_yoy_pct",
        ):
            if col in monthly.columns:
                s = pd.to_numeric(monthly[col], errors="coerce").dropna()
                cards[col] = _round(s.iloc[-1]) if not s.empty else None
                series[col] = _series_pairs(s)
        if {"nbs_cpi_yoy_pct", "nbs_ppi_yoy_pct"} <= set(monthly.columns):
            cpi = pd.to_numeric(monthly["nbs_cpi_yoy_pct"], errors="coerce")
            ppi = pd.to_numeric(monthly["nbs_ppi_yoy_pct"], errors="coerce")
            gap = (cpi - ppi).dropna()
            cards["cpi_ppi_gap_pp"] = _round(gap.iloc[-1]) if not gap.empty else None
            series["cpi_ppi_gap_pp"] = _series_pairs(gap)

    signals: list[dict[str, str]] = []
    cpi_v = cards.get("nbs_cpi_yoy_pct")
    ppi_v = cards.get("nbs_ppi_yoy_pct")
    if cpi_v is not None and ppi_v is not None:
        tone = (
            "CPI 与 PPI 同步位于正区间，价格环境温和修复"
            if cpi_v > 0 and ppi_v > 0
            else (
                "上游工业品通缩压力尚未出清，下游消费价格偏弱"
                if ppi_v < 0
                else "消费价格与出厂价格分化"
            )
        )
        signals.append(
            {
                "title": "价格周期与 CPI−PPI 剪刀差",
                "text": (
                    f"中国 CPI 同比 {cpi_v:+.2f}%、PPI 同比 {ppi_v:+.2f}%，"
                    f"CPI−PPI 剪刀差 {cards.get('cpi_ppi_gap_pp'):+.2f}pp；{tone}。"
                ),
            }
        )
    ret_v = cards.get("nbs_retail_sales_yoy_pct")
    re_v = cards.get("nbs_real_estate_investment_ytd_yoy_pct")
    if ret_v is not None or re_v is not None:
        signals.append(
            {
                "title": "内需消费与房地产",
                "text": (f"社零当月同比 {ret_v:+.2f}%，" if ret_v is not None else "")
                + (
                    f"房地产开发投资累计同比 {re_v:+.2f}%、新建商品房销售面积累计同比 "
                    f"{cards.get('nbs_new_commercial_floor_space_sold_ytd_yoy_pct'):+.2f}%。"
                    if re_v is not None
                    and cards.get("nbs_new_commercial_floor_space_sold_ytd_yoy_pct") is not None
                    else ""
                ),
            }
        )
    if household:
        signals.append(
            {
                "title": "居民收入与消费倾向",
                "text": (
                    f"实际人均可支配收入累计同比 {household['income_real_yoy_pct']}%、"
                    f"消费支出累计同比 {household['consumption_real_yoy_pct']}%，"
                    f"增速差 {household['gap_pp']}pp"
                    f"（连续 {household['gap_above_2pp_quarters']} 季超 2pp）。"
                ),
            }
        )

    dates = [monthly_as_of, household.get("as_of")]
    as_of = max((d for d in dates if d), default=None)
    summary_line = (
        f"CPI {cpi_v:+.1f}% / PPI {ppi_v:+.1f}%，社零同比 {ret_v:+.1f}%，地产投资累计 {re_v:+.1f}%"
        if cpi_v is not None and ppi_v is not None and ret_v is not None and re_v is not None
        else (signals[0]["text"].rstrip("。") if signals else "")
    )
    return {
        "generator": "rules",
        "as_of": as_of,
        "monthly_as_of": monthly_as_of,
        "household_as_of": household.get("as_of"),
        "summary_line": summary_line,
        "cards": cards,
        "household": household,
        "us": us,
        "series": series,
        "signals": signals,
    }


def generate_cn_growth(root: Path = ROOT) -> dict[str, object]:
    """中国景气与外贸专题（PMI 分项热力、新订单减产成品库存动能、工业增加值、月度外贸）。"""
    pmi = read_csv_or_empty(root / "data" / "china" / "macro" / "pmi.csv")
    ind = read_csv_or_empty(root / "data" / "china" / "macro" / "industrial.csv")
    trade = read_csv_or_empty(root / "data" / "china" / "macro" / "trade.csv")

    pmi_as_of = pmi.index[-1].strftime("%Y-%m-%d") if not pmi.empty else None
    ind_as_of = ind.index[-1].strftime("%Y-%m-%d") if not ind.empty else None
    trade_as_of = trade.index[-1].strftime("%Y-%m-%d") if not trade.empty else None

    cards: dict[str, object] = {}
    pmi_table: list[dict[str, object]] = []
    momentum_series: list[list[object]] = []
    if not pmi.empty:
        latest = pmi.iloc[-1]
        for col in pmi.columns:
            cards[col] = _round(latest.get(col))
        if {"mfg_new_orders", "mfg_finished_inventory"} <= set(pmi.columns):
            mom = (
                pd.to_numeric(pmi["mfg_new_orders"], errors="coerce")
                - pd.to_numeric(pmi["mfg_finished_inventory"], errors="coerce")
            ).dropna()
            cards["pmi_order_inv_gap"] = _round(mom.iloc[-1]) if not mom.empty else None
            momentum_series = _series_pairs(mom)
        for dt, row in pmi.tail(8).iloc[::-1].iterrows():
            pmi_table.append(
                {
                    "date": dt.strftime("%Y-%m"),
                    "mfg_pmi": _round(row.get("mfg_pmi"), 1),
                    "mfg_production": _round(row.get("mfg_production"), 1),
                    "mfg_new_orders": _round(row.get("mfg_new_orders"), 1),
                    "mfg_new_export_orders": _round(row.get("mfg_new_export_orders"), 1),
                    "mfg_finished_inventory": _round(row.get("mfg_finished_inventory"), 1),
                    "mfg_raw_material_price": _round(row.get("mfg_raw_material_price"), 1),
                    "mfg_ex_factory_price": _round(row.get("mfg_ex_factory_price"), 1),
                    "non_mfg_pmi": _round(row.get("non_mfg_pmi"), 1),
                    "composite_pmi": _round(row.get("composite_pmi"), 1),
                }
            )

    if not ind.empty:
        for col in ("industrial_va_yoy_pct", "industrial_va_ytd_yoy_pct", "high_tech_mfg_yoy_pct"):
            if col in ind.columns:
                s = pd.to_numeric(ind[col], errors="coerce").dropna()
                cards[col] = _round(s.iloc[-1]) if not s.empty else None

    if not trade.empty:
        trade_cols = (
            "exports_yoy_pct",
            "imports_yoy_pct",
            "trade_balance_b_usd",
            "total_trade_yoy_pct",
        )
        for col in trade_cols:
            if col in trade.columns:
                s = pd.to_numeric(trade[col], errors="coerce").dropna()
                cards[col] = _round(s.iloc[-1]) if not s.empty else None

    signals: list[dict[str, str]] = []
    mfg_v = cards.get("mfg_pmi")
    if mfg_v is not None:
        zone = (
            "位于荣枯线上方、制造业景气扩张" if mfg_v >= 50.0 else "处于荣枯线下方、制造业景气偏弱"
        )
        gap_v = cards.get("pmi_order_inv_gap")
        signals.append(
            {
                "title": "PMI 景气与产需动能",
                "text": (
                    f"制造业 PMI 报 {mfg_v:.1f}（非制造业 {cards.get('non_mfg_pmi')}、"
                    f"综合 {cards.get('composite_pmi')}），{zone}；"
                    + (f"新订单减产成品库存差值为 {gap_v:+.1f}。" if gap_v is not None else "")
                ),
            }
        )
    if cards.get("industrial_va_yoy_pct") is not None:
        ind_yoy = cards["industrial_va_yoy_pct"]
        ind_ytd = cards.get("industrial_va_ytd_yoy_pct")
        ht_yoy = cards.get("high_tech_mfg_yoy_pct")
        signals.append(
            {
                "title": "工业生产与高技术制造",
                "text": (
                    f"规模以上工业增加值当月同比 {ind_yoy:+.1f}%（累计 {ind_ytd}%），"
                    + (f"其中高技术制造业同比 {ht_yoy:+.1f}%。" if ht_yoy is not None else "")
                ),
            }
        )
    if cards.get("exports_yoy_pct") is not None:
        exp_yoy = cards["exports_yoy_pct"]
        imp_yoy = cards.get("imports_yoy_pct")
        bal_usd = cards.get("trade_balance_b_usd")
        bal_txt = f"，单月贸易顺差 {bal_usd:.1f} 十亿美元。" if bal_usd is not None else "。"
        signals.append(
            {
                "title": "货物进出口外需表现",
                "text": (
                    f"单月货物出口同比 {exp_yoy:+.1f}%、"
                    f"进口同比 {imp_yoy:+.1f}%（美元口径）{bal_txt}"
                ),
            }
        )

    dates = [pmi_as_of, ind_as_of, trade_as_of]
    as_of = max((d for d in dates if d), default=None)
    ind_v = cards.get("industrial_va_yoy_pct")
    exp_v = cards.get("exports_yoy_pct")
    summary_line = (
        f"制造业 PMI {mfg_v:.1f}，工业增加值 {ind_v:+.1f}%，出口同比 {exp_v:+.1f}%"
        if mfg_v is not None and ind_v is not None and exp_v is not None
        else (signals[0]["text"].rstrip("。") if signals else "")
    )
    return {
        "generator": "rules",
        "as_of": as_of,
        "pmi_as_of": pmi_as_of,
        "industrial_as_of": ind_as_of,
        "trade_as_of": trade_as_of,
        "summary_line": summary_line,
        "cards": cards,
        "pmi_table": pmi_table,
        "series": {
            "mfg_pmi": _series_pairs(pmi["mfg_pmi"]) if "mfg_pmi" in pmi.columns else [],
            "non_mfg_pmi": (
                _series_pairs(pmi["non_mfg_pmi"]) if "non_mfg_pmi" in pmi.columns else []
            ),
            "composite_pmi": (
                _series_pairs(pmi["composite_pmi"]) if "composite_pmi" in pmi.columns else []
            ),
            "pmi_order_inv_gap": momentum_series,
            "industrial_va_yoy_pct": (
                _series_pairs(ind["industrial_va_yoy_pct"])
                if "industrial_va_yoy_pct" in ind.columns
                else []
            ),
            "high_tech_mfg_yoy_pct": (
                _series_pairs(ind["high_tech_mfg_yoy_pct"])
                if "high_tech_mfg_yoy_pct" in ind.columns
                else []
            ),
            "exports_yoy_pct": (
                _series_pairs(trade["exports_yoy_pct"])
                if "exports_yoy_pct" in trade.columns
                else []
            ),
            "imports_yoy_pct": (
                _series_pairs(trade["imports_yoy_pct"])
                if "imports_yoy_pct" in trade.columns
                else []
            ),
            "trade_balance_b_usd": (
                _series_pairs(trade["trade_balance_b_usd"])
                if "trade_balance_b_usd" in trade.columns
                else []
            ),
        },
        "signals": signals,
    }


if __name__ == "__main__":
    import json

    print(json.dumps(generate_china_overview(), ensure_ascii=False, indent=2, default=str))
