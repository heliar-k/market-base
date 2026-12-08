"""GPU 算力价格与算力衍生品数据。

五个产物（全部是公开端点，无需任何密钥）：

  data/compute/ornn_index.csv      Ornn Compute Price Index（OCPI）逐日现货
                                   → 宽表 date + 7 个 GPU 列，观测日 upsert
  data/compute/quotes.csv          Vast.ai 撮合盘口分布（每日快照）
                                   → (date, source, gpu, billing_type)
  data/compute/market_weekly.csv   GetDeploying 周频中位（厂商挂牌价整理）
                                   → (date, source, gpu, billing_type, reservation_months)
  data/compute/forward_curve.csv   Kalshi 算力合约行权价阶梯（隐含远期曲线的原料）
                                   → (date, gpu, contract_month, expiry, strike)
  data/compute/list_prices.csv     AWS / Azure 挂牌价，折成每卡每小时
                                   → (date, provider, sku)

四个源的口径互不相同，合并看时不要跨源求平均：
  - Ornn 是 neo-cloud 与实际成交的标准化现货价，按业务日发布；免费档只回
    滚动 90 天，历史靠每日 upsert 累积。
  - Vast.ai 是撮合市场挂单价（不是成交价）。
  - GetDeploying 是各云厂商挂牌页与定价 API 的整理，周频中位。
  - AWS / Azure 是官方挂牌价，构成市场天花板。

报价拆成两个文件是为了时效断言能分别判定：Vast 每日写当天行，GetDeploying
是周频，合在一个文件里时整表最大日期永远等于运行日，停更查不出来。

用法：
  ./bin/fetch_compute                    # 全部源
  ./bin/fetch_compute -s ornn,vast       # 指定源
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import date, datetime
from io import StringIO
from urllib.parse import quote

import pandas as pd
import requests

from ..clock import ET, et_today
from ..config import ROOT
from ._io import upsert_rows, upsert_timeseries

logger = logging.getLogger(__name__)

DATA_DIR = ROOT / "data" / "compute"
ORNN_PATH = DATA_DIR / "ornn_index.csv"
QUOTES_PATH = DATA_DIR / "quotes.csv"
WEEKLY_PATH = DATA_DIR / "market_weekly.csv"
FORWARD_PATH = DATA_DIR / "forward_curve.csv"
# 每次抓取后记录 Kalshi 是否有在交易档位：合约集体结算时 CSV 会停更，
# 只看 CSV 分不清「源停摆」与「今天没跑」，分析层靠它把原因说清
KALSHI_STATUS_PATH = DATA_DIR / "kalshi_status.json"
LIST_PATH = DATA_DIR / "list_prices.csv"

HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) market-base"}
TIMEOUT = 60

ORNN_BASE = "https://api.ornnai.com"
# API 里的型号名 → CSV 列名
ORNN_GPUS = {
    "H100 SXM": "H100",
    "H200": "H200",
    "A100 SXM4": "A100",
    "B200": "B200",
    "B300": "B300",
    "RTX 5090": "RTX5090",
    "RTX PRO 6000 WS": "RTXPRO6000",
}

VAST_SEARCH = "https://console.vast.ai/api/v0/bundles/"
VAST_GPUS = {
    "H100 SXM": "H100",
    "H200": "H200",
    "A100 SXM4": "A100",
    "B200": "B200",
    "B300": "B300",
}

KALSHI_BASE = "https://external-api.kalshi.com/trade-api/v2"
KALSHI_SERIES = {"KXH100MS": "H100", "KXB200MS": "B200", "KXA100MS": "A100"}
_MONTHS = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}

AWS_URL = (
    "https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/"
    "ec2-ondemand-without-sec-sel/US%20East%20(N.%20Virginia)/Linux/index.json"
)
AWS_SKUS = {
    "p5 4xlarge": ("H100", 1),
    "p5 48xlarge": ("H100", 8),
    "p5en 48xlarge": ("H200", 8),
    "p4d 24xlarge": ("A100", 8),
    "p4de 24xlarge": ("A100", 8),
    "p6-b200 48xlarge": ("B200", 8),
    "p6-b300 48xlarge": ("B300", 8),
}

AZURE_URL = "https://prices.azure.com/api/retail/prices"
AZURE_SKUS = {
    "Standard_ND96isr_H100_v5": ("H100", 8),
    "Standard_ND96is_H100_v5": ("H100", 8),
    "Standard_ND96is_noIB_H100_v5": ("H100", 8),
    "Standard_ND96isrf_H100_v5": ("H100", 8),
    "Standard_ND96asr_v4": ("A100", 8),
    "Standard_NC80adis_H100_v5": ("H100", 2),
}

GD_URL = "https://getdeploying.com/dataset/gpu-prices/weekly.csv"
GD_GPUS = {
    "nvidia-h100": "H100",
    "nvidia-h200": "H200",
    "nvidia-a100": "A100",
    "nvidia-b200": "B200",
    "nvidia-b300": "B300",
    "nvidia-gb200": "GB200",
    "nvidia-gb300": "GB300",
    "amd-mi300x": "MI300X",
}

QUOTE_COLUMNS = [
    "date",
    "source",
    "gpu",
    "billing_type",
    "reservation_months",
    "min",
    "p50",
    "p90",
    "max",
    "offerings",
    "providers",
]


def _request(
    url: str, *, method: str = "GET", params=None, body=None, tries: int = 3
) -> requests.Response:
    last: Exception | None = None
    for attempt in range(tries):
        try:
            if method == "POST":
                resp = requests.post(url, json=body, timeout=TIMEOUT, headers=HEADERS)
            else:
                resp = requests.get(url, params=params, timeout=TIMEOUT, headers=HEADERS)
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last = exc
            if attempt < tries - 1:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"{url} 请求失败（{tries} 次）：{last}")


def _payload(resp: requests.Response, key: str, label: str) -> dict:
    """校验返回体。

    这几个源会用 HTTP 200 回错误体（Kalshi 的 ip_blocked、Vast 的 success=false），
    raise_for_status() 拦不住，缺键当空数据继续跑就是静默丢一天。
    """
    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"{label} 返回非 JSON：{resp.text[:200]}") from exc
    if not isinstance(data, dict) or key not in data:
        raise RuntimeError(f"{label} 返回异常体：{str(data)[:200]}")
    return data


def _write_snapshot(path, frame: pd.DataFrame, sort_by: list[str]) -> None:
    """按日期整段替换。

    upsert_rows 只覆盖同键行，当天重新抓取时已经消失的键（Kalshi 下架的档位、
    Vast 撤掉的型号）会作为旧行留在文件里，阶梯里就会出现前一次运行的残留。
    """
    days = set(frame["date"].unique())
    if path.exists():
        old = pd.read_csv(path)
        frame = pd.concat([old[~old["date"].isin(days)], frame], ignore_index=True)
    frame.sort_values(sort_by).to_csv(path, index=False)


def _check_index(values: pd.Series, label: str) -> None:
    if (values.dropna() <= 0).any():
        raise ValueError(f"{label} 出现非正指数值")
    if (values.dropna() > 100).any():
        raise ValueError(f"{label} 出现超出合理范围的指数值")


def _ornn_frame(history: dict[str, list[dict]], latest: list[dict]) -> pd.DataFrame:
    columns: dict[str, pd.Series] = {}
    for api_name, column in ORNN_GPUS.items():
        rows = history.get(api_name) or []
        if not rows:
            logger.warning("Ornn %s 无历史返回（该列留空）", api_name)
            continue
        columns[column] = pd.Series({r["timestamp"][:10]: r["index_value"] for r in rows})

    for item in latest:
        column = ORNN_GPUS.get(item["gpu_type"])
        if column is None:
            continue
        series = columns.get(column)
        if series is None:
            series = columns[column] = pd.Series(dtype=float)
        series.loc[item["date"][:10]] = item["index_value"]

    if not columns:
        raise ValueError("Ornn 未返回任何指数序列")
    frame = pd.DataFrame(columns)
    frame.index = pd.to_datetime(frame.index)
    # 缺列的 GPU 只留空列，不让单个型号的故障带走整批
    frame = frame.reindex(columns=list(ORNN_GPUS.values()))
    for column in frame.columns:
        if frame[column].notna().any():
            _check_index(frame[column], f"Ornn {column}")
    return frame.sort_index()


def fetch_ornn(day: date) -> int:
    history: dict[str, list[dict]] = {}
    failed: list[str] = []
    for api_name in ORNN_GPUS:
        try:
            payload = _payload(
                _request(f"{ORNN_BASE}/api/gpu/{quote(api_name)}/index-history"),
                "data",
                f"Ornn {api_name}",
            )
            history[api_name] = payload.get("data") or []
        except Exception as exc:
            logger.error("Ornn %s 拉取失败：%s", api_name, exc)
            failed.append(api_name)
    latest = (
        _payload(_request(f"{ORNN_BASE}/api/daily-index/all"), "data", "Ornn daily-index").get(
            "data"
        )
        or []
    )
    frame = _ornn_frame(history, latest)
    upsert_timeseries(ORNN_PATH, frame, column_order=list(ORNN_GPUS.values()))
    logger.info("Ornn 指数 → %s：%d 行，%s", ORNN_PATH, len(frame), frame.index[-1].date())
    # 成功列先写入，再报错：单个型号挂掉不能带走其余六列当天数据
    if failed:
        raise RuntimeError("Ornn 型号拉取失败：" + "、".join(failed))
    return len(frame)


def _vast_stats(prices: list[float]) -> dict[str, float]:
    series = pd.Series(prices)
    return {
        "min": round(float(series.min()), 4),
        "p50": round(float(series.median()), 4),
        "p90": round(float(series.quantile(0.9)), 4),
        "max": round(float(series.max()), 4),
    }


def _vast_row(day: date, gpu: str, offers: list[dict]) -> dict | None:
    # 不可租挂单（rentable=false）价格偏低但不是能买到的容量，不能进分布
    valid = [
        o
        for o in offers
        if o.get("dph_total") and o.get("num_gpus") and o.get("rentable") is not False
    ]
    if not valid:
        return None
    # dph_base 只含算力，dph_total 额外含存储与网络；比价用前者
    prices = [float(o.get("dph_base") or o["dph_total"]) / float(o["num_gpus"]) for o in valid]
    return {
        "date": day.isoformat(),
        "source": "vast",
        "gpu": gpu,
        "billing_type": "SPOT",
        "reservation_months": None,
        "offerings": len(prices),
        # 撮合市场的供给方 = 不同 host；同一台机器可有多条 offer
        "providers": len({o.get("host_id") for o in valid if o.get("host_id")}),
        **_vast_stats(prices),
    }


def fetch_vast(day: date) -> int:
    """Vast.ai 撮合盘口分布。

    接口一次最多回 64 条（limit 参数无效，truncated 恒为 false），因此按价格升序
    取最便宜的一屏作为「现货地板」样本；64 条覆盖不到长尾，p90 只代表这一屏。
    shortcut: 单次上限 64 条，需要真实分布时按 num_gpus 分档多次查询再合并。
    """
    rows: list[dict] = []
    for api_name, gpu in VAST_GPUS.items():
        payload = _payload(
            _request(
                VAST_SEARCH,
                method="POST",
                body={
                    "gpu_name": {"eq": api_name},
                    "rentable": {"eq": True},
                    "order": [["dph_total", "asc"]],
                },
            ),
            "offers",
            f"Vast {api_name}",
        )
        row = _vast_row(day, gpu, payload.get("offers") or [])
        if row is None:
            logger.warning("Vast %s 无报价（跳过）", api_name)
            continue
        rows.append(row)
    if not rows:
        raise ValueError("Vast 未返回任何报价")
    frame = pd.DataFrame(rows)[QUOTE_COLUMNS]
    _write_snapshot(QUOTES_PATH, frame, ["date", "source", "gpu"])
    logger.info("Vast 报价 → %s：%s", QUOTES_PATH, [f"{r['gpu']}@{r['p50']}" for r in rows])
    return len(rows)


def _kalshi_month(event_ticker: str) -> str | None:
    """KXH100MS-26DEC → 2026-12-01（合约月份首日）；无法解析返回 None。"""
    code = event_ticker.rsplit("-", 1)[-1]
    if len(code) != 5 or code[2:] not in _MONTHS:
        return None
    return f"20{code[:2]}-{_MONTHS[code[2:]]:02d}-01"


def _kalshi_close_date(close_time: str) -> str:
    """close_time 是 UTC 的月末 23:59（次日 04:59Z），取美东日期才是真正的到期日。"""
    return (
        datetime.fromisoformat(close_time.replace("Z", "+00:00")).astimezone(ET).date().isoformat()
    )


def _kalshi_rows(events: list[dict], day: date, gpu: str) -> list[dict]:
    """只保留仍在交易的档位；expiry 用市场 close_time 的日期（跨月结算）。"""
    rows: list[dict] = []
    for event in events:
        contract_month = _kalshi_month(event["event_ticker"])
        if contract_month is None:
            continue
        for market in event.get("markets") or []:
            if market.get("status") != "active":
                continue
            strike = market.get("floor_strike")
            close_time = market.get("close_time")
            if strike is None or not close_time:
                continue
            yes_bid = float(market.get("yes_bid_dollars") or 0)
            yes_ask = float(market.get("yes_ask_dollars") or 0)
            last = float(market.get("last_price_dollars") or 0)
            if yes_bid > 0 and yes_ask > yes_bid:
                yes_price = (yes_bid + yes_ask) / 2
            elif last > 0:
                # 盘口空时不拿 0 当价格：last 也为 0 则该档没有可用报价，整行丢弃
                yes_price = last
            else:
                continue
            rows.append(
                {
                    "date": day.isoformat(),
                    "gpu": gpu,
                    "contract_month": contract_month,
                    "expiry": _kalshi_close_date(close_time),
                    "strike": float(strike),
                    "yes_price": round(yes_price, 4),
                    "open_interest": float(market.get("open_interest_fp") or 0),
                }
            )
    return rows


def _write_kalshi_status(day: date, active_strikes: int) -> None:
    """每次抓取后落一次：0 档位说明合约已集体结算，非抓取失败。"""
    KALSHI_STATUS_PATH.write_text(
        json.dumps(
            {
                "last_checked": day.isoformat(),
                "active_strikes": active_strikes,
                "state": "live" if active_strikes > 0 else "no_active",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def fetch_kalshi(day: date) -> int:
    """Kalshi 算力合约行权价阶梯；隐含远期价在分析层由阶梯积分得出。

    合约已全部结算时 events 仍会返回（全部 finalized），此时没有可入库的档位：
    保留上次快照并返回 0，让 data_freshness 去报过期，不要把整批源一起标红。
    """
    rows: list[dict] = []
    for series, gpu in KALSHI_SERIES.items():
        payload = _payload(
            _request(
                f"{KALSHI_BASE}/events",
                params={"series_ticker": series, "limit": 200, "with_nested_markets": "true"},
            ),
            "events",
            f"Kalshi {series}",
        )
        rows.extend(_kalshi_rows(payload["events"], day, gpu))
    if not rows:
        logger.warning("Kalshi 无在交易档位（合约已全部结算），保留上次快照：%s", FORWARD_PATH)
        _write_kalshi_status(day, 0)
        return 0
    frame = pd.DataFrame(rows)
    _write_snapshot(FORWARD_PATH, frame, ["date", "gpu", "expiry", "strike"])
    _write_kalshi_status(day, len(rows))
    months = frame.groupby("gpu")["contract_month"].nunique().to_dict()
    logger.info("Kalshi 阶梯 → %s：%d 行，合约月份 %s", FORWARD_PATH, len(frame), months)
    return len(frame)


def _azure_hourly(items: list[dict]) -> float | None:
    """Azure 同一 SKU 会同时挂 Low Priority / Spot / DevTest / Windows 多个计量，价格差数倍。

    只认 Linux 基础档：Consumption、按小时计、skuName 不带优先级后缀、meterName 与
    skuName 相同、productName 不含 Windows；余下多条取最低价。
    """
    base = [
        i
        for i in items
        if i.get("type") == "Consumption"
        and i.get("unitOfMeasure") == "1 Hour"
        and i.get("meterName") == i.get("skuName")
        and not any(tag in (i.get("skuName") or "") for tag in ("Spot", "Low Priority"))
        and "Windows" not in (i.get("productName") or "")
    ]
    if not base:
        return None
    return min(float(i["retailPrice"]) for i in base)


def fetch_list_prices(day: date) -> int:
    """AWS 与 Azure 挂牌价，按实例卡数折成每卡每小时。"""
    rows: list[dict] = []

    aws = _payload(_request(AWS_URL), "regions", "AWS 定价表")
    region = next(iter(aws["regions"].values()))
    for sku, (gpu, count) in AWS_SKUS.items():
        match = next((v for k, v in region.items() if k.startswith(f"{sku} ")), None)
        if match is None or not match.get("price"):
            logger.warning("AWS %s 无价格（跳过）", sku)
            continue
        hourly = float(match["price"])
        rows.append(
            {
                "date": day.isoformat(),
                "provider": "aws",
                "sku": sku,
                "gpu": gpu,
                "gpu_count": count,
                "price_hour": round(hourly, 4),
                "per_gpu_hour": round(hourly / count, 4),
            }
        )

    for sku, (gpu, count) in AZURE_SKUS.items():
        payload = _payload(
            _request(
                AZURE_URL,
                params={
                    "$filter": (
                        "serviceName eq 'Virtual Machines' "
                        f"and armSkuName eq '{sku}' and armRegionName eq 'eastus'"
                    )
                },
            ),
            "Items",
            f"Azure {sku}",
        )
        hourly = _azure_hourly(payload["Items"])
        if hourly is None:
            logger.warning("Azure %s 无基础档价格（跳过）", sku)
            continue
        rows.append(
            {
                "date": day.isoformat(),
                "provider": "azure",
                "sku": sku,
                "gpu": gpu,
                "gpu_count": count,
                "price_hour": round(hourly, 4),
                "per_gpu_hour": round(hourly / count, 4),
            }
        )

    if not rows:
        raise ValueError("AWS 与 Azure 均未返回价格")
    frame = pd.DataFrame(rows)
    _write_snapshot(LIST_PATH, frame, ["date", "provider", "sku"])
    logger.info("挂牌价 → %s：%d 行", LIST_PATH, len(frame))
    return len(frame)


def _getdeploying_frame(raw: pd.DataFrame) -> pd.DataFrame:
    """billing_type 原样保留。

    源里 ON_DEMAND 与 ON_DEMAND_MINUTE、RESERVATION 与 RESERVATION_12_MONTH 是
    并列的独立序列（reservation_months 都为空），归并成同一键会互相覆盖。
    """
    raw = raw[raw["gpu_slug"].isin(GD_GPUS)]
    frame = pd.DataFrame(
        {
            "date": raw["date"],
            "source": "getdeploying",
            "gpu": raw["gpu_slug"].map(GD_GPUS),
            "billing_type": raw["billing_type"],
            "reservation_months": raw["reservation_months"],
            "min": raw["min_price"],
            "p50": raw["provider_median_price"],
            "p90": None,
            "max": raw["max_price"],
            "offerings": raw["offering_count"],
            "providers": raw["provider_count"],
        }
    )
    return frame[QUOTE_COLUMNS]


def fetch_getdeploying(day: date) -> int:
    """GetDeploying 周频数据集：同一天重复抓取按复合键覆盖，不累积重复行。"""
    text = _request(GD_URL).text
    frame = _getdeploying_frame(pd.read_csv(StringIO(text)))
    if frame.empty:
        raise ValueError("GetDeploying 数据集里没有目标型号")
    # 历史序列只增不删：周表每次重发完整历史，源若截断不能连带删掉本地已存的周次
    upsert_rows(
        WEEKLY_PATH,
        frame,
        subset=["date", "source", "gpu", "billing_type", "reservation_months"],
        sort_by=["date", "gpu", "billing_type", "reservation_months"],
    )
    logger.info(
        "GetDeploying → %s：%d 行，%s ~ %s",
        WEEKLY_PATH,
        len(frame),
        frame["date"].min(),
        frame["date"].max(),
    )
    return len(frame)


SOURCES = {
    "ornn": fetch_ornn,
    "vast": fetch_vast,
    "kalshi": fetch_kalshi,
    "list": fetch_list_prices,
    "getdeploying": fetch_getdeploying,
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="GPU 算力价格数据")
    parser.add_argument("-s", "--sources", default=",".join(SOURCES), help="逗号分隔的源名")
    args = parser.parse_args(argv)

    names = [name.strip() for name in args.sources.split(",") if name.strip()]
    unknown = [name for name in names if name not in SOURCES]
    if unknown:
        parser.error(f"未知源：{unknown}，可选 {list(SOURCES)}")

    day = et_today()
    failures: list[str] = []
    # 每个源各自尝试，跑完再统一报错：单源挂掉不应吞掉其余源的当日数据
    for name in names:
        try:
            SOURCES[name](day)
        except Exception as exc:
            logger.error("%s 失败：%s", name, exc)
            failures.append(f"{name}: {exc}")
    if failures:
        raise RuntimeError("部分源失败：" + "; ".join(failures))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
