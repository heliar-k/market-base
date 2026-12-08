from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from src.compute_analysis import (
    _classify_generation_shift,
    _forward_regime_label,
    _median_from_survival,
    _pava_nonincreasing,
    _pick_list_sku,
    generate_compute_overview,
)


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)


def test_pava_smooths_local_inversion_weighted_by_oi() -> None:
    probs = [0.95, 0.80, 0.30, 0.60, 0.10]
    weights = [100.0, 100.0, 10.0, 90.0, 100.0]
    mono = _pava_nonincreasing(probs, weights)
    assert all(mono[i] >= mono[i + 1] for i in range(len(mono) - 1))
    assert mono[2] == pytest.approx(mono[3])
    assert mono[2] == pytest.approx(0.57)


def test_median_from_survival_handles_crossing_and_plateaus_consistently() -> None:
    # 常规插值
    assert _median_from_survival([2.0, 2.5, 3.0, 3.5], [0.9, 0.7, 0.3, 0.1]) == pytest.approx(2.75)
    # 平台位于起点与位于内部应同样返回平台中点
    assert _median_from_survival([2.0, 2.5, 3.0], [0.5, 0.5, 0.3]) == pytest.approx(2.25)
    assert _median_from_survival(
        [2.0, 2.25, 2.5, 2.75, 3.0], [0.74, 0.6, 0.5, 0.5, 0.39]
    ) == pytest.approx(2.625)
    # 单点精确落在 0.5
    assert _median_from_survival([2.0, 2.5, 3.0], [0.8, 0.5, 0.2]) == pytest.approx(2.5)
    # 全部高于或低于 0.5 时无法插值
    assert _median_from_survival([2.0, 2.5, 3.0], [0.9, 0.8, 0.6]) is None
    assert _median_from_survival([2.0, 2.5, 3.0], [0.4, 0.3, 0.1]) is None


def test_forward_regime_label_boundaries() -> None:
    assert _forward_regime_label(None) == "数据不足"
    assert _forward_regime_label(3.0) == "平坦"
    assert _forward_regime_label(3.1) == "Contango"
    assert _forward_regime_label(-3.0) == "平坦"
    assert _forward_regime_label(-3.1) == "Backwardation"


def test_generation_shift_classifier_covers_divergent_quadrants() -> None:
    # 反向分化不应误判为“变动幅度接近”
    rev = _classify_generation_shift(8.0, -6.0, -13.0)
    assert "收敛" in rev and "接近" not in rev
    # H100 跌 5%、B200 跌 2.5%：同向下行且旧卡跌幅更深或同步降温，不落“接近”
    both = _classify_generation_shift(-5.0, -2.5, 2.6)
    assert "接近" not in both
    # 旧卡走弱新卡持稳
    switch = _classify_generation_shift(-6.0, 0.5, 6.9)
    assert "切换" in switch
    # 变动接近
    even = _classify_generation_shift(1.0, -0.5, -1.5)
    assert "均衡" in even


def test_pick_list_sku_deterministic_on_tie() -> None:
    df = pd.DataFrame(
        [
            {"sku": "Standard_ND96is_noIB_H100_v5", "gpu_count": 8, "per_gpu_hour": 11.061},
            {"sku": "Standard_ND96is_H100_v5", "gpu_count": 8, "per_gpu_hour": 11.061},
        ]
    )
    px, sku = _pick_list_sku(df)
    assert px == pytest.approx(11.06)
    assert sku == "Standard_ND96is_H100_v5"


def test_empty_directory_degrades_cleanly(tmp_path: Path) -> None:
    result = generate_compute_overview(tmp_path)
    assert result["generator"] == "rules"
    assert result["as_of"] is None
    assert result["kpis"]["h100_spot"]["value"] is None
    assert result["kpis"]["forward_regime"]["label"] == "数据不足"
    assert result["forward"]["gpus"] == []
    assert result["forward"]["status"]["state"] == "unknown"
    assert result["weekly"]["gpus"] == []
    assert result["ladder"]["rows"] == []
    assert result["spot"]["ratio_latest"] == {}
    assert len(result["judgments"]) == 3


