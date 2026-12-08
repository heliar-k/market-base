from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd

from src.analysis_utils import latest, read_csv_or_empty
from src.config import ROOT

PRIMARY_GPUS = ("A100", "H100", "H200", "B200", "B300")
SECONDARY_GPUS = ("RTX5090", "RTXPRO6000")
FORWARD_GPUS = ("H100", "B200", "A100")
WEEKLY_GPUS = ("H100", "H200", "A100", "B200", "B300")
THIN_MAE_THRESHOLD = 0.15
THIN_MAX_ERR_THRESHOLD = 0.35


def _round(value: float | None, digits: int = 2) -> float | None:
    if value is None or pd.isna(value):
        return None
    val = float(value)
    if math.isnan(val) or math.isinf(val):
        return None
    return round(val, digits)


def _chg_pct_days(series: pd.Series, days: int, max_gap_days: int = 4) -> float | None:
    """按自然日窗口取涨跌幅，避免漏日导致行偏移静默拉长周期。"""
    clean = series.dropna().sort_index()
    if len(clean) < 2:
        return None
    last_dt = clean.index[-1]
    target = last_dt - pd.Timedelta(days=days)
    older = clean.loc[clean.index <= target]
    if older.empty:
        return None
    ref_dt = older.index[-1]
    if (target - ref_dt).days > max_gap_days:
        return None
    prev = float(older.iloc[-1])
    cur = float(clean.iloc[-1])
    if prev <= 0 or math.isinf(prev) or math.isinf(cur):
        return None
    return round((cur / prev - 1) * 100, 2)


def _pava_nonincreasing(values: list[float], weights: list[float]) -> list[float]:
    blocks: list[list[float | int]] = []
    for y, w in zip(values, weights):
        weight = float(w)
        if weight <= 0:
            raise ValueError("PAVA 权重必须为正，应先过滤零持仓档位")
        blocks.append([float(y) * weight, weight, 1])
        while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) < (
            blocks[-1][0] / blocks[-1][1]
        ):
            right = blocks.pop()
            blocks[-1][0] += right[0]
            blocks[-1][1] += right[1]
            blocks[-1][2] += right[2]
    result: list[float] = []
    for weighted_sum, total_weight, count in blocks:
        result.extend([float(weighted_sum) / float(total_weight)] * int(count))
    return result


def _median_from_survival(strikes: list[float], probs: list[float]) -> float | None:
    if not strikes or probs[0] < 0.5 or probs[-1] > 0.5:
        return None
    # PAVA 平台恰好落在 0.5 时取平台首尾中点，保证起点平台与内部平台口径一致
    eq = [idx for idx, p in enumerate(probs) if abs(p - 0.5) < 1e-12]
    if eq:
        return (strikes[eq[0]] + strikes[eq[-1]]) / 2
    for idx in range(len(strikes) - 1):
        p0, p1 = probs[idx], probs[idx + 1]
        if p0 > 0.5 > p1:
            ratio = (p0 - 0.5) / (p0 - p1)
            return strikes[idx] + ratio * (strikes[idx + 1] - strikes[idx])
    return None


def _read_plain(path: Path) -> pd.DataFrame:
    return read_csv_or_empty(path, index_col=None)


def _series_pairs(series: pd.Series, digits: int = 2) -> list[list[object]]:
    clean = series.replace([float("inf"), float("-inf")], pd.NA).dropna()
    return [[dt.strftime("%Y-%m-%d"), round(float(val), digits)] for dt, val in clean.items()]


