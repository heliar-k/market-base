"""compute_fetcher 纯函数测试：Azure 计量、Kalshi 阶梯、Vast 供给方、Ornn 缺列、GetDeploying 键。"""

import json

import pandas as pd
import pytest

from src.fetchers import compute_fetcher
from src.fetchers.compute_fetcher import (
    QUOTE_COLUMNS,
    _azure_hourly,
    _getdeploying_frame,
    _kalshi_close_date,
    _kalshi_month,
    _kalshi_rows,
    _ornn_frame,
    _payload,
    _vast_row,
    _vast_stats,
    _write_snapshot,
)

BASE_LINUX = {
    "type": "Consumption",
    "unitOfMeasure": "1 Hour",
    "meterName": "ND96isrH100v5",
    "skuName": "ND96isrH100v5",
    "productName": "Virtual Machines NDsr H100 v5 Series",
    "retailPrice": 98.32,
    "effectiveStartDate": "2023-12-01T00:00:00Z",
}


def _variant(**overrides) -> dict:
    return {**BASE_LINUX, **overrides}


def test_azure_picks_linux_on_demand_over_spot_and_windows():
    items = [
        _variant(retailPrice=16.35, skuName="ND96isrH100v5 Spot", meterName="ND96isrH100v5 Spot"),
        _variant(
            retailPrice=37.16,
            skuName="ND96isrH100v5 Low Priority",
            meterName="ND96isrH100v5 Low Priority",
        ),
        _variant(
            retailPrice=102.7,
            productName="Virtual Machines NDsr H100 v5 Series Windows",
        ),
        _variant(retailPrice=98.32),
    ]
    assert _azure_hourly(items) == 98.32


def test_azure_returns_none_without_base_meter():
    items = [
        _variant(retailPrice=16.35, skuName="ND96isrH100v5 Spot", meterName="ND96isrH100v5 Spot")
    ]
    assert _azure_hourly(items) is None


@pytest.mark.parametrize(
    ("ticker", "expected"),
    [
        ("KXH100MS-26DEC", "2026-12-01"),
        ("KXB200MS-27AUG", "2027-08-01"),
        ("KXH100MS-27JAN", "2027-01-01"),
    ],
)
def test_kalshi_month_parses_monthly_tickers(ticker, expected):
    assert _kalshi_month(ticker) == expected


def test_kalshi_month_rejects_weekly_and_unknown_codes():
    assert _kalshi_month("KXH100W-26DEC12") is None
    assert _kalshi_month("KXH100MS-26XXX") is None


def test_kalshi_close_date_uses_new_york_month_end():
    # 12 月合约的 close_time 是次年 1 月 1 日 04:59Z，美东仍是 12 月 31 日
    assert _kalshi_close_date("2027-01-01T04:59:59Z") == "2026-12-31"
    assert _kalshi_close_date("2027-09-01T03:59:59Z") == "2027-08-31"


def _kalshi_event(ticker: str, markets: list[dict]) -> dict:
    return {"event_ticker": ticker, "markets": markets}


def _market(strike: float, status: str = "active", **overrides) -> dict:
    return {
        "status": status,
        "close_time": "2027-01-01T04:59:59Z",
        "floor_strike": strike,
        "yes_bid_dollars": "0.30",
        "yes_ask_dollars": "0.40",
        "last_price_dollars": "0.35",
        "open_interest_fp": "12.5",
        **overrides,
    }


def test_kalshi_rows_drop_settled_month_and_price_at_mid():
    events = [
        _kalshi_event("KXH100MS-26NOV", [_market(3.0, status="finalized")]),
        _kalshi_event("KXH100MS-26DEC", [_market(3.0)]),
    ]
    rows = _kalshi_rows(events, pd.Timestamp("2026-12-06").date(), "H100")
    assert len(rows) == 1
    assert rows[0]["contract_month"] == "2026-12-01"
    assert rows[0]["expiry"] == "2026-12-31"
    assert rows[0]["yes_price"] == pytest.approx(0.35)


def test_kalshi_rows_fall_back_to_last_price_without_quotes():
    # 单边盘（YES 买价 0、卖价 1.0）用最后一笔成交价
    market = _market(3.0, yes_bid_dollars="0.0000", yes_ask_dollars="1.0000")
    rows = _kalshi_rows(
        [_kalshi_event("KXH100MS-26DEC", [market])], pd.Timestamp("2026-12-06").date(), "H100"
    )
    assert rows[0]["yes_price"] == pytest.approx(0.35)


