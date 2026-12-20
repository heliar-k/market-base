from __future__ import annotations

import argparse
import html as html_lib
import logging
import re
from urllib.parse import urljoin

import pandas as pd
import requests

from ..config import ROOT
from ._io import upsert_timeseries

logger = logging.getLogger(__name__)

PBC_STATS_INDEX = "http://www.pbc.gov.cn/diaochatongjisi/116219/116319/index.html"
PBC_REPORT_INDEX = "http://www.pbc.gov.cn/diaochatongjisi/116219/116225/index.html"

# 单位约定：tsf_stock_t_cny 为万亿元；*_100m_cny 为亿元人民币（Unit: 100 Million Yuan）
TSF_MONEY_COLUMNS = [
    "tsf_stock_t_cny",
    "tsf_stock_yoy_pct",
    "tsf_flow_100m_cny",
    "rmb_loan_flow_100m_cny",
    "gov_bond_flow_100m_cny",
    "corp_bond_flow_100m_cny",
    "shadow_credit_flow_100m_cny",
    "equity_flow_100m_cny",
    "m2_100m_cny",
    "m1_100m_cny",
    "m0_100m_cny",
    "m2_yoy_pct",
    "m1_yoy_pct",
    "m1_m2_gap_pp",
    "household_mlt_loan_stock_100m_cny",
    "corp_mlt_loan_stock_100m_cny",
    "household_mlt_loan_flow_100m_cny",
    "corp_mlt_loan_flow_100m_cny",
]


def _session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": "Mozilla/5.0"})
    return s


def _get_text(session: requests.Session, url: str) -> str:
    resp = session.get(url, timeout=25)
    resp.raise_for_status()
    raw = resp.content
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(enc)
            markers = ("社会融资", "货币供应", "统计数据", "住户贷款", "金融统计", "中国人民银行")
            if any(k in text for k in markers):
                return text
        except UnicodeDecodeError:
            continue
    return raw.decode(resp.apparent_encoding or "utf-8", errors="replace")


def _clean_cell(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw)
    text = html_lib.unescape(text).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _table_rows(html: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I):
        cells = [
            _clean_cell(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
        ]
        non_empty = [c for c in cells if c]
        if non_empty:
            rows.append(non_empty)
    return rows


def _to_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = val.replace(",", "").replace(" ", "").strip()
    if not s or s in {"-", "--", "—", "…", "..."}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _month_end(label: str) -> str | None:
    m = re.search(r"(20\d{2})\s*[.\-/年]\s*(\d{1,2})", label)
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12):
        return None
    return pd.Period(f"{year}-{month:02d}", freq="M").end_time.strftime("%Y-%m-%d")


def parse_tsf_stock_htm(html: str) -> pd.DataFrame:
    """解析社会融资规模存量统计表 .htm（万亿元 + 存量同比 %）。"""
    rows = _table_rows(html)
    months: list[str] = []
    stock_row: list[str] | None = None
    for row in rows:
        found = [_month_end(c) for c in row if _month_end(c)]
        if len(found) >= 3 and not months:
            months = [m for m in found if m]
            continue
        if "社会融资规模存量" in row[0] and ("AFRE" in row[0] or len(row) >= 3):
            stock_row = row
            break
    if not months or stock_row is None:
        return pd.DataFrame()
    nums = [_to_float(c) for c in stock_row[1:]]
    out: dict[str, dict[str, float | None]] = {}
    for i, m_end in enumerate(months):
        idx = i * 2
        if idx + 1 >= len(nums):
            break
        stk, yoy = nums[idx], nums[idx + 1]
        if stk is not None or yoy is not None:
            out[m_end] = {
                "tsf_stock_t_cny": round(stk, 3) if stk is not None else None,
                "tsf_stock_yoy_pct": round(yoy, 2) if yoy is not None else None,
            }
    if not out:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(out, orient="index").sort_index()
    df.index.name = "date"
    return df


def parse_tsf_flow_htm(html: str) -> pd.DataFrame:
    """解析社会融资规模增量统计表 .htm（单位：亿元人民币）。"""
    rows = _table_rows(html)
    out: dict[str, dict[str, float | None]] = {}
    for row in rows:
        if len(row) < 9:
            continue
        m_end = _month_end(row[0])
        if m_end is None:
            continue
        vals = [_to_float(c) for c in row[1:10]]
        if vals[0] is None:
            continue
        entrusted = vals[3] or 0.0
        trust = vals[4] or 0.0
        bankers = vals[5] or 0.0
        out[m_end] = {
            "tsf_flow_100m_cny": round(vals[0], 2),
            "rmb_loan_flow_100m_cny": round(vals[1], 2) if vals[1] is not None else None,
            "shadow_credit_flow_100m_cny": round(entrusted + trust + bankers, 2),
            "corp_bond_flow_100m_cny": round(vals[6], 2) if vals[6] is not None else None,
            "gov_bond_flow_100m_cny": round(vals[7], 2) if vals[7] is not None else None,
            "equity_flow_100m_cny": round(vals[8], 2) if vals[8] is not None else None,
        }
    if not out:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(out, orient="index").sort_index()
    df.index.name = "date"
    return df