def _build_spot(ornn: pd.DataFrame) -> dict[str, object]:
    if ornn.empty:
        return {
            "as_of": None,
            "primary_gpus": list(PRIMARY_GPUS),
            "secondary_gpus": list(SECONDARY_GPUS),
            "series": {},
            "ratios": {},
            "ratio_latest": {},
            "summary": [],
            "latest_map": {},
        }

    ornn = ornn.sort_index()
    as_of = ornn.index[-1].strftime("%Y-%m-%d")
    series: dict[str, list[list[object]]] = {}
    summary: list[dict[str, object]] = []
    latest_map: dict[str, float | None] = {}

    for gpu in (*PRIMARY_GPUS, *SECONDARY_GPUS):
        if gpu not in ornn.columns:
            continue
        col = pd.to_numeric(ornn[gpu], errors="coerce").dropna()
        col = col[col > 0]
        if col.empty:
            continue
        cur = latest(col)
        latest_map[gpu] = _round(cur, 2)
        series[gpu] = _series_pairs(col, 2)
        high_90 = float(col.tail(90).max())
        low_90 = float(col.tail(90).min())
        pct_rank = float((col <= cur).mean() * 100) if cur is not None else None
        summary.append(
            {
                "gpu": gpu,
                "group": "primary" if gpu in PRIMARY_GPUS else "secondary",
                "current": _round(cur, 2),
                "chg_5d_pct": _chg_pct_days(col, 5),
                "chg_30d_pct": _chg_pct_days(col, 30),
                "low_90d": _round(low_90, 2),
                "high_90d": _round(high_90, 2),
                "pct_rank": _round(pct_rank, 1),
            }
        )

    ratios: dict[str, list[list[object]]] = {}
    ratio_latest: dict[str, dict[str, float | None]] = {}
    if "H100" in ornn.columns:
        h100 = pd.to_numeric(ornn["H100"], errors="coerce")
        h100_pos = h100.where(h100 > 0)
        for num_gpu in ("B200", "B300", "H200"):
            if num_gpu not in ornn.columns:
                continue
            num_s = pd.to_numeric(ornn[num_gpu], errors="coerce")
            ratio_s = (num_s / h100_pos).replace([float("inf"), float("-inf")], pd.NA).dropna()
            if ratio_s.empty:
                continue
            key = f"{num_gpu}/H100"
            ratios[key] = _series_pairs(ratio_s, 3)
            ratio_latest[key] = {
                "current": _round(latest(ratio_s), 2),
                "chg_30d_pct": _chg_pct_days(ratio_s, 30),
            }

    return {
        "as_of": as_of,
        "primary_gpus": list(PRIMARY_GPUS),
        "secondary_gpus": list(SECONDARY_GPUS),
        "series": series,
        "ratios": ratios,
        "ratio_latest": ratio_latest,
        "summary": summary,
        "latest_map": latest_map,
    }


def _forward_regime_label(spread_pct: float | None) -> str:
    if spread_pct is None:
        return "数据不足"
    if spread_pct > 3.0:
        return "Contango"
    if spread_pct < -3.0:
        return "Backwardation"
    return "平坦"


