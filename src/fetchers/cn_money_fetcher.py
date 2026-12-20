from __future__ import annotations

import argparse
import logging
import re
import time
from datetime import date, timedelta
from urllib.parse import urljoin

import pandas as pd
import requests

from ..config import ROOT
from ._io import upsert_timeseries
from .cfets_fetcher import _LegacyTLSAdapter

logger = logging.getLogger(__name__)

FRR_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/FrrHis"
SHIBOR_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-shibor/ShiborHis"
LPR_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/LprHis"
PBC_OMO_INDEX = "http://www.pbc.gov.cn/zhengcehuobisi/125207/125213/125431/125475/index.html"

INTERBANK_COLUMNS = [
    "fdr001",
    "fdr007",
    "fdr014",
    "fr001",
    "fr007",
    "fr014",
    "shibor_on",
    "shibor_1w",
    "shibor_2w",
    "shibor_1m",
    "shibor_3m",
    "shibor_6m",
    "shibor_9m",
    "shibor_1y",
    "lpr_1y",
    "lpr_5y",
]

# 单位约定：所有 *_100m_cny 为亿元人民币（100 million CNY）
OMO_RAW_COLUMNS = [
    "omo_7d_rate",
    "omo_7d_100m_cny",
    "omo_on_rate",
    "omo_on_100m_cny",
    "omo_14d_100m_cny",
    "omo_other_100m_cny",
    "omo_total_100m_cny",
]

OMO_COLUMNS = [
    *OMO_RAW_COLUMNS,
    "omo_maturity_100m_cny",
    "omo_net_100m_cny",
]


def _chinamoney_session(referer: str = "https://www.chinamoney.com.cn/") -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": "Mozilla/5.0", "Referer": referer})
    session.mount("https://", _LegacyTLSAdapter())
    return session


def _pbc_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": "Mozilla/5.0"})
    return session


def _to_float(val: object) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in {"-", "--", "---"}:
        return None
    try:
        return round(float(s), 4)
    except ValueError:
        return None