def parse_money_supply_htm(html: str) -> pd.DataFrame:
    """解析货币供应量 .htm（M2 / M1 / M0 余额，单位亿元人民币）。"""
    rows = _table_rows(html)
    months: list[str] = []
    series_map: dict[str, list[float | None]] = {}
    for row in rows:
        found = [_month_end(c) for c in row if _month_end(c)]
        if len(found) >= 3 and not months:
            months = [m for m in found if m]
            continue
        head = row[0]
        if "M2" in head and "m2_100m_cny" not in series_map:
            series_map["m2_100m_cny"] = [_to_float(c) for c in row[1:]]
        elif "M1" in head and "m1_100m_cny" not in series_map:
            series_map["m1_100m_cny"] = [_to_float(c) for c in row[1:]]
        elif "M0" in head and "m0_100m_cny" not in series_map:
            series_map["m0_100m_cny"] = [_to_float(c) for c in row[1:]]
    if not months or not series_map:
        return pd.DataFrame()
    out: dict[str, dict[str, float | None]] = {}
    for i, m_end in enumerate(months):
        bucket: dict[str, float | None] = {}
        for col, vals in series_map.items():
            if i < len(vals) and vals[i] is not None:
                bucket[col] = round(vals[i], 2)
        if bucket:
            out[m_end] = bucket
    if not out:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(out, orient="index").sort_index()
    df.index.name = "date"
    return df


def parse_credit_funds_htm(html: str) -> pd.DataFrame:
    """解析金融机构人民币信贷收支表 .htm（住户中长期贷款 + 企事业单位中长期贷款余额，亿元）。"""
    rows = _table_rows(html)
    months: list[str] = []
    section: str | None = None
    series_map: dict[str, list[float | None]] = {}
    for row in rows:
        found = [_month_end(c) for c in row if _month_end(c)]
        if len(found) >= 3 and not months:
            months = [m for m in found if m]
            continue
        head = row[0]
        if "住户贷款" in head:
            section = "household"
            continue
        if "企（事）业单位贷款" in head or "非金融企业及机关团体贷款" in head:
            section = "corp"
            continue
        if "非银行业金融机构贷款" in head or "境外贷款" in head:
            section = None
            continue
        if (
            "中长期贷款" in head
            and section == "household"
            and "household_mlt_loan_stock_100m_cny" not in series_map
        ):
            series_map["household_mlt_loan_stock_100m_cny"] = [_to_float(c) for c in row[1:]]
        elif (
            "中长期贷款" in head
            and section == "corp"
            and "corp_mlt_loan_stock_100m_cny" not in series_map
        ):
            series_map["corp_mlt_loan_stock_100m_cny"] = [_to_float(c) for c in row[1:]]
    if not months or not series_map:
        return pd.DataFrame()
    out: dict[str, dict[str, float | None]] = {}
    for i, m_end in enumerate(months):
        bucket: dict[str, float | None] = {}
        for col, vals in series_map.items():
            if i < len(vals) and vals[i] is not None:
                bucket[col] = round(vals[i], 2)
        if bucket:
            out[m_end] = bucket
    if not out:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(out, orient="index").sort_index()
    df.index.name = "date"
    return df


_QUARTER_MONTH = {
    "一季度": 3,
    "上半年": 6,
    "前三季度": 9,
}