def _read_kalshi_status(path: Path) -> dict[str, object] | None:
    """抓取器每次运行后落的 Kalshi 状态；缺失（如旧数据目录）返回 None。"""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _build_forward(
    forward_df: pd.DataFrame,
    spot_map: dict[str, float | None],
    kalshi_status: dict[str, object] | None = None,
) -> dict[str, object]:
    status = {
        "state": (kalshi_status or {}).get("state") or "unknown",
        "last_checked": (kalshi_status or {}).get("last_checked"),
        "active_strikes": (kalshi_status or {}).get("active_strikes"),
    }
    if forward_df.empty:
        return {
            "as_of": None,
            "gpus": [],
            "status": status,
            "term_structure": {},
            "regimes": {},
            "ladders": {},
            "spot_anchor": {g: spot_map.get(g) for g in FORWARD_GPUS},
        }

    latest_day = str(forward_df["date"].max())
    snap = forward_df[forward_df["date"] == latest_day].copy()
    term_structure: dict[str, list[dict[str, object]]] = {}
    regimes: dict[str, dict[str, object]] = {}
    ladders: dict[str, dict[str, dict[str, object]]] = {}

    for gpu in FORWARD_GPUS:
        sub = snap[snap["gpu"] == gpu]
        if sub.empty:
            continue
        spot = spot_map.get(gpu)
        months_list: list[dict[str, object]] = []
        gpu_ladders: dict[str, dict[str, object]] = {}

        for month, group in sub.groupby("contract_month", sort=True):
            ordered = group.sort_values("strike")
            all_strikes = [float(x) for x in ordered["strike"].tolist()]
            all_probs = [float(x) for x in ordered["yes_price"].tolist()]
            all_ois = [float(x) for x in ordered["open_interest"].fillna(0).tolist()]

            # 零持仓档位多为未成交占位价（如 0.50），不参与保序与中位估计
            active = [(s, p, oi) for s, p, oi in zip(all_strikes, all_probs, all_ois) if oi > 0]
            placeholder_count = len(all_strikes) - len(active)

            if len(active) < 2:
                mae = None
                max_err = None
                thin = True
                implied = None
            else:
                a_strikes = [x[0] for x in active]
                a_probs = [x[1] for x in active]
                a_ois = [x[2] for x in active]
                mono = _pava_nonincreasing(a_probs, a_ois)
                errs = [abs(a - b) for a, b in zip(a_probs, mono)]
                mae = round(sum(errs) / len(errs), 3)
                max_err = round(max(errs), 3)
                # 双闸门：平均偏差拦整体错乱，最大单档偏差拦 ≥7 档里的极端坏报价
                thin = mae > THIN_MAE_THRESHOLD or max_err > THIN_MAX_ERR_THRESHOLD
                implied = None if thin else _round(_median_from_survival(a_strikes, mono), 2)

            diff_pct = (
                _round((implied / spot - 1) * 100, 1)
                if implied is not None and spot and spot > 0
                else None
            )
            total_oi = round(sum(all_ois), 1)
            expiry = str(ordered["expiry"].iloc[0])
            month_str = str(month)

            months_list.append(
                {
                    "contract_month": month_str,
                    "label": month_str[:7],
                    "expiry": expiry,
                    "implied_median": implied,
                    "spot_diff_pct": diff_pct,
                    "open_interest": total_oi,
                    "strikes_count": len(active),
                    "placeholder_strikes": placeholder_count,
                    "monotonicity_mae": mae,
                    "max_abs_err": max_err,
                    "thin": thin,
                }
            )
            gpu_ladders[month_str] = {
                "contract_month": month_str,
                "label": month_str[:7],
                "expiry": expiry,
                "implied_median": implied,
                "open_interest": total_oi,
                "strikes_count": len(active),
                "placeholder_strikes": placeholder_count,
                "monotonicity_mae": mae,
                "max_abs_err": max_err,
                "thin": thin,
                "strikes": [
                    {
                        "strike": round(s, 2),
                        "yes_price": round(p, 4),
                        "open_interest": round(oi, 1),
                        "zero_oi": oi <= 0,
                    }
                    for s, p, oi in zip(all_strikes, all_probs, all_ois)
                ],
            }

        term_structure[gpu] = months_list
        ladders[gpu] = gpu_ladders

        valid = [m for m in months_list if m["implied_median"] is not None]
        front = valid[0] if valid else None
        # 远期取第 3 个合约月起全部通过质量闸门的有效月，按 OI 加权防止极薄月份绑架结论
        far_pool = [m for m in months_list[2:] if m["implied_median"] is not None]
        if not far_pool and len(valid) >= 2:
            far_pool = valid[1:]
        far_oi_total = sum(float(m["open_interest"]) for m in far_pool)
        mid_far_avg = (
            _round(
                sum(float(m["implied_median"]) * float(m["open_interest"]) for m in far_pool)
                / far_oi_total,
                2,
            )
            if far_pool and far_oi_total > 0
            else None
        )
        far_eq_avg = (
            _round(sum(float(m["implied_median"]) for m in far_pool) / len(far_pool), 2)
            if far_pool
            else None
        )
        far_month = valid[-1] if valid else None
        all_oi_total = sum(float(m["open_interest"]) for m in months_list)
        peak_m = max(months_list, key=lambda m: float(m["open_interest"])) if months_list else None
        peak_oi_share = (
            _round(float(peak_m["open_interest"]) / all_oi_total * 100, 1)
            if peak_m and all_oi_total > 0
            else None
        )
        spread_pct = (
            _round((mid_far_avg / spot - 1) * 100, 1)
            if mid_far_avg is not None and spot and spot > 0
            else None
        )
        regimes[gpu] = {
            "label": _forward_regime_label(spread_pct),
            "spread_pct": spread_pct,
            "spot": spot,
            "front_month": front["label"] if front else None,
            "front_price": front["implied_median"] if front else None,
            "mid_far_avg": mid_far_avg,
            "far_eq_avg": far_eq_avg,
            "far_month": far_month["label"] if far_month else None,
            "far_price": far_month["implied_median"] if far_month else None,
            "peak_oi_month": peak_m["label"] if peak_m else None,
            "peak_oi_share_pct": peak_oi_share,
            "valid_months": len(valid),
            "total_months": len(months_list),
        }

    return {
        "as_of": latest_day,
        "gpus": [g for g in FORWARD_GPUS if g in term_structure],
        "status": status,
        "term_structure": term_structure,
        "regimes": regimes,
        "ladders": ladders,
        "spot_anchor": {g: spot_map.get(g) for g in FORWARD_GPUS},
    }