def test_fetch_kalshi_keeps_snapshot_when_all_contracts_settled(tmp_path, monkeypatch):
    """全部合约已 settled（events 仍在、档位全 finalized）时不能当抓取失败报错。"""
    settled = {
        "status": "finalized",
        "close_time": "2026-12-07T22:14:29Z",
        "floor_strike": 2.5,
        "yes_bid_dollars": "0.0000",
        "yes_ask_dollars": "1.0000",
        "last_price_dollars": "0.0",
        "open_interest_fp": "0.0",
    }
    monkeypatch.setattr(
        compute_fetcher,
        "_request",
        lambda *a, **k: _StubResponse({"events": [_kalshi_event("KXH100MS-26DEC", [settled])]}),
    )
    monkeypatch.setattr(compute_fetcher, "FORWARD_PATH", tmp_path / "forward.csv")
    monkeypatch.setattr(compute_fetcher, "KALSHI_STATUS_PATH", tmp_path / "kalshi_status.json")

    assert compute_fetcher.fetch_kalshi(pd.Timestamp("2026-12-08").date()) == 0
    assert not (tmp_path / "forward.csv").exists()
    status = json.loads((tmp_path / "kalshi_status.json").read_text(encoding="utf-8"))
    assert status == {"last_checked": "2026-12-08", "active_strikes": 0, "state": "no_active"}


def test_kalshi_rows_skip_strike_without_any_quote():
    # 盘口空且从未成交：写 0 会让阶梯出现假的最低概率，直接丢该档
    market = _market(
        3.0, yes_bid_dollars="0.0000", yes_ask_dollars="1.0000", last_price_dollars="0.0"
    )
    rows = _kalshi_rows(
        [_kalshi_event("KXH100MS-26DEC", [market])], pd.Timestamp("2026-12-06").date(), "H100"
    )
    assert rows == []


def test_kalshi_rows_use_yes_book_when_no_side_is_empty():
    # YES 边有真实报价时用买价中值，不退回 last
    market = _market(2.5, yes_bid_dollars="0.0100", yes_ask_dollars="0.0500")
    rows = _kalshi_rows(
        [_kalshi_event("KXH100MS-26DEC", [market])], pd.Timestamp("2026-12-06").date(), "H100"
    )
    assert rows[0]["yes_price"] == pytest.approx(0.03)


def test_vast_stats_quantiles():
    stats = _vast_stats([1.0, 2.0, 3.0, 4.0, 10.0])
    assert list(stats) == ["min", "p50", "p90", "max"]
    assert stats["min"] == 1.0
    assert stats["p50"] == 3.0
    assert stats["max"] == 10.0
    assert stats["p90"] == pytest.approx(7.6)


def test_vast_row_counts_distinct_hosts_not_offers():
    offers = [
        {"dph_total": 4.0, "num_gpus": 2, "host_id": 1},
        {"dph_total": 4.4, "num_gpus": 2, "host_id": 1},
        {"dph_total": 6.0, "num_gpus": 2, "host_id": 2},
        {"dph_total": None, "num_gpus": 2, "host_id": 3},
        {"dph_total": 0.5, "num_gpus": 1, "host_id": 4, "rentable": False},
    ]
    row = _vast_row(pd.Timestamp("2026-12-06").date(), "H100", offers)
    assert row is not None
    assert row["offerings"] == 3
    assert row["providers"] == 2
    assert row["min"] == pytest.approx(2.0)
    assert set(row) == set(QUOTE_COLUMNS)


def test_vast_row_prefers_compute_only_price():
    offers = [{"dph_base": 8.0, "dph_total": 8.4, "num_gpus": 2, "host_id": 1}]
    row = _vast_row(pd.Timestamp("2026-12-06").date(), "H100", offers)
    assert row is not None
    assert row["min"] == pytest.approx(4.0)


def test_vast_row_returns_none_without_prices():
    assert _vast_row(pd.Timestamp("2026-12-06").date(), "H100", [{"dph_total": 0}]) is None


def test_ornn_frame_keeps_missing_gpu_as_empty_column():
    history = {
        "H100 SXM": [
            {"timestamp": "2026-12-04T04:00:00.000Z", "index_value": 3.0},
            {"timestamp": "2026-12-05T04:00:00.000Z", "index_value": 2.9},
        ]
    }
    latest = [{"gpu_type": "H100 SXM", "date": "2026-12-05T05:00:00.000Z", "index_value": 2.84}]
    frame = _ornn_frame(history, latest)
    assert list(frame.columns) == ["H100", "H200", "A100", "B200", "B300", "RTX5090", "RTXPRO6000"]
    assert frame["H100"].notna().all()
    assert frame["H200"].isna().all()
    assert frame.loc["2026-12-05", "H100"] == pytest.approx(2.84)


