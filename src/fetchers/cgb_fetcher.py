"""Fetch China 10Y/30Y government bond yields from chinamoney real-time curve.

写入 data/fred/rates/cgb.csv（观测日为 key，upsert）。

数据源：中国货币网（chinamoney.com.cn）债券实时收益率曲线（官方、免费、无 key）
- POST /ags/ms/cm-u-bk-currency/RtimeYldCurv?lang=CN（UA + Referer 即可）
- 返回国债到期收益率全期限（0.1~50Y），每行三档：报买 / 均值 / 报卖
- 每交易日 9:30 首条、每分钟更新至 17:00；周末/节假日无新点（upsert 保留旧值）
- ⚠️ 该站 TLS 为老式 renegotiation（Python 3.13 默认拒绝）→ 复用 cfets 的
  _LegacyTLSAdapter 直连，不走 .env 的 socks5 代理（trust_env=False）

FRED 无中国国债收益率系列（10Y/30Y 均无），yield-curve 页 global_long_end
对照（美/日/中）依赖本 fetcher 产出的 cgb_10y / cgb_30y 两列（单位 %）。
"""

import argparse
import logging
import re
import time
from datetime import date, timedelta

import pandas as pd
import requests

from .cfets_fetcher import _LegacyTLSAdapter  # 同源站点复用 TLS 适配器

logger = logging.getLogger(__name__)

URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/RtimeYldCurv?lang=CN"
CLS_HIS_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/ClsYldCurvHis"
CHINABOND_HIS_URL = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery"

TENORS = {10.0: "cgb_10y", 30.0: "cgb_30y"}  # 标准期限 → 输出列名
FULL_TENORS = {
    0.5: "cgb_6m",
    1.0: "cgb_1y",
    2.0: "cgb_2y",
    3.0: "cgb_3y",
    5.0: "cgb_5y",
    7.0: "cgb_7y",
    10.0: "cgb_10y",
    30.0: "cgb_30y",
}

CGB_CURVE_COLUMNS = [
    "cgb_3m",
    "cgb_6m",
    "cgb_1y",
    "cgb_2y",
    "cgb_3y",
    "cgb_5y",
    "cgb_7y",
    "cgb_10y",
    "cgb_30y",
    "aaa_bank_1y",
    "aaa_bank_3y",
    "aaa_bank_5y",
    "aaa_bank_10y",
    "aaa_cp_1y",
    "aaa_cp_3y",
    "aaa_cp_5y",
    "aaa_cp_10y",
]

_CHINABOND_CURVE_MAP = {
    "中债国债收益率曲线": {
        2: "cgb_3m",
        3: "cgb_6m",
        4: "cgb_1y",
        5: "cgb_3y",
        6: "cgb_5y",
        7: "cgb_7y",
        8: "cgb_10y",
        9: "cgb_30y",
    },
    "中债商业银行普通债收益率曲线(AAA)": {
        4: "aaa_bank_1y",
        5: "aaa_bank_3y",
        6: "aaa_bank_5y",
        8: "aaa_bank_10y",
    },
    "中债中短期票据收益率曲线(AAA)": {
        4: "aaa_cp_1y",
        5: "aaa_cp_3y",
        6: "aaa_cp_5y",
        8: "aaa_cp_10y",
    },
}


def _chinamoney_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://www.chinamoney.com.cn/chinese/bkcurvrty/",
        }
    )
    session.trust_env = False  # 直连，绕过 .env socks5 代理
    session.mount("https://", _LegacyTLSAdapter())
    return session


def _float_or_none(text: str) -> float | None:
    cleaned = text.strip()
    if not cleaned or cleaned in {"-", "--", "---"}:
        return None
    try:
        return round(float(cleaned), 4)
    except ValueError:
        return None