def _pick_list_sku(rows: pd.DataFrame) -> tuple[float | None, str | None]:
    if rows.empty:
        return None, None
    eight_gpu = rows[rows["gpu_count"] == 8]
    pool = eight_gpu if not eight_gpu.empty else rows
    # 并列按 sku 名称确定性排序，避免结果随 CSV 行序漂移
    chosen = pool.sort_values(["per_gpu_hour", "sku"]).iloc[0]
    return _round(float(chosen["per_gpu_hour"]), 2), str(chosen["sku"])


def _build_ladder(
    quotes_df: pd.DataFrame,
    weekly_df: pd.DataFrame,
    list_df: pd.DataFrame,
    spot_map: dict[str, float | None],
) -> dict[str, object]:
    vast_as_of = str(quotes_df["date"].max()) if not quotes_df.empty else None
    weekly_as_of = str(weekly_df["date"].max()) if not weekly_df.empty else None
    list_as_of = str(list_df["date"].max()) if not list_df.empty else None

    vast_snap = quotes_df[quotes_df["date"] == vast_as_of] if vast_as_of else pd.DataFrame()
    weekly_snap = weekly_df[weekly_df["date"] == weekly_as_of] if weekly_as_of else pd.DataFrame()
    list_snap = list_df[list_df["date"] == list_as_of] if list_as_of else pd.DataFrame()

    rows: list[dict[str, object]] = []
    for gpu in PRIMARY_GPUS:
        v_row = vast_snap[vast_snap["gpu"] == gpu] if not vast_snap.empty else pd.DataFrame()
        v = v_row.iloc[0] if not v_row.empty else None
        vast_min = _round(float(v["min"]), 2) if v is not None and pd.notna(v["min"]) else None
        vast_p50 = _round(float(v["p50"]), 2) if v is not None and pd.notna(v["p50"]) else None
        vast_p90 = _round(float(v["p90"]), 2) if v is not None and pd.notna(v["p90"]) else None
        vast_max = _round(float(v["max"]), 2) if v is not None and pd.notna(v["max"]) else None
        vast_offerings = int(v["offerings"]) if v is not None and pd.notna(v["offerings"]) else None
        vast_providers = int(v["providers"]) if v is not None and pd.notna(v["providers"]) else None
        vast_disp = (
            _round(vast_p90 / vast_p50, 2)
            if vast_p90 is not None and vast_p50 and vast_p50 > 0
            else None
        )

        w_sub = weekly_snap[weekly_snap["gpu"] == gpu] if not weekly_snap.empty else pd.DataFrame()
        gd_od_s = (
            w_sub[w_sub["billing_type"] == "ON_DEMAND"]["p50"].dropna()
            if not w_sub.empty
            else pd.Series(dtype=float)
        )
        gd_od = _round(float(gd_od_s.iloc[0]), 2) if not gd_od_s.empty else None
        gd_r12_s = (
            w_sub[(w_sub["billing_type"] == "RESERVATION") & (w_sub["reservation_months"] == 12)][
                "p50"
            ].dropna()
            if not w_sub.empty
            else pd.Series(dtype=float)
        )
        gd_r12 = _round(float(gd_r12_s.iloc[0]), 2) if not gd_r12_s.empty else None

        l_sub = list_snap[list_snap["gpu"] == gpu] if not list_snap.empty else pd.DataFrame()
        aws_px, aws_sku = (
            _pick_list_sku(l_sub[l_sub["provider"] == "aws"]) if not l_sub.empty else (None, None)
        )
        azure_px, azure_sku = (
            _pick_list_sku(l_sub[l_sub["provider"] == "azure"]) if not l_sub.empty else (None, None)
        )

        ornn_spot = spot_map.get(gpu)
        if all(x is None for x in (vast_p50, ornn_spot, gd_od, gd_r12, aws_px, azure_px)):
            continue

        aws_mult = (
            _round(aws_px / ornn_spot, 2)
            if aws_px is not None and ornn_spot and ornn_spot > 0
            else None
        )

        tri = [x for x in (ornn_spot, vast_p50, gd_od) if x is not None and x > 0]
        divergence_pct = _round((max(tri) / min(tri) - 1) * 100, 1) if len(tri) >= 2 else None

        rows.append(
            {
                "gpu": gpu,
                "vast_min": vast_min,
                "vast_p50": vast_p50,
                "vast_p90": vast_p90,
                "vast_max": vast_max,
                "vast_offerings": vast_offerings,
                "vast_providers": vast_providers,
                "vast_dispersion": vast_disp,
                "ornn_spot": ornn_spot,
                "gd_on_demand": gd_od,
                "gd_reservation_12m": gd_r12,
                "aws_list": aws_px,
                "aws_sku": aws_sku,
                "azure_list": azure_px,
                "azure_sku": azure_sku,
                "aws_vs_ornn_mult": aws_mult,
                "divergence_pct": divergence_pct,
                "divergence_alert": bool(divergence_pct is not None and divergence_pct >= 25.0),
            }
        )

    list_skus = (
        [
            {
                "gpu": str(r["gpu"]),
                "provider": str(r["provider"]).upper(),
                "sku": str(r["sku"]),
                "gpu_count": int(r["gpu_count"]),
                "price_hour": _round(float(r["price_hour"]), 2),
                "per_gpu_hour": _round(float(r["per_gpu_hour"]), 2),
            }
            for _, r in list_snap.sort_values(["gpu", "provider", "per_gpu_hour", "sku"]).iterrows()
        ]
        if not list_snap.empty
        else []
    )

    return {
        "as_of": {
            "vast": vast_as_of,
            "weekly": weekly_as_of,
            "list": list_as_of,
        },
        "rows": rows,
        "list_skus": list_skus,
    }