def parse_frr_records(records: list[dict]) -> pd.DataFrame:
    rows: dict[str, dict[str, float | None]] = {}
    for rec in records:
        fmap = rec.get("frValueMap") or {}
        obs = str(fmap.get("date") or rec.get("lfiProducDate") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", obs):
            continue
        rows[obs] = {
            "fdr001": _to_float(fmap.get("FDR001")),
            "fdr007": _to_float(fmap.get("FDR007")),
            "fdr014": _to_float(fmap.get("FDR014")),
            "fr001": _to_float(fmap.get("FR001")),
            "fr007": _to_float(fmap.get("FR007")),
            "fr014": _to_float(fmap.get("FR014")),
        }
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    df.index.name = "date"
    return df


def fetch_frr_history(start: date, end: date) -> pd.DataFrame:
    """拉取回购定盘利率（FDR001/007/014 与 FR001/007/014）。"""
    session = _chinamoney_session("https://www.chinamoney.com.cn/chinese/bkfrr/")
    frames: list[pd.DataFrame] = []
    cur = start
    while cur <= end:
        chunk_end = min(end, cur + timedelta(days=30))
        resp = session.post(
            FRR_URL,
            params={"lang": "CN", "startDate": cur.isoformat(), "endDate": chunk_end.isoformat()},
            timeout=25,
        )
        resp.raise_for_status()
        part = parse_frr_records(resp.json().get("records") or [])
        if not part.empty:
            frames.append(part)
        cur = chunk_end + timedelta(days=1)
        if cur <= end:
            time.sleep(0.35)
    if not frames:
        raise RuntimeError(f"中国货币网 FrrHis 在 {start}~{end} 未返回任何记录")
    df = pd.concat(frames)
    return df[~df.index.duplicated(keep="last")].sort_index()


def parse_shibor_records(records: list[dict]) -> pd.DataFrame:
    rows: dict[str, dict[str, float | None]] = {}
    for rec in records:
        obs = str(rec.get("showDateCN") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", obs):
            continue
        rows[obs] = {
            "shibor_on": _to_float(rec.get("ON")),
            "shibor_1w": _to_float(rec.get("1W")),
            "shibor_2w": _to_float(rec.get("2W")),
            "shibor_1m": _to_float(rec.get("1M")),
            "shibor_3m": _to_float(rec.get("3M")),
            "shibor_6m": _to_float(rec.get("6M")),
            "shibor_9m": _to_float(rec.get("9M")),
            "shibor_1y": _to_float(rec.get("1Y")),
        }
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    df.index.name = "date"
    return df


def fetch_shibor_history(start: date, end: date) -> pd.DataFrame:
    """拉取 SHIBOR 全期限历史（30 天分段 + bkshibor Referer，避免限流）。"""
    session = _chinamoney_session("https://www.chinamoney.com.cn/chinese/bkshibor/")
    frames: list[pd.DataFrame] = []
    cur = start
    while cur <= end:
        chunk_end = min(end, cur + timedelta(days=30))
        resp = session.post(
            SHIBOR_URL,
            params={"lang": "CN", "startDate": cur.isoformat(), "endDate": chunk_end.isoformat()},
            timeout=25,
        )
        resp.raise_for_status()
        part = parse_shibor_records(resp.json().get("records") or [])
        if not part.empty:
            frames.append(part)
        cur = chunk_end + timedelta(days=1)
        if cur <= end:
            time.sleep(0.35)
    if not frames:
        raise RuntimeError(f"中国货币网 ShiborHis 在 {start}~{end} 未返回任何记录")
    df = pd.concat(frames)
    return df[~df.index.duplicated(keep="last")].sort_index()


def parse_lpr_records(records: list[dict]) -> pd.DataFrame:
    rows: dict[str, dict[str, float | None]] = {}
    for rec in records:
        obs = str(rec.get("showDateCN") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", obs):
            continue
        rows[obs] = {
            "lpr_1y": _to_float(rec.get("1Y")),
            "lpr_5y": _to_float(rec.get("5Y")),
        }
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    df.index.name = "date"
    return df


def fetch_lpr_history() -> pd.DataFrame:
    """拉取最近一年 LPR（1Y / 5Y）月度报价。"""
    session = _chinamoney_session("https://www.chinamoney.com.cn/chinese/bklpr/")
    resp = session.post(LPR_URL, params={"lang": "CN"}, timeout=25)
    resp.raise_for_status()
    df = parse_lpr_records(resp.json().get("records") or [])
    if df.empty:
        raise RuntimeError("中国货币网 LprHis 未返回任何记录")
    return df


def _strip_tags(html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


def parse_pbc_omo_html(html: str) -> dict[str, object] | None:
    """解析单篇人民银行公开市场业务交易公告（支持 7 天、隔夜、14 天及其他逆回购）。"""
    zoom = re.search(r'id="zoom"[^>]*>(.*?)</div>', html, flags=re.S | re.I)
    body = _strip_tags(zoom.group(1) if zoom else html)
    m_date = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", body)
    if m_date is None:
        return None
    obs_date = f"{int(m_date.group(1)):04d}-{int(m_date.group(2)):02d}-{int(m_date.group(3)):02d}"

    row: dict[str, object] = {
        "date": obs_date,
        "omo_7d_rate": None,
        "omo_7d_100m_cny": 0.0,
        "omo_on_rate": None,
        "omo_on_100m_cny": 0.0,
        "omo_14d_100m_cny": 0.0,
        "omo_other_100m_cny": 0.0,
    }

    compact = re.sub(r"(?<=\d)\s+(?=[\d.%])", "", body)
    compact = re.sub(r"(?<=\.)\s+(?=\d)", "", compact)
    found_table = False
    for m in re.finditer(
        r"(隔夜|(\d+)\s*天)\s+(\d+(?:\.\d+)?)\s*%\s+(\d+(?:\.\d+)?)\s*亿元"
        r"(?:\s+(\d+(?:\.\d+)?)\s*亿元)?",
        compact,
    ):
        found_table = True
        term_raw = m.group(1)
        rate = round(float(m.group(3)), 4)
        amt = round(float(m.group(5) or m.group(4)), 2)
        if term_raw == "隔夜":
            row["omo_on_rate"] = rate
            row["omo_on_100m_cny"] = round(float(row["omo_on_100m_cny"]) + amt, 2)
        elif m.group(2) == "7":
            row["omo_7d_rate"] = rate
            row["omo_7d_100m_cny"] = round(float(row["omo_7d_100m_cny"]) + amt, 2)
        elif m.group(2) == "14":
            row["omo_14d_100m_cny"] = round(float(row["omo_14d_100m_cny"]) + amt, 2)
        else:
            row["omo_other_100m_cny"] = round(float(row["omo_other_100m_cny"]) + amt, 2)

    if row["omo_on_100m_cny"] == 0.0:
        m_on = re.search(r"开展了\s*(\d+(?:\.\d+)?)\s*亿元隔夜逆回购", compact)
        if m_on:
            row["omo_on_100m_cny"] = round(float(m_on.group(1)), 2)

    if not found_table:
        m_7d = re.search(r"开展了\s*(\d+(?:\.\d+)?)\s*亿元\s*7\s*天期逆回购", compact)
        if m_7d:
            row["omo_7d_100m_cny"] = round(float(m_7d.group(1)), 2)
        elif "未开展" not in compact and "不开展" not in compact and row["omo_on_100m_cny"] == 0.0:
            return None

    row["omo_total_100m_cny"] = round(
        float(row["omo_7d_100m_cny"])
        + float(row["omo_on_100m_cny"])
        + float(row["omo_14d_100m_cny"])
        + float(row["omo_other_100m_cny"]),
        2,
    )
    return row


def compute_omo_net(df: pd.DataFrame) -> pd.DataFrame:
    """基于全量 OMO 历史按 7 天 / 隔夜 / 14 天自然期限推算到期与净投放（亿元）。

    首 7 个自然日缺少前序操作覆盖，到期量与净投放留空为 NaN，不填 0 伪造数据。
    """
    if df.empty:
        return df
    out = df.copy().sort_index()
    idx_dates = [pd.Timestamp(d).date() for d in out.index]
    first_date = idx_dates[0]
    mat_map: dict[date, float] = {}
    for d, row in zip(idx_dates, out.to_dict("records")):
        for col, tenor_days in (
            ("omo_on_100m_cny", 1),
            ("omo_7d_100m_cny", 7),
            ("omo_14d_100m_cny", 14),
        ):
            amt = float(row.get(col) or 0.0)
            if amt > 0:
                due = d + timedelta(days=tenor_days)
                mat_map[due] = mat_map.get(due, 0.0) + amt

    sorted_due = sorted(mat_map.items())
    due_pos = 0
    maturities: list[float | None] = []
    nets: list[float | None] = []
    for d, tot in zip(idx_dates, out["omo_total_100m_cny"].tolist()):
        m_amt = 0.0
        while due_pos < len(sorted_due) and sorted_due[due_pos][0] <= d:
            m_amt += sorted_due[due_pos][1]
            due_pos += 1
        if (d - first_date).days < 7:
            maturities.append(None)
            nets.append(None)
        else:
            m_val = round(m_amt, 2)
            maturities.append(m_val)
            nets.append(round(float(tot) - m_val, 2) if pd.notna(tot) else None)
    out["omo_maturity_100m_cny"] = maturities
    out["omo_net_100m_cny"] = nets
    return out.reindex(columns=OMO_COLUMNS)


def fetch_pbc_omo(pages: int = 3) -> pd.DataFrame:
    """抓取人民银行公开市场业务交易公告原始投放记录（不在此处切片算到期）。"""
    session = _pbc_session()
    links: list[str] = []
    # PBC 栏目第 1 页为 index.html，翻页链接在 HTML 内（或 125475/{hash}-{page}.html）
    first_resp = session.get(PBC_OMO_INDEX, timeout=20)
    first_resp.raise_for_status()
    first_resp.encoding = "utf-8"
    page_urls: list[str] = [PBC_OMO_INDEX]
    m_tag = re.search(r'tagname="\[(\d+)\]"|href="([^"]+-2\.html)"', first_resp.text)
    if m_tag and m_tag.group(2):
        base_tpl = m_tag.group(2)[:-7]  # 去掉 -2.html
        for p in range(2, pages + 1):
            page_urls.append(urljoin(PBC_OMO_INDEX, f"{base_tpl}-{p}.html"))
    else:
        for p in range(2, pages + 1):
            page_urls.append(PBC_OMO_INDEX.replace("index.html", f"index_{p}.html"))

    for i, url in enumerate(page_urls):
        if i == 0:
            html_txt = first_resp.text
        else:
            resp = session.get(url, timeout=20)
            if resp.status_code == 404:
                break
            resp.raise_for_status()
            resp.encoding = "utf-8"
            html_txt = resp.text
        found = re.findall(
            r"""href=["']([^"']+index\.html)["'][^>]*>[^<]*公开市场业务交易公告[^<]*<""",
            html_txt,
        )
        for href in found:
            full = urljoin(url, href)
            if full not in links:
                links.append(full)

    if not links:
        raise RuntimeError("人民银行公开市场业务公告页未找到任何公告链接")

    records: dict[str, dict[str, object]] = {}
    for link in links:
        r = session.get(link, timeout=20)
        r.raise_for_status()
        r.encoding = "utf-8"
        rec = parse_pbc_omo_html(r.text)
        if rec:
            obs = str(rec.pop("date"))
            records[obs] = rec
    if not records:
        raise RuntimeError("人民银行 OMO 公告解析为空")
    df = pd.DataFrame.from_dict(records, orient="index").sort_index()
    df.index.name = "date"
    return df.reindex(columns=OMO_RAW_COLUMNS)


def fetch_interbank_rates(lookback_days: int = 45) -> pd.DataFrame:
    end = date.today()
    start = end - timedelta(days=lookback_days)
    frr = fetch_frr_history(start, end)
    shibor = fetch_shibor_history(start, end)
    lpr = fetch_lpr_history()

    df = frr.join(shibor, how="outer").join(lpr, how="outer").sort_index()
    for col in ("lpr_1y", "lpr_5y"):
        if col in df.columns:
            df[col] = df[col].ffill()
    df = df.reindex(columns=INTERBANK_COLUMNS)
    df.index.name = "date"
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description="中国银行间资金利率、LPR 与央行公开市场操作")
    parser.add_argument("--backfill", action="store_true", help="回补近 1 年银行间利率与 8 页 OMO")
    parser.add_argument("--days", type=int, default=45, help="常规拉取回溯天数")
    args = parser.parse_args()

    out_dir = ROOT / "data" / "china" / "liquidity"
    interbank_path = out_dir / "interbank_rates.csv"
    omo_path = out_dir / "pbc_omo.csv"

    lookback = 365 if args.backfill or not interbank_path.exists() else args.days
    interbank = fetch_interbank_rates(lookback_days=lookback)
    upsert_timeseries(
        interbank_path, interbank, backfill=args.backfill, column_order=INTERBANK_COLUMNS
    )
    merged = pd.read_csv(interbank_path, index_col="date")
    for col in ("lpr_1y", "lpr_5y"):
        if col in merged.columns:
            merged[col] = merged[col].ffill()
    merged.to_csv(interbank_path)
    print(
        f"银行间利率 → {interbank_path}（{len(merged)} 行，{merged.index[0]} → {merged.index[-1]}）"
    )

    omo_pages = 8 if args.backfill or not omo_path.exists() else 2
    omo_raw = fetch_pbc_omo(pages=omo_pages)
    # 先把原始投放列 upsert 合并进全量历史，再基于完整历史重算到期与净投放，避免增量切片覆盖历史行
    upsert_timeseries(omo_path, omo_raw, backfill=args.backfill, column_order=OMO_RAW_COLUMNS)
    full_omo = pd.read_csv(omo_path, index_col="date")
    computed_omo = compute_omo_net(full_omo)
    computed_omo.index.name = "date"
    computed_omo.to_csv(omo_path)
    print(
        f"央行 OMO → {omo_path}（{len(computed_omo)} 行，"
        f"{computed_omo.index[0]} → {computed_omo.index[-1]}）"
    )


if __name__ == "__main__":
    main()
