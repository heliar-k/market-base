"""
外汇对日线管线（timsun /assets/fx 面板数据源）。

拉取 config.FX_PAIRS 全部 16 对的 yfinance 日线收盘价，宽表 upsert 到
data/fx/fx_pairs.csv（首次运行自动回填，后续每日增量只追加当日行；
gaps 由每对自身 yf 日线补齐，与 upsert_timeseries 合并语义天然兼容）。

纯 yfinance，无 IBKR 依赖；Actions 每日跑（YF_NO_PROXY=1 直连）。
"""

from __future__ import annotations

import logging
import re

import pandas as pd
import requests

from src.config import FX_PAIRS, ROOT

logger = logging.getLogger(__name__)

PATH = ROOT / "data" / "fx" / "fx_pairs.csv"
PERIOD = "2y"  # 回填深度（60D USD 压力需 ≥ 60 交易日，2y 富余）
SINA_USDCNH_URL = (
    "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/"
    "var%20_x=/NewForexService.getDayKLine?symbol=fx_susdcnh"
)


def fetch_usdcnh_history(days: int = 1100) -> pd.Series:
    """抓取离岸人民币 USDCNH 日线历史（弥补 Yahoo CNH=X 仅返回单日快照的缺口）。"""
    session = requests.Session()
    session.trust_env = False
    resp = session.get(
        SINA_USDCNH_URL,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Referer": "https://finance.sina.com.cn/forex/",
        },
        timeout=20,
    )
    resp.raise_for_status()
    m = re.search(r'"([^"]+)"', resp.text)
    if not m:
        raise ValueError("新浪外汇 USDCNH 日线响应格式异常")
    rows: dict[pd.Timestamp, float] = {}
    for item in m.group(1).split("|"):
        parts = item.strip().split(",")
        if len(parts) < 5:
            continue
        rows[pd.Timestamp(parts[0])] = float(parts[4])
    if not rows:
        raise ValueError("新浪外汇 USDCNH 日线解析为空")
    s = pd.Series(rows, name="USDCNH").sort_index()
    cutoff = pd.Timestamp.today().normalize() - pd.Timedelta(days=days)
    return s[s.index >= cutoff]


def fetch_fx_prices(period: str = PERIOD) -> pd.DataFrame:
    """全对日线收盘宽表（index=date tz-free，列=FX_PAIRS key）。"""
    from src.fetchers.yfinance_fetcher import wide_close

    tickers = {key: ticker for key, (ticker, _n, _g) in FX_PAIRS.items()}
    wide = wide_close(tickers, period)
    if "USDCNH" in FX_PAIRS:
        cnh = fetch_usdcnh_history()
        wide = wide.reindex(wide.index.union(cnh.index)).sort_index()
        if "USDCNH" in wide.columns:
            wide["USDCNH"] = wide["USDCNH"].combine_first(cnh)
        else:
            wide["USDCNH"] = cnh
    return wide


def main() -> None:
    from src.fetchers._io import upsert_timeseries

    wide = fetch_fx_prices()
    if wide.empty:
        raise SystemExit("fx: 无数据")
    upsert_timeseries(PATH, wide, column_order=list(FX_PAIRS))
    logger.info(f"fx: {len(wide)} 行 → {PATH}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    main()