def parse_report_yoy_html(html: str) -> dict[str, object] | None:
    """解析人民银行月度/季度/全年《金融统计数据报告》官方 M2 / M1 / 社融存量同比。"""
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", html_lib.unescape(text))

    year: int | None = None
    month: int | None = None
    m_mon = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月金融统计数据报告", text)
    m_qtr = re.search(r"(20\d{2})\s*年\s*(一季度|上半年|前三季度)\s*金融统计数据报告", text)
    m_yr = re.search(r"(20\d{2})\s*年\s*金融统计数据报告", text)
    if m_mon:
        year, month = int(m_mon.group(1)), int(m_mon.group(2))
    elif m_qtr:
        year, month = int(m_qtr.group(1)), _QUARTER_MONTH[m_qtr.group(2)]
    elif m_yr:
        year, month = int(m_yr.group(1)), 12
    else:
        return None
    m_end = pd.Period(f"{year}-{month:02d}", freq="M").end_time.strftime("%Y-%m-%d")

    out: dict[str, object] = {"date": m_end}
    m_m2 = re.search(
        r"广义货币\s*\(M2\)\s*余额\s*[\d.]+\s*万亿元\s*[,，]\s*同比增长\s*(-?[\d.]+)\s*%", text
    )
    if m_m2:
        out["m2_yoy_pct"] = round(float(m_m2.group(1)), 2)
    m_m1 = re.search(
        r"狭义货币\s*\(M1\)\s*余额\s*[\d.]+\s*万亿元\s*[,，]\s*同比(增长|下降)\s*([\d.]+)\s*%", text
    )
    if m_m1:
        val = float(m_m1.group(2))
        out["m1_yoy_pct"] = round(-val if m_m1.group(1) == "下降" else val, 2)
    m_tsf = re.search(
        r"社会融资规模存量为\s*([\d.]+)\s*万亿元\s*[,，]\s*同比增长\s*([\d.]+)\s*%", text
    )
    if m_tsf:
        out["tsf_stock_t_cny"] = round(float(m_tsf.group(1)), 3)
        out["tsf_stock_yoy_pct"] = round(float(m_tsf.group(2)), 2)
    return out if len(out) > 1 else None


def _discover_year_pages(session: requests.Session, max_years: int = 4) -> list[tuple[int, str]]:
    """从人民银行调查统计司总目录发现最近 max_years 年统计数据页。"""
    text = _get_text(session, PBC_STATS_INDEX)
    found: dict[int, str] = {}
    for m in re.finditer(r"""href=["']([^"']+)["'][^>]*>([^<]*)</a>""", text, flags=re.I):
        href, label = m.group(1), _clean_cell(m.group(2))
        ym = re.search(r"(20\d{2})\s*年统计数据", label)
        if ym:
            yr = int(ym.group(1))
            if yr not in found:
                found[yr] = urljoin(PBC_STATS_INDEX, href)
    return sorted(found.items(), reverse=True)[:max_years]


def _find_subpage(session: requests.Session, year_url: str, keyword: str) -> str | None:
    text = _get_text(session, year_url)
    for m in re.finditer(r"""href=["']([^"']+)["'][^>]*>([^<]*)</a>""", text, flags=re.I):
        if keyword in _clean_cell(m.group(2)):
            return urljoin(year_url, m.group(1))
    return None