def _build_weekly(weekly_df: pd.DataFrame) -> dict[str, object]:
    if weekly_df.empty:
        return {"as_of": None, "gpus": [], "series": {}, "latest": {}}

    df = weekly_df.copy()
    df["date"] = pd.to_datetime(df["date"], format="ISO8601")
    as_of = df["date"].max().strftime("%Y-%m-%d")

    series: dict[str, dict[str, list[list[object]]]] = {}
    latest_info: dict[str, dict[str, float | None]] = {}

    for gpu in WEEKLY_GPUS:
        sub = df[df["gpu"] == gpu]
        if sub.empty:
            continue
        od = (
            sub[sub["billing_type"] == "ON_DEMAND"]
            .sort_values("date")
            .drop_duplicates("date")
            .set_index("date")["p50"]
            .dropna()
        )
        r12 = (
            sub[(sub["billing_type"] == "RESERVATION") & (sub["reservation_months"] == 12)]
            .sort_values("date")
            .drop_duplicates("date")
            .set_index("date")["p50"]
            .dropna()
        )
        spot = (
            sub[sub["billing_type"] == "SPOT"]
            .sort_values("date")
            .drop_duplicates("date")
            .set_index("date")["p50"]
            .dropna()
        )
        if od.empty and r12.empty:
            continue

        joined = pd.concat({"od": od, "r12": r12}, axis=1).dropna()
        joined = joined[joined["od"] > 0]
        discount = (
            ((1 - joined["r12"] / joined["od"]) * 100)
            if not joined.empty
            else pd.Series(dtype=float)
        )

        series[gpu] = {
            "on_demand": _series_pairs(od, 2),
            "reservation_12m": _series_pairs(r12, 2),
            "spot": _series_pairs(spot, 2),
            "discount_12m_pct": _series_pairs(discount, 1),
        }
        latest_info[gpu] = {
            "on_demand": _round(latest(od), 2),
            "reservation_12m": _round(latest(r12), 2),
            "spot": _round(latest(spot), 2),
            "discount_12m_pct": _round(latest(discount), 1),
            "on_demand_13w_chg_pct": _chg_pct_days(od, 13 * 7, max_gap_days=10),
            "on_demand_52w_chg_pct": _chg_pct_days(od, 52 * 7, max_gap_days=10),
        }

    return {
        "as_of": as_of,
        "gpus": [g for g in WEEKLY_GPUS if g in series],
        "series": series,
        "latest": latest_info,
    }