def parse_chinabond_history_html(html: str) -> pd.DataFrame:
    """解析中债登央行页历史收益率曲线 HTML 表格（国债 + AAA 银行债 + AAA 中票）。"""
    rows: dict[str, dict[str, float]] = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S):
        cells = [
            re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", c))
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S)
        ]
        if len(cells) < 10:
            continue
        mapping = _CHINABOND_CURVE_MAP.get(cells[0])
        if mapping is None:
            continue
        obs_date = cells[1]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", obs_date):
            continue
        bucket = rows.setdefault(obs_date, {})
        for idx, col in mapping.items():
            val = _float_or_none(cells[idx])
            if val is not None:
                bucket[col] = val
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    df.index.name = "date"
    return df


def fetch_chinabond_history(start: date, end: date) -> pd.DataFrame:
    """按年分段拉取中债登国债与 AAA 信用债全曲线历史。"""
    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": "Mozilla/5.0"})
    frames: list[pd.DataFrame] = []
    cur = start
    while cur <= end:
        chunk_end = min(end, cur + timedelta(days=360))
        resp = session.get(
            CHINABOND_HIS_URL,
            params={
                "startDate": cur.isoformat(),
                "endDate": chunk_end.isoformat(),
                "gjqx": "0",
                "qxId": "ycqx",
                "locale": "cn_ZH",
            },
            timeout=30,
        )
        resp.raise_for_status()
        part = parse_chinabond_history_html(resp.text)
        if not part.empty:
            frames.append(part)
        cur = chunk_end + timedelta(days=1)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def fetch_chinamoney_2y_history(
    start: date, end: date, target_dates: list[str] | None = None
) -> pd.Series:
    """从中国货币网 ClsYldCurvHis 精准拉取 2Y 国债收盘收益率（支持按指定交易日列表单日查询）。"""
    session = _chinamoney_session()
    session.headers["Referer"] = "https://www.chinamoney.com.cn/chinese/bkcurvclosedyhis/"
    # 每页固定返回 20 条（一个交易日的 20 个期限），按具体日期精确查询稳定可靠
    dates_to_fetch: list[str]
    if target_dates:
        dates_to_fetch = sorted(set(target_dates))
    else:
        dates_to_fetch = [
            (end - timedelta(days=d)).isoformat()
            for d in range(min(35, max(1, (end - start).days + 1)))
        ]
    points: dict[str, float] = {}
    for obs_day in dates_to_fetch:
        resp = session.post(
            CLS_HIS_URL,
            params={
                "lang": "CN",
                "reference": "1",
                "bondType": "CYCC000",
                "startDate": obs_day,
                "endDate": obs_day,
                "termId": "1",
            },
            timeout=20,
        )
        resp.raise_for_status()
        for rec in resp.json().get("records") or []:
            if str(rec.get("yearTermStr", "")).strip() in {"2", "2.0"}:
                obs = str(rec.get("newDateValueCN", ""))[:10]
                val = _float_or_none(str(rec.get("maturityYieldStr", "")))
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", obs) and val is not None:
                    points[obs] = val
        time.sleep(0.15)
    if not points:
        raise RuntimeError(f"中国货币网 ClsYldCurvHis 在 {start}~{end} 未返回任何 2Y 收益率")
    return pd.Series(points, name="cgb_2y").sort_index()


def fetch_cgb_realtime_full() -> pd.DataFrame:
    """拉取当日国债实时曲线全期限（含 2Y）。"""
    session = _chinamoney_session()
    resp = session.post(URL, timeout=30)
    resp.raise_for_status()
    payload = resp.json()
    rows = payload.get("data", {}).get("data", [])
    out: dict[str, float] = {}
    for r in rows:
        if len(r) > 6 and r[6] and r[3]:
            col = FULL_TENORS.get(float(r[3]))
            if col:
                out[col] = round(float(r[6]), 4)
    if not out:
        return pd.DataFrame()
    obs_date = str(payload.get("data", {}).get("date", ""))[:10]
    if not obs_date:
        obs_date = pd.Timestamp.now().strftime("%Y-%m-%d")
    df = pd.DataFrame([out], index=[obs_date])
    df.index.name = "date"
    return df