def test_kalshi_status_propagates_no_active(tmp_path: Path) -> None:
    """合约集体结算后 status 要下发到前端，页面才能说清曲线是旧快照。"""
    base = tmp_path / "data" / "compute"
    _write_csv(
        base / "forward_curve.csv",
        [
            {
                "date": "2026-12-06",
                "gpu": "H100",
                "contract_month": "2027-01-01",
                "expiry": "2027-01-31",
                "strike": 2.5,
                "yes_price": 0.6,
                "open_interest": 100.0,
            }
        ],
    )
    (base / "kalshi_status.json").write_text(
        '{"last_checked": "2026-12-08", "active_strikes": 0, "state": "no_active"}\n',
        encoding="utf-8",
    )
    out = generate_compute_overview(tmp_path)
    assert out["forward"]["status"] == {
        "state": "no_active",
        "last_checked": "2026-12-08",
        "active_strikes": 0,
    }
    # 停更也要继续用旧快照出曲线，不能清空
    assert out["forward"]["as_of"] == "2026-12-06"


def test_zero_h100_does_not_emit_infinity_in_json(tmp_path: Path) -> None:
    base = tmp_path / "data" / "compute"
    _write_csv(
        base / "ornn_index.csv",
        [
            {"date": "2026-12-01", "H100": 0.0, "B200": 8.5},
            {"date": "2026-12-02", "H100": 2.8, "B200": 8.4},
        ],
    )
    out = generate_compute_overview(tmp_path)
    # 必须能严格序列化为标准 JSON（禁止 NaN / Infinity）
    encoded = json.dumps(out, allow_nan=False)
    assert "Infinity" not in encoded
    assert out["spot"]["ratios"]["B200/H100"] == [["2026-12-02", 3.0]]


