# A 股指数与 AI 光模块供应链公开数据：国证指数官网 + Yahoo Finance。

from __future__ import annotations

import argparse
import logging
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from ..config import CHINEXT_CODE as CONFIG_CHINEXT_CODE
from ..config import (
    CN_A_LEADERS,
    CN_AI_SUPPLY_CHAIN,
    CN_BROAD_INDICES,
    HK_ADR_PAIRS,
    HK_INDICES,
    HK_LEADERS,
    ROOT,
    US_CN_ADRS,
)
from ._io import upsert_timeseries
from .yfinance_fetcher import ensure_yf_proxy

logger = logging.getLogger(__name__)

CHINEXT_TICKER = f"{CONFIG_CHINEXT_CODE}.SZ"
CHINEXT_CODE = CONFIG_CHINEXT_CODE
CHINEXT_START_DATE = "2010-06-01"
AI_SUPPLY_CHAIN = CN_AI_SUPPLY_CHAIN

CNI_DAILY_URL = "https://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"
CNI_DETAIL_URL = "https://www.cnindex.com.cn/module/index-detail.html?act_menu=1&indexCode=399006"
CSINDEX_PERF_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
GTIMG_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
YAHOO_QUOTE_URL = "https://finance.yahoo.com/quote/{ticker}"

CNI_FIELDS = [
    "timestamp",
    "current",
    "high",
    "open",
    "low",
    "close",
    "chg",
    "percent",
    "amount",
    "volume",
    "avg",
]
DAILY_COLUMNS = [
    "open",
    "high",
    "low",
    "close",
    "adj_close",
    "volume",
    "dividends",
    "stock_splits",
]
QUARTERLY_COLUMNS = [
    "revenue_cny",
    "net_income_cny",
    "inventory_cny",
    "diluted_eps_cny",
    "diluted_average_shares",
    "ordinary_shares_number",
]


def _check_unique_dates(df: pd.DataFrame, source: str) -> None:
    if df.index.has_duplicates:
        raise ValueError(f"{source} 返回重复日期")
    if df.index.hasnans:
        raise ValueError(f"{source} 返回无效日期")


def parse_cni_daily(payload: dict) -> pd.DataFrame:
    """解析国证指数日线；成交量转为股，成交额转为元。"""
    if payload.get("code") != 200:
        raise ValueError(f"国证指数接口错误: {payload.get('code')} {payload.get('message')}")
    data = payload.get("data") or {}
    fields = data.get("item")
    rows = data.get("data")
    if fields != CNI_FIELDS:
        raise ValueError(f"国证指数字段变化: {fields}")
    if not rows:
        raise ValueError("国证指数未返回日线")
    if len(rows) != payload.get("total"):
        raise ValueError(f"国证指数历史不完整: {len(rows)} / {payload.get('total')}")

    raw = pd.DataFrame(rows, columns=fields)
    dates = pd.to_datetime(raw["timestamp"], format="%Y-%m-%d", errors="raise")
    result = pd.DataFrame(index=pd.DatetimeIndex(dates, name="date"))
    for source, target in (("open", "open"), ("high", "high"), ("low", "low"), ("close", "close")):
        result[target] = pd.to_numeric(raw[source], errors="raise").to_numpy()
    # 官网口径：成交量万手、成交额亿元；1 万手 = 1,000,000 股。
    volume = pd.to_numeric(raw["volume"], errors="raise") * 1_000_000
    amount = pd.to_numeric(raw["amount"], errors="raise") * 100_000_000
    result["volume"] = volume.round().astype("int64").to_numpy()
    result["amount"] = amount.round().astype("int64").to_numpy()
    result = result.sort_index()
    _check_unique_dates(result, "国证指数")
    return result


def fetch_chinext_daily(end_date: str | None = None) -> pd.DataFrame:
    """抓取创业板指自 2010-06-01 发布以来的全部日线。"""
    if end_date is None:
        end_date = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    response = requests.get(
        CNI_DAILY_URL,
        params={
            "indexCode": CHINEXT_CODE,
            "startDate": CHINEXT_START_DATE,
            "endDate": end_date,
            "frequency": "day",
        },
        headers={"Referer": CNI_DETAIL_URL},
        timeout=60,
    )
    response.raise_for_status()
    result = parse_cni_daily(response.json())
    if result.index[0].date().isoformat() != CHINEXT_START_DATE:
        raise ValueError(f"创业板指首日异常: {result.index[0].date()}")
    logger.info(
        "创业板指: %d 行, %s → %s",
        len(result),
        result.index[0].date(),
        result.index[-1].date(),
    )
    return result