def fetch_cgb_full_curve(lookback_days: int = 45, include_2y_history: bool = True) -> pd.DataFrame:
    """拉取中债全曲线与 AAA 信用曲线，并用中国货币网补齐 2Y 与当日实时点。"""
    end = date.today()
    start = end - timedelta(days=lookback_days)
    df = fetch_chinabond_history(start, end)
    if include_2y_history and not df.empty:
        # 精选近 25 个交易日 + 1月前 + 1年前锚点日精准补全 2Y 序列
        avail = list(df.index)
        pick = avail[-25:]
        for lag_days in (30, 365):
            cutoff = (pd.Timestamp(avail[-1]) - pd.Timedelta(days=lag_days)).strftime("%Y-%m-%d")
            earlier = [d for d in avail if d <= cutoff]
            if earlier:
                pick.append(earlier[-1])
        s2y = fetch_chinamoney_2y_history(start, end, target_dates=pick)
        if not s2y.empty:
            df = df.join(s2y, how="outer")
    rt = fetch_cgb_realtime_full()
    if not rt.empty:
        if df.empty:
            df = rt
        else:
            df = rt.combine_first(df)
    if df.empty:
        return pd.DataFrame()
    df = df.reindex(columns=CGB_CURVE_COLUMNS).sort_index()
    df.index.name = "date"
    return df


def fetch_cgb_curves() -> pd.DataFrame:
    """拉取当日国债实时曲线，返回单行宽表 {cgb_10y, cgb_30y}，index=曲线日期。"""
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://www.chinamoney.com.cn/chinese/bkcurvrty/",
        }
    )
    session.trust_env = False  # 直连，绕过 .env socks5 代理
    session.mount("https://", _LegacyTLSAdapter())

    resp = session.post(URL, timeout=30)
    resp.raise_for_status()
    payload = resp.json()

    # data.data: 每行 8 列 [买, 卖, 均?, 待偿期, 标准期限标记, 买, 均值, 卖]
    # 实测 10Y 行 = ['', '', '', '10.0', '', 1.7194, 1.7145, 1.7096] → idx6 为均值档
    rows = payload.get("data", {}).get("data", [])
    out: dict[str, float] = {}
    for r in rows:
        if len(r) > 6 and r[6]:
            col = TENORS.get(float(r[3])) if r[3] else None
            if col:
                out[col] = round(float(r[6]), 4)
    if not out:
        return pd.DataFrame()

    date = str(payload.get("data", {}).get("date", ""))[:10]
    if not date:
        date = pd.Timestamp.now().strftime("%Y-%m-%d")
    return pd.DataFrame([out], index=[date])


if __name__ == "__main__":
    from ..config import ROOT
    from ._io import upsert_timeseries

    parser = argparse.ArgumentParser(description="中国国债全曲线与 AAA 信用债曲线")
    parser.add_argument("--backfill", action="store_true", help="全量回补近 3 年历史并覆盖")
    parser.add_argument(
        "--days", type=int, default=45, help="常规拉取回溯天数（默认 45，--backfill 时为 1100）"
    )
    args = parser.parse_args()

    full_path = ROOT / "data" / "china" / "rates" / "cgb_curve.csv"
    legacy_path = ROOT / "data" / "fred" / "rates" / "cgb.csv"

    lookback = 1100 if args.backfill or not full_path.exists() else args.days
    full_df = fetch_cgb_full_curve(lookback_days=lookback)
    if full_df.empty:
        raise RuntimeError("中债全曲线拉取为空，拒绝静默跳过")
    upsert_timeseries(full_path, full_df, backfill=args.backfill, column_order=CGB_CURVE_COLUMNS)
    print(
        f"CGB 全曲线 → {full_path}（{len(full_df)} 行，{full_df.index[0]} → {full_df.index[-1]}）"
    )
    legacy_df = full_df[["cgb_10y", "cgb_30y"]].dropna(how="all")
    if not legacy_df.empty:
        upsert_timeseries(legacy_path, legacy_df, backfill=False)
        print(f"CGB 10Y/30Y → {legacy_path}（最新 {legacy_df.index[-1]}）")