def _find_htm_links(session: requests.Session, page_url: str) -> list[tuple[str, str]]:
    text = _get_text(session, page_url)
    pairs: list[tuple[str, str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text, flags=re.S | re.I):
        title = _clean_cell(tr)
        for href in re.findall(r"""href=["']([^"']+\.htm)["']""", tr, flags=re.I):
            pairs.append((title, urljoin(page_url, href)))
    return pairs


def _period_yoy(s: pd.Series, *, skip_year: int | None = None) -> pd.Series:
    """按自然月末对齐计算同比增速（避免闰年 2 月 28/29 日错位），可跳过口径修订过渡年。"""
    periods = pd.PeriodIndex(pd.to_datetime(s.index), freq="M")
    by_p = {p: float(v) for p, v in zip(periods, s.to_numpy()) if pd.notna(v)}
    vals: list[float | None] = []
    for p in periods:
        if skip_year is not None and p.year == skip_year:
            vals.append(None)
            continue
        cur = by_p.get(p)
        prev = by_p.get(p - 12)
        if cur is not None and prev is not None and prev != 0:
            vals.append(round((cur / prev - 1.0) * 100.0, 2))
        else:
            vals.append(None)
    return pd.Series(vals, index=s.index, dtype="float64")


def fetch_pbc_credit(max_years: int = 4) -> pd.DataFrame:
    """抓取人民银行多年度社融存量/增量、货币供应量、中长期贷款与官方报告同比。"""
    session = _session()
    years = _discover_year_pages(session, max_years=max_years)
    if not years:
        raise ValueError("未能从人民银行调查统计司发现年度统计数据入口")

    stock_parts: list[pd.DataFrame] = []
    flow_parts: list[pd.DataFrame] = []
    money_parts: list[pd.DataFrame] = []
    credit_parts: list[pd.DataFrame] = []

    for yr, yr_url in years:
        logger.info("抓取人民银行 %d 年统计表: %s", yr, yr_url)
        tsf_url = _find_subpage(session, yr_url, "社会融资规模")
        if tsf_url:
            for title, htm_url in _find_htm_links(session, tsf_url):
                if "增量统计表" in title and "地区" not in title:
                    part = parse_tsf_flow_htm(_get_text(session, htm_url))
                    if not part.empty:
                        flow_parts.append(part)
                elif "存量统计表" in title:
                    part = parse_tsf_stock_htm(_get_text(session, htm_url))
                    if not part.empty:
                        stock_parts.append(part)

        money_url = _find_subpage(session, yr_url, "货币统计概览")
        if money_url:
            for title, htm_url in _find_htm_links(session, money_url):
                if "货币供应量" in title:
                    part = parse_money_supply_htm(_get_text(session, htm_url))
                    if not part.empty:
                        money_parts.append(part)
                    break

        credit_url = _find_subpage(session, yr_url, "信贷收支统计")
        if credit_url:
            for title, htm_url in _find_htm_links(session, credit_url):
                if (
                    "金融机构人民币信贷收支表" in title
                    and "大型" not in title
                    and "中小型" not in title
                    and "外资" not in title
                    and "存款类" not in title
                ):
                    part = parse_credit_funds_htm(_get_text(session, htm_url))
                    if not part.empty:
                        credit_parts.append(part)
                    break

    def _concat(parts: list[pd.DataFrame]) -> pd.DataFrame:
        if not parts:
            return pd.DataFrame()
        c = pd.concat(parts).sort_index()
        return c[~c.index.duplicated(keep="last")]

    frames = [
        f
        for f in (
            _concat(stock_parts),
            _concat(flow_parts),
            _concat(money_parts),
            _concat(credit_parts),
        )
        if not f.empty
    ]
    if not frames:
        raise RuntimeError("未能解析出任何人民银行社融/货币统计表")
    df = frames[0]
    for other in frames[1:]:
        df = df.join(other, how="outer")
    df = df.sort_index()

    # M2 同口径按自然月末对齐算同比；M1 在 2025 年启用新口径，跳过 2025 余额比值，仅采信央行官方报告
    if "m2_100m_cny" in df.columns:
        df["m2_yoy_pct"] = _period_yoy(df["m2_100m_cny"])
    if "m1_100m_cny" in df.columns:
        df["m1_yoy_pct"] = _period_yoy(df["m1_100m_cny"], skip_year=2025)

    for stk_col, flow_col in (
        ("household_mlt_loan_stock_100m_cny", "household_mlt_loan_flow_100m_cny"),
        ("corp_mlt_loan_stock_100m_cny", "corp_mlt_loan_flow_100m_cny"),
    ):
        if stk_col in df.columns:
            df[flow_col] = df[stk_col].diff().round(2)

    # 从央行官方月度/季度/全年《金融统计数据报告》覆盖官方 M1/M2/社融同比（fast-fail 不吞异常）
    idx_html = _get_text(session, PBC_REPORT_INDEX)
    report_links = re.findall(
        r"""href=["']([^"']+index\.html)["'][^>]*>[^<]*金融统计数据报告[^<]*<""", idx_html
    )
    if not report_links:
        raise RuntimeError("人民银行金融统计数据报告目录未返回任何报告链接")
    for href in report_links[:24]:
        rec = parse_report_yoy_html(_get_text(session, urljoin(PBC_REPORT_INDEX, href)))
        if rec:
            obs = str(rec.pop("date"))
            for k, v in rec.items():
                df.loc[obs, k] = v

    df = df.sort_index()
    if {"m1_yoy_pct", "m2_yoy_pct"} <= set(df.columns):
        df["m1_m2_gap_pp"] = (df["m1_yoy_pct"] - df["m2_yoy_pct"]).round(2)
    df = df.reindex(columns=TSF_MONEY_COLUMNS)
    df.index.name = "date"
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description="人民银行社融、信贷结构与 M1/M2 月度统计")
    parser.add_argument("--years", type=int, default=4, help="回溯年份数（默认 4 年）")
    parser.add_argument("--backfill", action="store_true", help="全量覆盖输出")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    out_path = ROOT / "data" / "china" / "credit" / "tsf_money.csv"
    df = fetch_pbc_credit(max_years=args.years)
    if df.empty:
        raise RuntimeError("未能解析出任何人民银行社融/货币数据")
    upsert_timeseries(out_path, df, backfill=args.backfill, column_order=TSF_MONEY_COLUMNS)
    print(f"人民银行社融与货币 → {out_path}（{len(df)} 个月，{df.index[0]} → {df.index[-1]}）")


if __name__ == "__main__":
    main()