def test_compute_overview_filters_zero_oi_catches_single_spike_and_weights_far_oi(
    tmp_path: Path,
) -> None:
    base = tmp_path / "data" / "compute"

    dates = pd.date_range("2026-10-01", periods=35, freq="D")
    ornn_rows = [
        {
            "date": dt.strftime("%Y-%m-%d"),
            "H100": round(3.40 - i * 0.015, 2),
            "H200": 6.00,
            "A100": 1.00,
            "B200": 9.00,
            "B300": 11.00,
        }
        for i, dt in enumerate(dates)
    ]
    _write_csv(base / "ornn_index.csv", ornn_rows)

    fc_rows = []
    # H100：前 4 月小 OI 略贴水，第 7 个月超大 OI 升水 → OI 加权应为 Contango
    months = [
        ("2026-12-01", "2026-12-31", 0.65, 200.0),
        ("2027-01-01", "2027-01-31", 0.55, 200.0),
        ("2027-02-01", "2027-02-28", 0.40, 100.0),
        ("2027-03-01", "2027-03-31", 0.35, 100.0),
        ("2027-07-01", "2027-07-31", 0.90, 20000.0),
    ]
    for month, exp, p_mid, oi in months:
        for strike, prob, row_oi in [
            (2.0, 0.95, oi),
            (2.5, p_mid, oi),
            (3.5, 0.40 if month == "2027-07-01" else 0.10, oi),
            # 零 OI 占位行不应污染计算
            (4.5, 0.50, 0.0),
        ]:
            fc_rows.append(
                {
                    "date": "2026-11-05",
                    "gpu": "H100",
                    "contract_month": month,
                    "expiry": exp,
                    "strike": strike,
                    "yes_price": prob,
                    "open_interest": row_oi,
                }
            )

    # B200 10 档中 1 档坏报价（6.0→0.01 / 6.5→0.95）：MAE < 0.15 但单档超 0.35 应拦住
    b200_strikes = [
        (3.0, 0.94, 500),
        (3.5, 0.92, 500),
        (4.0, 0.88, 500),
        (4.5, 0.80, 500),
        (5.0, 0.67, 500),
        (5.5, 0.75, 500),
        (6.0, 0.01, 281),
        (6.5, 0.95, 695),
        (7.0, 0.38, 500),
        (7.5, 0.20, 500),
    ]
    for strike, prob, oi in b200_strikes:
        fc_rows.append(
            {
                "date": "2026-11-05",
                "gpu": "B200",
                "contract_month": "2027-03-01",
                "expiry": "2027-03-31",
                "strike": strike,
                "yes_price": prob,
                "open_interest": float(oi),
            }
        )
    _write_csv(base / "forward_curve.csv", fc_rows)

    _write_csv(
        base / "quotes.csv",
        [
            {
                "date": "2026-11-05",
                "source": "vast",
                "gpu": "H100",
                "billing_type": "SPOT",
                "reservation_months": None,
                "min": 2.0,
                "p50": 4.2,
                "p90": 5.04,
                "max": 5.5,
                "offerings": 12,
                "providers": 6,
            }
        ],
    )
    _write_csv(
        base / "market_weekly.csv",
        [
            {
                "date": "2026-11-02",
                "source": "getdeploying",
                "gpu": "H100",
                "billing_type": "ON_DEMAND",
                "reservation_months": None,
                "min": 2.5,
                "p50": 4.0,
                "p90": None,
                "max": 6.0,
                "offerings": 20,
                "providers": 10,
            },
            {
                "date": "2026-11-02",
                "source": "getdeploying",
                "gpu": "H100",
                "billing_type": "RESERVATION",
                "reservation_months": 12.0,
                "min": 2.0,
                "p50": 3.2,
                "p90": None,
                "max": 5.0,
                "offerings": 15,
                "providers": 8,
            },
            # H200 负折价样本（长约高于按需）
            {
                "date": "2026-11-02",
                "source": "getdeploying",
                "gpu": "H200",
                "billing_type": "ON_DEMAND",
                "reservation_months": None,
                "min": 3.5,
                "p50": 4.5,
                "p90": None,
                "max": 6.0,
                "offerings": 20,
                "providers": 10,
            },
            {
                "date": "2026-11-02",
                "source": "getdeploying",
                "gpu": "H200",
                "billing_type": "RESERVATION",
                "reservation_months": 12.0,
                "min": 4.0,
                "p50": 4.95,
                "p90": None,
                "max": 6.0,
                "offerings": 5,
                "providers": 3,
            },
        ],
    )
    _write_csv(
        base / "list_prices.csv",
        [
            {
                "date": "2026-11-05",
                "provider": "aws",
                "sku": "p5 4xlarge",
                "gpu": "H100",
                "gpu_count": 1,
                "price_hour": 6.50,
                "per_gpu_hour": 6.50,
            },
            {
                "date": "2026-11-05",
                "provider": "aws",
                "sku": "p5 48xlarge",
                "gpu": "H100",
                "gpu_count": 8,
                "price_hour": 55.04,
                "per_gpu_hour": 6.88,
            },
        ],
    )

    out = generate_compute_overview(tmp_path)
    # 高 OI 远月主导，H100 远期应判定 Contango
    assert out["kpis"]["forward_regime"]["label"] == "Contango"
    assert out["forward"]["term_structure"]["H100"][0]["placeholder_strikes"] == 1
    assert out["forward"]["term_structure"]["H100"][0]["strikes_count"] == 3

    # B200 10 档中单档矛盾报价应触发 max_abs_err 闸门标 thin=True
    b200_month = out["forward"]["term_structure"]["B200"][0]
    assert b200_month["thin"] is True
    assert b200_month["implied_median"] is None
    assert b200_month["max_abs_err"] > 0.35

    # 8 卡旗舰优先选中 p5 48xlarge
    h100_lad = next(r for r in out["ladder"]["rows"] if r["gpu"] == "H100")
    assert h100_lad["aws_sku"] == "p5 48xlarge"
    assert h100_lad["aws_list"] == pytest.approx(6.88)
    assert h100_lad["vast_dispersion"] == pytest.approx(1.2)
    assert h100_lad["divergence_alert"] is True

    # 折价率：H100 正折价 20%，H200 负折价 -10%
    assert out["weekly"]["latest"]["H100"]["discount_12m_pct"] == pytest.approx(20.0)
    assert out["weekly"]["latest"]["H200"]["discount_12m_pct"] == pytest.approx(-10.0)


def test_real_repo_compute_overview_smoke() -> None:
    out = generate_compute_overview()
    json.dumps(out, allow_nan=False)
    assert out["as_of"] is not None
    assert out["kpis"]["h100_spot"]["value"] is not None
    assert len(out["forward"]["gpus"]) >= 3
    assert len(out["ladder"]["rows"]) == 5
    assert len(out["judgments"]) == 3
    # 确认真实数据中的 H100 2027-05 平台中点精确为 2.62（round(2.625, 2)）
    may = next(
        m for m in out["forward"]["term_structure"]["H100"] if m["contract_month"] == "2027-05-01"
    )
    assert may["implied_median"] == pytest.approx(2.62)
    # 确认真实数据中的 B200 2027-03 单档异常被双闸门拦下
    b200_mar = next(
        m for m in out["forward"]["term_structure"]["B200"] if m["contract_month"] == "2027-03-01"
    )
    assert b200_mar["thin"] is True
    assert b200_mar["implied_median"] is None