def _yahoo_ticker(ticker: str) -> object:
    if ticker not in AI_SUPPLY_CHAIN:
        raise ValueError(f"未登记的 A 股 ticker: {ticker}")
    ensure_yf_proxy()
    import yfinance as yf

    return yf.Ticker(ticker)


def _normalise_yahoo_daily(history: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if history.empty:
        raise ValueError(f"Yahoo Finance 未返回 {ticker} 日线")
    result = history.rename(
        columns={
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Adj Close": "adj_close",
            "Volume": "volume",
            "Dividends": "dividends",
            "Stock Splits": "stock_splits",
        }
    ).copy()
    result.index = pd.to_datetime(result.index).tz_localize(None).normalize()
    result.index.name = "date"
    missing = [column for column in DAILY_COLUMNS if column not in result.columns]
    if missing:
        raise ValueError(f"{ticker} 日线缺少字段: {missing}")
    result = result[DAILY_COLUMNS].sort_index()
    _check_unique_dates(result, ticker)
    return result


def fetch_yahoo_daily(ticker: str) -> pd.DataFrame:
    """抓取固定公司自上市以来的未复权 OHLCV，并保留复权收盘价与公司行动。"""
    history = _yahoo_ticker(ticker).history(
        start="1990-01-01",
        interval="1d",
        auto_adjust=False,
        timeout=30,
    )
    result = _normalise_yahoo_daily(history, ticker)
    logger.info(
        "%s 日线: %d 行, %s → %s",
        ticker,
        len(result),
        result.index[0].date(),
        result.index[-1].date(),
    )
    return result


def _normalise_periods(*statements: pd.DataFrame) -> pd.DatetimeIndex:
    periods = pd.DatetimeIndex([])
    for statement in statements:
        if statement.empty:
            continue
        current = pd.to_datetime(statement.columns).tz_localize(None).normalize()
        periods = periods.union(current)
    return periods.sort_values()


def _statement_row(
    statement: pd.DataFrame,
    row_name: str,
    periods: pd.DatetimeIndex,
) -> pd.Series:
    if statement.empty or row_name not in statement.index:
        return pd.Series(float("nan"), index=periods, dtype="float64")
    values = statement.loc[row_name]
    if isinstance(values, pd.DataFrame):
        raise ValueError(f"财报科目重复: {row_name}")
    values.index = pd.to_datetime(values.index).tz_localize(None).normalize()
    values = pd.to_numeric(values, errors="coerce")
    return values.reindex(periods)


def _normalise_quarterly(
    income: pd.DataFrame,
    balance: pd.DataFrame,
    ticker: str,
) -> pd.DataFrame:
    if income.empty and balance.empty:
        raise ValueError(f"Yahoo Finance 未返回 {ticker} 季度财报")
    periods = _normalise_periods(income, balance)
    if periods.empty:
        raise ValueError(f"{ticker} 季度财报没有报告期")
    result = pd.DataFrame(index=periods.rename("date"))
    # Yahoo quarterly_income_stmt 是单季度值；存货是报告期末时点值。
    result["revenue_cny"] = _statement_row(income, "Total Revenue", periods)
    result["net_income_cny"] = _statement_row(income, "Net Income Common Stockholders", periods)
    result["inventory_cny"] = _statement_row(balance, "Inventory", periods)
    result["diluted_eps_cny"] = _statement_row(income, "Diluted EPS", periods)
    result["diluted_average_shares"] = _statement_row(income, "Diluted Average Shares", periods)
    result["ordinary_shares_number"] = _statement_row(balance, "Ordinary Shares Number", periods)
    return result[QUARTERLY_COLUMNS]


def fetch_quarterly_fundamentals(ticker: str) -> pd.DataFrame:
    """抓取季度营收、归母净利润、存货及 EPS/股本相关字段。"""
    yf_ticker = _yahoo_ticker(ticker)
    result = _normalise_quarterly(
        yf_ticker.quarterly_income_stmt,
        yf_ticker.quarterly_balance_sheet,
        ticker,
    )
    logger.info("%s 季度财报: %d 个报告期", ticker, len(result))
    return result


def _finite_positive(value: object) -> bool:
    if value is None or pd.isna(value):
        return False
    return math.isfinite(float(value)) and float(value) > 0


def build_valuation_row(
    ticker: str,
    daily: pd.DataFrame,
    ttm_income: pd.DataFrame,
) -> pd.Series:
    """用最新未复权收盘价 / TTM diluted EPS；EPS 缺失或非正数时 PE 留空。"""
    price = daily["close"].dropna().iloc[-1]
    price_date = daily["close"].dropna().index[-1].date().isoformat()
    eps = float("nan")
    eps_period_end = ""
    if not ttm_income.empty:
        eps_period_end = pd.Timestamp(ttm_income.columns[0]).date().isoformat()
        eps_values = _statement_row(
            ttm_income,
            "Diluted EPS",
            pd.DatetimeIndex([pd.Timestamp(ttm_income.columns[0])]),
        )
        eps = float(eps_values.iloc[0])
    pe_ttm = price / eps if _finite_positive(price) and _finite_positive(eps) else float("nan")
    quote_url = YAHOO_QUOTE_URL.format(ticker=ticker)
    return pd.Series(
        {
            "company": AI_SUPPLY_CHAIN[ticker],
            "currency": "CNY",
            "price_cny": price,
            "price_date": price_date,
            "price_source": f"Yahoo Finance Ticker.history Close (auto_adjust=False), {quote_url}",
            "diluted_eps_ttm_cny": eps,
            "eps_period_end": eps_period_end,
            "eps_source": (
                f"Yahoo Finance Ticker.ttm_income_stmt Diluted EPS, {quote_url}/financials"
            ),
            "pe_ttm": pe_ttm,
            "pe_ttm_method": "price_cny / diluted_eps_ttm_cny",
        },
        name=ticker,
    )


def fetch_valuation(ticker: str, daily: pd.DataFrame | None = None) -> pd.Series:
    """抓取带价格日期和 EPS 报告期末日期的 PE-TTM 快照。"""
    if daily is None:
        daily = fetch_yahoo_daily(ticker)
    ttm_income = _yahoo_ticker(ticker).ttm_income_stmt
    return build_valuation_row(ticker, daily, ttm_income)


def fetch_all() -> dict[str, pd.DataFrame]:
    """抓取固定指数与两家公司，返回可直接写 CSV 的 DataFrame 集合。"""
    frames = {f"{CHINEXT_TICKER}_daily": fetch_chinext_daily()}
    valuations = []
    for ticker in AI_SUPPLY_CHAIN:
        daily = fetch_yahoo_daily(ticker)
        frames[f"{ticker}_daily"] = daily
        frames[f"{ticker}_quarterly"] = fetch_quarterly_fundamentals(ticker)
        valuations.append(fetch_valuation(ticker, daily))
    frames["ai_supply_chain_valuation"] = pd.DataFrame(
        [row.to_dict() for row in valuations],
        index=pd.Index([row.name for row in valuations], name="ticker"),
    )
    return frames


def write_outputs(frames: dict[str, pd.DataFrame], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, frame in frames.items():
        if frame.empty:
            raise ValueError(f"{name} 为空，拒绝覆盖已有数据")
        path = output_dir / f"{name}.csv"
        if name.endswith(("_daily", "_quarterly")):
            upsert_timeseries(path, frame, column_order=list(frame.columns))
        else:
            frame.to_csv(path)
        logger.info("写入 %s", path)


def parse_csindex_daily(payload: dict) -> pd.DataFrame:
    """解析中证指数官网日线与官方估值（tradingValue 亿元→元，peg 为官方市盈率）。"""
    if str(payload.get("code")) != "200":
        raise ValueError(f"中证指数接口错误: {payload.get('code')} {payload.get('msg')}")
    rows = payload.get("data") or []
    if not rows:
        return pd.DataFrame()
    records: list[dict[str, object]] = []
    for r in rows:
        dt = str(r.get("tradeDate") or "").strip()
        if len(dt) == 8 and dt.isdigit():
            dt = f"{dt[:4]}-{dt[4:6]}-{dt[6:]}"
        if not dt:
            continue
        if r.get("close") in (None, ""):
            continue
        close_val = float(r["close"])
        records.append(
            {
                "date": dt,
                "open": float(r["open"]) if r.get("open") not in (None, "") else close_val,
                "high": float(r["high"]) if r.get("high") not in (None, "") else close_val,
                "low": float(r["low"]) if r.get("low") not in (None, "") else close_val,
                "close": close_val,
                "volume": int(round(float(r.get("tradingVol") or 0.0))),
                "amount": int(round(float(r.get("tradingValue") or 0.0) * 100_000_000)),
                "pe": float(r["peg"]) if r.get("peg") not in (None, "") else float("nan"),
            }
        )
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df["date"] = pd.to_datetime(df["date"])
    df = df.drop_duplicates(subset=["date"], keep="last").set_index("date").sort_index()
    return df[["open", "high", "low", "close", "volume", "amount", "pe"]]


def fetch_csindex_daily(
    code: str, start_date: str = "2020-01-01", existing: pd.DataFrame | None = None
) -> pd.DataFrame:
    """拉取中证指数官网日线（支持增量，避免按年频繁请求触发限流）。"""
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if existing is not None and not existing.empty:
        q_start = (existing.index.max().date() - pd.Timedelta(days=14)).strftime("%Y%m%d")
    else:
        q_start = start_date.replace("-", "")
    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://www.csindex.com.cn/"})
    resp = session.get(
        CSINDEX_PERF_URL,
        params={"indexCode": code, "startDate": q_start, "endDate": today.strftime("%Y%m%d")},
        timeout=30,
    )
    resp.raise_for_status()
    part = parse_csindex_daily(resp.json())
    if part.empty:
        raise ValueError(f"中证指数 {code} 未返回日线")
    return part


def fetch_cnindex_daily(code: str, start_date: str = "2020-01-01") -> pd.DataFrame:
    """抓取国证指数日线（399001 深证成指 / 399006 创业板指）。"""
    end_date = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    session = requests.Session()
    session.trust_env = False
    resp = session.get(
        CNI_DAILY_URL,
        params={
            "indexCode": code,
            "startDate": start_date,
            "endDate": end_date,
            "frequency": "day",
        },
        headers={
            "Referer": f"https://www.cnindex.com.cn/module/index-detail.html?act_menu=1&indexCode={code}"
        },
        timeout=60,
    )
    resp.raise_for_status()
    return parse_cni_daily(resp.json())


def parse_gtimg_kline(payload: dict, gtimg_code: str) -> pd.DataFrame:
    """解析腾讯公开日线接口（用于恒生指数 / 恒生科技完整历史）。"""
    node = (payload.get("data") or {}).get(gtimg_code) or {}
    rows = node.get("day") or node.get("qfqday") or []
    if not rows:
        raise ValueError(f"腾讯日线接口未返回 {gtimg_code} 数据")
    records: list[dict[str, object]] = []
    for r in rows:
        if len(r) < 6:
            continue
        records.append(
            {
                "date": str(r[0])[:10],
                "open": float(r[1]),
                "close": float(r[2]),
                "high": float(r[3]),
                "low": float(r[4]),
                "volume": int(round(float(r[5]))),
            }
        )
    df = pd.DataFrame(records)
    df["date"] = pd.to_datetime(df["date"])
    df = df.drop_duplicates(subset=["date"], keep="last").set_index("date").sort_index()
    return df[["open", "high", "low", "close", "volume"]]


def fetch_gtimg_hk_index(gtimg_code: str, count: int = 1200) -> pd.DataFrame:
    """拉取港股指数历史日线（hkHSI / hkHSTECH）。"""
    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": "Mozilla/5.0"})
    resp = session.get(
        GTIMG_KLINE_URL,
        params={"param": f"{gtimg_code},day,,,{count},"},
        timeout=30,
    )
    resp.raise_for_status()
    return parse_gtimg_kline(resp.json(), gtimg_code)


def fetch_yahoo_equity_daily(ticker: str, start: str = "2020-01-01") -> pd.DataFrame:
    """拉取任意 A股/港股/中概个股日线 OHLCV（未复权 + 复权收盘价）。"""
    ensure_yf_proxy()
    import yfinance as yf

    history = yf.Ticker(ticker).history(
        start=start,
        interval="1d",
        auto_adjust=False,
        timeout=30,
    )
    return _normalise_yahoo_daily(history, ticker)


def fetch_equity_fundamentals(tickers: list[str]) -> pd.DataFrame:
    """抓取 A 股 / 港股 / 中概龙头基础估值字段（PE-TTM / 市值 / 币种），纯数据采集。"""
    ensure_yf_proxy()
    import yfinance as yf

    rows: list[dict[str, object]] = []
    for ticker in tickers:
        info = yf.Ticker(ticker).info or {}
        pe = info.get("trailingPE")
        mcap = info.get("marketCap")
        rows.append(
            {
                "ticker": ticker,
                "pe_ttm": round(float(pe), 2) if _finite_positive(pe) else float("nan"),
                "market_cap": float(mcap) if _finite_positive(mcap) else float("nan"),
                "currency": str(info.get("currency") or ""),
            }
        )
    df = pd.DataFrame(rows).set_index("ticker")
    return df


def fetch_workbench_equities(output_dir: Path, start_year: int = 2020) -> int:
    """拉取中国工作台 8 大 A 股宽基、2 大港股指数与 A股/港股/中概龙头原始日线及估值表。"""
    indices_dir = output_dir / "indices"
    equities_dir = output_dir / "equities"
    indices_dir.mkdir(parents=True, exist_ok=True)
    equities_dir.mkdir(parents=True, exist_ok=True)

    written = 0
    errors: list[str] = []

    # 1. A 股 8 大宽基（原始 OHLCV / amount / pe）
    for code, (name, source, raw_code) in CN_BROAD_INDICES.items():
        idx_path = indices_dir / f"{code}.csv"
        existing = (
            pd.read_csv(idx_path, index_col="date", parse_dates=True) if idx_path.exists() else None
        )
        try:
            if source == "csindex":
                df = fetch_csindex_daily(
                    raw_code, start_date=f"{start_year}-01-01", existing=existing
                )
            else:
                start_d = CHINEXT_START_DATE if raw_code == CHINEXT_CODE else f"{start_year}-01-01"
                df = fetch_cnindex_daily(raw_code, start_date=start_d)
            upsert_timeseries(idx_path, df, column_order=list(df.columns))
            written += 1
        except Exception as exc:
            errors.append(f"宽基 {code}({name}): {exc}")

    # 2. 港股 2 大指数
    for code, (name, _source, raw_code) in HK_INDICES.items():
        try:
            df = fetch_gtimg_hk_index(raw_code)
            upsert_timeseries(indices_dir / f"{code}.csv", df, column_order=list(df.columns))
            written += 1
        except Exception as exc:
            errors.append(f"港股指数 {code}({name}): {exc}")

    # 3. 核心个股原始日线（A股龙头 / 港股龙头 / 美股中概 + 二次上市港股对照）
    pair_hk_extra = {
        hk: (label, "双地对照") for label, hk, _adr, _ratio in HK_ADR_PAIRS if hk not in HK_LEADERS
    }
    all_equities: dict[str, tuple[str, str]] = {
        **CN_A_LEADERS,
        **HK_LEADERS,
        **US_CN_ADRS,
        **pair_hk_extra,
    }
    for ticker, (name, _sector) in all_equities.items():
        try:
            df = fetch_yahoo_equity_daily(ticker, start=f"{start_year}-01-01")
            upsert_timeseries(equities_dir / f"{ticker}.csv", df, column_order=list(df.columns))
            written += 1
        except Exception as exc:
            errors.append(f"个股 {ticker}({name}): {exc}")

    # 4. 核心个股基础估值快照（纯抓取 PE-TTM 与市值，分析层消费）
    fund_tickers = list(CN_A_LEADERS) + list(HK_LEADERS) + list(US_CN_ADRS)
    fund_df = fetch_equity_fundamentals(fund_tickers)
    fund_df.to_csv(equities_dir / "fundamentals.csv")

    if errors:
        raise RuntimeError(f"中国权益抓取存在 {len(errors)} 项失败: " + "; ".join(errors))
    return written


def main() -> None:
    parser = argparse.ArgumentParser(
        description="中国宽基指数、港股指数、核心龙头与 AI 光模块供应链公开数据"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "data" / "china",
        help="CSV 输出目录，默认 data/china",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    frames = fetch_all()
    write_outputs(frames, args.output_dir)
    for name, frame in frames.items():
        print(f"{name}: {len(frame)} 行 × {len(frame.columns)} 列 → {args.output_dir / name}.csv")
    count = fetch_workbench_equities(args.output_dir)
    print(f"中国权益原始日线与估值表更新完成：{count} 个标的")


if __name__ == "__main__":
    main()