def test_ornn_frame_rejects_non_positive_values():
    history = {"H100 SXM": [{"timestamp": "2026-12-05T04:00:00.000Z", "index_value": 0}]}
    with pytest.raises(ValueError):
        _ornn_frame(history, [])


def _gd_row(**overrides) -> dict:
    base = {
        "gpu_slug": "amd-mi300x",
        "date": "2025-12-01",
        "billing_type": "ON_DEMAND",
        "reservation_months": None,
        "min_price": 1.5,
        "max_price": 5.0,
        "median_price": 2.0,
        "provider_median_price": 2.1,
        "provider_count": 2,
        "offering_count": 10,
    }
    return {**base, **overrides}


def test_getdeploying_keeps_minute_and_annual_series_apart():
    raw = pd.DataFrame(
        [
            _gd_row(billing_type="ON_DEMAND", min_price=1.5, offering_count=22),
            _gd_row(billing_type="ON_DEMAND_MINUTE", min_price=1.99, offering_count=4),
            _gd_row(billing_type="RESERVATION", min_price=1.5, offering_count=2),
            _gd_row(billing_type="RESERVATION_12_MONTH", min_price=1.49, offering_count=1),
        ]
    )
    frame = _getdeploying_frame(raw)
    assert len(frame) == 4
    assert frame.duplicated(subset=["date", "gpu", "billing_type", "reservation_months"]).sum() == 0
    assert set(frame["billing_type"]) == {
        "ON_DEMAND",
        "ON_DEMAND_MINUTE",
        "RESERVATION",
        "RESERVATION_12_MONTH",
    }
    assert frame.set_index("billing_type").loc["ON_DEMAND_MINUTE", "min"] == pytest.approx(1.99)


class _StubResponse:
    def __init__(self, payload, text: str = ""):
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


class _HtmlResponse:
    text = "<html>blocked</html>"

    def json(self):
        raise ValueError("Expecting value")


def test_payload_rejects_error_body_with_http_200():
    with pytest.raises(RuntimeError, match="异常体"):
        _payload(_StubResponse({"error": "ip_blocked"}), "events", "Kalshi")
    with pytest.raises(RuntimeError, match="非 JSON"):
        _payload(_HtmlResponse(), "events", "Kalshi")


def test_payload_returns_body_when_key_present():
    assert _payload(_StubResponse({"events": []}), "events", "Kalshi") == {"events": []}


def test_write_snapshot_drops_keys_that_vanished_same_day(tmp_path):
    path = tmp_path / "forward.csv"
    first = pd.DataFrame(
        [
            {"date": "2026-12-06", "gpu": "H100", "expiry": "2026-12-31", "strike": 2.0},
            {"date": "2026-12-06", "gpu": "H100", "expiry": "2026-12-31", "strike": 2.5},
            {"date": "2026-12-05", "gpu": "H100", "expiry": "2026-12-31", "strike": 2.0},
        ]
    )
    _write_snapshot(path, first, ["date", "gpu", "expiry", "strike"])
    second = first.iloc[[0]].copy()
    _write_snapshot(path, second, ["date", "gpu", "expiry", "strike"])

    out = pd.read_csv(path)
    today = out[out.date == "2026-12-06"]
    assert list(today.strike) == [2.0]
    assert (out.date == "2026-12-05").sum() == 1


def test_fetch_ornn_writes_partial_columns_then_raises(tmp_path, monkeypatch):
    def fake_request(url, **_kwargs):
        if "RTX%205090" in url:
            raise RuntimeError("boom")
        if "daily-index" in url:
            return _StubResponse({"data": []})
        return _StubResponse(
            {"data": [{"timestamp": "2026-12-05T04:00:00.000Z", "index_value": 2.0}]}
        )

    monkeypatch.setattr(compute_fetcher, "_request", fake_request)
    monkeypatch.setattr(compute_fetcher, "ORNN_PATH", tmp_path / "ornn_index.csv")

    with pytest.raises(RuntimeError, match="RTX 5090"):
        compute_fetcher.fetch_ornn(pd.Timestamp("2026-12-06").date())

    written = pd.read_csv(tmp_path / "ornn_index.csv", index_col=0)
    assert list(written.columns) == list(compute_fetcher.ORNN_GPUS.values())
    assert written.loc["2026-12-05", "H100"] == pytest.approx(2.0)
    assert written["RTX5090"].isna().all()