def _classify_generation_shift(
    h_chg: float | None, b_chg: float | None, ratio_chg: float | None
) -> str:
    if h_chg is None or b_chg is None:
        return "代际比值已建立基线，随日频累积观察切换斜率。"
    if h_chg < -3 and b_chg > -2:
        return "旧卡走弱而 Blackwell 持稳，呈现典型的代际切换特征。"
    if h_chg < -3 and b_chg <= -2:
        if (b_chg - h_chg) >= 3:
            return "两代同步下行，旧卡跌幅更深，兼具周期转弱与代际替代特征。"
        return "H100 与 B200 同步下行，属于跨代际的需求降温信号。"
    if h_chg > 3 and b_chg < -2:
        return "H100 走强而 B200 走弱，前沿新卡溢价收敛。"
    if b_chg > 3:
        return "B200 价格走强，新卡溢价扩张反映前沿训练需求旺盛。"
    if abs(h_chg - b_chg) < 3:
        return "各代际价格变动幅度接近，代际结构维持均衡。"
    if ratio_chg is not None and ratio_chg > 0:
        return "代际表现分化，B200 相对 H100 溢价走阔。"
    return "代际表现分化，B200 相对 H100 溢价收窄。"


def _build_judgments(
    spot: dict[str, object],
    forward: dict[str, object],
    ladder: dict[str, object],
    weekly: dict[str, object],
) -> list[dict[str, str]]:
    summary_map = {r["gpu"]: r for r in spot.get("summary", [])}
    h100 = summary_map.get("H100")
    b200 = summary_map.get("B200")
    b300 = summary_map.get("B300")

    # 1. 近期供需
    if h100 and h100["current"] is not None:
        c30 = h100["chg_30d_pct"]
        if c30 is not None and c30 <= -5:
            tone = f"H100 现货近 30 日下跌 {abs(c30):.1f}%，短期供需趋松。"
        elif c30 is not None and c30 >= 5:
            tone = f"H100 现货近 30 日上涨 {c30:.1f}%，短期算力供给收紧。"
        elif c30 is not None:
            tone = f"H100 现货近 30 日变动 {c30:+.1f}%，短期价格整体平稳。"
        else:
            tone = "H100 现货样本尚短，关注日度变化。"
        ladder_h100 = next((r for r in ladder["rows"] if r["gpu"] == "H100"), None)
        vast_note = (
            f"Ornn 报 ${h100['current']:.2f}/卡·时；Vast 可租中位 ${ladder_h100['vast_p50']:.2f}"
            f"（{ladder_h100['vast_offerings']} 条挂单 / "
            f"{ladder_h100['vast_providers']} 个 host），"
            f"AWS 挂牌倍数 {ladder_h100['aws_vs_ornn_mult']:.2f}x。"
            if ladder_h100
            and ladder_h100["vast_p50"] is not None
            and ladder_h100["aws_vs_ornn_mult"]
            else f"Ornn 报 ${h100['current']:.2f}/卡·时。"
        )
        near_body = f"{tone}\n{vast_note}"
    else:
        near_body = "Ornn 现货数据缺失，暂无法研判近期供需。"

    # 2. 代际切换
    ratios = spot.get("ratio_latest") or {}
    r_b200 = ratios.get("B200/H100", {})
    r_b300 = ratios.get("B300/H100", {})
    if b200 and h100 and r_b200.get("current") is not None:
        gen_head = _classify_generation_shift(
            h100["chg_30d_pct"], b200["chg_30d_pct"], r_b200.get("chg_30d_pct")
        )
        b300_part = f" · B300/H100 {r_b300['current']:.2f}x" if r_b300.get("current") else ""
        chg_part = (
            f"（30 日 {r_b200['chg_30d_pct']:+.1f}%）"
            if r_b200.get("chg_30d_pct") is not None
            else ""
        )
        b300_px = f"、B300 ${b300['current']:.2f}" if b300 and b300["current"] is not None else ""
        gen_body = (
            f"{gen_head}\n"
            f"当前 B200/H100 = {r_b200['current']:.2f}x{chg_part}{b300_part}；"
            f"现货 B200 ${b200['current']:.2f}{b300_px}。"
        )
    else:
        gen_body = "缺少完整代际现货序列，暂无法对比代际溢价。"

    # 3. 远期预期
    h_reg = forward.get("regimes", {}).get("H100")
    b_reg = forward.get("regimes", {}).get("B200")
    w_h100 = weekly.get("latest", {}).get("H100") or {}
    if h_reg and h_reg["spread_pct"] is not None:
        sp = h_reg["spread_pct"]
        if sp < -3:
            fwd_head = (
                f"H100 远期呈贴水结构（OI 加权远月较现货 {sp:+.1f}%），市场计价未来租金下行。"
            )
        elif sp > 3:
            fwd_head = (
                f"H100 远期呈升水结构（OI 加权远月较现货 {sp:+.1f}%），市场预期算力维持紧平衡。"
            )
        else:
            fwd_head = f"H100 远期曲线平坦（OI 加权远月较现货 {sp:+.1f}%），市场预期租金横盘。"
        eq_part = (
            f"（等权 ${h_reg['far_eq_avg']:.2f}）" if h_reg.get("far_eq_avg") is not None else ""
        )
        b_part = (
            f"；B200 远月较现货 {b_reg['spread_pct']:+.1f}%（{b_reg['label']}）"
            if b_reg and b_reg.get("spread_pct") is not None
            else ""
        )
        disc_part = (
            f"；GetDeploying 12 月期长约相对按需折价 {w_h100['discount_12m_pct']:.1f}%"
            if w_h100.get("discount_12m_pct") is not None
            else ""
        )
        fwd_body = (
            f"{fwd_head}\n"
            f"Kalshi H100 近月 {h_reg['front_month']} 隐含 ${h_reg['front_price']:.2f}、"
            f"远月 OI 加权 ${h_reg['mid_far_avg']:.2f}{eq_part}{b_part}{disc_part}。"
        )
    else:
        fwd_body = "Kalshi 远期合约有效月份不足，暂无法研判期限结构。"

    return [
        {"title": "近期供需", "body": near_body},
        {"title": "代际切换", "body": gen_body},
        {"title": "远期预期", "body": fwd_body},
    ]


def generate_compute_overview(root: Path = ROOT) -> dict[str, object]:
    base = root / "data" / "compute"
    ornn_df = read_csv_or_empty(base / "ornn_index.csv")
    forward_df = _read_plain(base / "forward_curve.csv")
    quotes_df = _read_plain(base / "quotes.csv")
    weekly_df = _read_plain(base / "market_weekly.csv")
    list_df = _read_plain(base / "list_prices.csv")

    spot = _build_spot(ornn_df)
    forward = _build_forward(
        forward_df, spot["latest_map"], _read_kalshi_status(base / "kalshi_status.json")
    )
    ladder = _build_ladder(quotes_df, weekly_df, list_df, spot["latest_map"])
    weekly = _build_weekly(weekly_df)
    judgments = _build_judgments(spot, forward, ladder, weekly)

    summary_map = {r["gpu"]: r for r in spot["summary"]}
    h100_sum = summary_map.get("H100") or {}
    ratio_latest = spot.get("ratio_latest") or {}
    h100_reg = forward["regimes"].get("H100") or {}
    h100_lad = next((r for r in ladder["rows"] if r["gpu"] == "H100"), {})

    as_of_map = {
        "ornn": spot["as_of"],
        "kalshi": forward["as_of"],
        "vast": ladder["as_of"]["vast"],
        "weekly": weekly["as_of"],
        "list": ladder["as_of"]["list"],
    }
    valid_dates = [d for d in as_of_map.values() if d]

    return {
        "generator": "rules",
        "as_of": max(valid_dates) if valid_dates else None,
        "as_of_sources": as_of_map,
        "kpis": {
            "h100_spot": {
                "value": h100_sum.get("current"),
                "chg_5d_pct": h100_sum.get("chg_5d_pct"),
                "chg_30d_pct": h100_sum.get("chg_30d_pct"),
                "as_of": spot["as_of"],
            },
            "gen_spread": {
                "b200_h100": (ratio_latest.get("B200/H100") or {}).get("current"),
                "b200_h100_30d_chg": (ratio_latest.get("B200/H100") or {}).get("chg_30d_pct"),
                "b300_h100": (ratio_latest.get("B300/H100") or {}).get("current"),
                "h200_h100": (ratio_latest.get("H200/H100") or {}).get("current"),
            },
            "forward_regime": {
                "gpu": "H100",
                "label": h100_reg.get("label") or "数据不足",
                "spread_pct": h100_reg.get("spread_pct"),
                "front_month": h100_reg.get("front_month"),
                "front_price": h100_reg.get("front_price"),
                "mid_far_avg": h100_reg.get("mid_far_avg"),
                "far_eq_avg": h100_reg.get("far_eq_avg"),
                "peak_oi_month": h100_reg.get("peak_oi_month"),
                "peak_oi_share_pct": h100_reg.get("peak_oi_share_pct"),
                "spot": h100_reg.get("spot"),
            },
            "list_multiple": {
                "aws_vs_ornn": h100_lad.get("aws_vs_ornn_mult"),
                "aws_list": h100_lad.get("aws_list"),
                "aws_sku": h100_lad.get("aws_sku"),
                "ornn_spot": h100_lad.get("ornn_spot"),
            },
        },
        "judgments": judgments,
        "forward": forward,
        "spot": spot,
        "ladder": ladder,
        "weekly": weekly,
    }


if __name__ == "__main__":
    import json

    print(json.dumps(generate_compute_overview(), ensure_ascii=False, indent=2))
