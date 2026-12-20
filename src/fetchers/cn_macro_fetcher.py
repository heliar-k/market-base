from __future__ import annotations

import argparse
import html as html_lib
import logging
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import pandas as pd

from ..config import ROOT
from ._io import upsert_timeseries
from .nbs_fetcher import (
    IndicatorSpec,
    SeriesSpec,
    _current_month,
    fetch_es_series,
)
from .nbs_fetcher import (
    _new_session as _new_nbs_api_session,
)
from .nbs_monthly_fetcher import (
    CACHE_PATH,
    DEFAULT_MONTHLY_START,
    INDEX_URL,
    _new_session,
    _table_rows,
    is_access_challenge,
    observation_end,
    parse_page_count,
)

logger = logging.getLogger(__name__)

PMI_COLUMNS = [
    "mfg_pmi",
    "mfg_production",
    "mfg_new_orders",
    "mfg_new_export_orders",
    "mfg_finished_inventory",
    "mfg_raw_material_price",
    "mfg_ex_factory_price",
    "non_mfg_pmi",
    "composite_pmi",
]

INDUSTRIAL_COLUMNS = [
    "industrial_va_yoy_pct",
    "industrial_va_ytd_yoy_pct",
    "high_tech_mfg_yoy_pct",
]

TRADE_COLUMNS = [
    "exports_b_usd",
    "exports_yoy_pct",
    "imports_b_usd",
    "imports_yoy_pct",
    "trade_balance_b_usd",
    "total_trade_yoy_pct",
]

# 新版数据发布库（data.stats.gov.cn）月度序列规格：2016-01 起全历史
_PMI_MFG_SPEC = SeriesSpec(
    cid="93ffbb1aa85740d3aa2618371508b606",
    indicators=(
        IndicatorSpec("a09aa989bdcf4cffa2021795722eb916", "mfg_pmi", "制造业采购经理指数 (%)", "%"),
        IndicatorSpec("6729aa00f9ed46d8b30c5d2312214b89", "mfg_production", "生产指数 (%)", "%"),
        IndicatorSpec("4151df33b53f4d02ae9f51fe402f1a50", "mfg_new_orders", "新订单指数 (%)", "%"),
        IndicatorSpec(
            "fb245388740743d0974af1b00cfd27bb", "mfg_new_export_orders", "新出口订单指数 (%)", "%"
        ),
        IndicatorSpec(
            "48ec2904ba8848cf9488fa99d3731525", "mfg_finished_inventory", "产成品库存指数 (%)", "%"
        ),
        IndicatorSpec(
            "f8d4068c475844bb9485f9363935119e",
            "mfg_raw_material_price",
            "主要原材料购进价格指数 (%)",
            "%",
        ),
        IndicatorSpec(
            "105a73cd48cc47d4a914ebccdedf24ec", "mfg_ex_factory_price", "出厂价格指数 (%)", "%"
        ),
    ),
)

_PMI_NON_MFG_SPEC = SeriesSpec(
    cid="7a64a6e25aec4a8e9dde044ecd9e2cce",
    indicators=(
        IndicatorSpec(
            "88a150208f6e4a1db8babe41ae700f66", "non_mfg_pmi", "非制造业商务活动指数 (%)", "%"
        ),
    ),
)

_PMI_COMPOSITE_SPEC = SeriesSpec(
    cid="455378e1c3264a32875768a35ba5de76",
    indicators=(
        IndicatorSpec(
            "55cdc89fa122446aa263912bdf14a540", "composite_pmi", "综合PMI产出指数 (%)", "%"
        ),
    ),
)

_INDUSTRIAL_SPEC = SeriesSpec(
    cid="3f2e14f0542348ed9fe02476eca3450b",
    indicators=(
        IndicatorSpec(
            "ef1b1765960d45a29b4d7c4ca91be916",
            "industrial_va_yoy_pct",
            "规上工业增加值同比增长 (%)",
            "%",
        ),
        IndicatorSpec(
            "21e7072e9f384209aedb56e69a18216e",
            "industrial_va_ytd_yoy_pct",
            "规上工业增加值累计增长 (%)",
            "%",
        ),
    ),
)

_TRADE_SPEC = SeriesSpec(
    cid="7e11b47c828d4e4e925f1c5a98305558",
    indicators=(
        IndicatorSpec(
            "9e38b39f55a7461ea195508c1bb7dbdc",
            "exports_b_usd",
            "出口总值当期值 (千美元)",
            "千美元",
        ),
        IndicatorSpec(
            "788f44b0f310403fbd308b77d6f83890",
            "exports_yoy_pct",
            "出口总值同比增长 (%)",
            "%",
        ),
        IndicatorSpec(
            "86a340fee806409ebdf4d0069bd23f29",
            "imports_b_usd",
            "进口总值当期值 (千美元)",
            "千美元",
        ),
        IndicatorSpec(
            "cc1ac699bc4f4cd7aa5c2b7a1e643259",
            "imports_yoy_pct",
            "进口总值同比增长 (%)",
            "%",
        ),
        IndicatorSpec(
            "0123bdd4e85348f28efc74685a4a40e5",
            "trade_balance_b_usd",
            "进出口差额当期值 (千美元)",
            "千美元",
        ),
        IndicatorSpec(
            "5143e29f77ee4d3489eaf46b901ba610",
            "total_trade_yoy_pct",
            "进出口总值同比增长 (%)",
            "%",
        ),
    ),
)

_TITLE_KINDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("pmi", ("Purchasing Managers",)),
    ("industrial", ("Industrial Production Operation",)),
    ("trade", ("National Economy",)),
)


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html_lib.unescape(txt).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", txt).strip()


def parse_macro_index(html: str, base_url: str = INDEX_URL) -> list[tuple[str, str, str]]:
    """提取 PMI / 工业增加值 / 国民经济运行（含外贸）发布稿链接。"""
    out: list[tuple[str, str, str]] = []
    for m in re.finditer(r"<a\b([^>]+)>", html, flags=re.I):
        attrs = m.group(1)
        m_href = re.search(r'href="([^"]+)"', attrs, flags=re.I)
        m_title = re.search(r'title="([^"]+)"', attrs, flags=re.I)
        if not m_href or not m_title:
            continue
        title = html_lib.unescape(m_title.group(1)).strip()
        for kind, prefixes in _TITLE_KINDS:
            if any(title.startswith(p) for p in prefixes):
                out.append((kind, title, urljoin(base_url, m_href.group(1))))
                break
    return out


def _first_match_float(text: str, patterns: tuple[str, ...]) -> float | None:
    for pat in patterns:
        m = re.search(pat, text, flags=re.I)
        if m:
            try:
                return round(float(m.group(1).replace(",", "")), 2)
            except ValueError:
                continue
    return None


def parse_pmi_release(title: str, html: str) -> dict[str, object] | None:
    """解析国家统计局英文 PMI 发布稿（制造业、关键分项、非制造业与综合 PMI）。"""
    obs = observation_end(title)
    text = _strip_html(html)
    mfg = _first_match_float(
        text,
        (
            r"purchasing managers['’]?\s*index\s*\(pmi\)\s*of\s*china['’]?s\s*"
            r"manufacturing\s*industry\s*(?:came\s*in\s*at|was|stood\s*at)\s*(\d+(?:\.\d+)?)\s*%",
            r"manufacturing\s*pmi\s*(?:came\s*in\s*at|was|stood\s*at)\s*(\d+(?:\.\d+)?)\s*%",
        ),
    )
    if mfg is None:
        return None
    # 分项优先从英文正文句子提取（表头结构在 2024–2026 略有微调，正文表述高度固定）
    non_mfg = _first_match_float(
        text,
        (
            r"non-manufacturing\s*business\s*activity\s*index\s*(?:came\s*in\s*at|was|stood\s*at)\s*(\d+(?:\.\d+)?)\s*%",
        ),
    )
    composite = _first_match_float(
        text,
        (
            r"composite\s*pmi\s*output\s*index\s*(?:came\s*in\s*at|was|stood\s*at)\s*(\d+(?:\.\d+)?)\s*%",
        ),
    )
    # 制造业部分截取到「II. Non-manufacturing」之前，避免与非制造业新订单混淆
    sec1_end = re.search(r"\bII\.\s*Non-manufacturing", text, flags=re.I)
    mfg_text = text[: sec1_end.start()] if sec1_end else text
    prod_pat = r"production\s*index\s*(?:came\s*in\s*at|was|stood\s*at)\s*(\d+(?:\.\d+)?)\s*%"
    ord_pat = r"new\s*order\s*index\s*(?:came\s*in\s*at|was|stood\s*at)\s*(\d+(?:\.\d+)?)\s*%"
    prod = _first_match_float(mfg_text, (prod_pat,))
    new_orders = _first_match_float(mfg_text, (ord_pat,))

    # 从 Table 2 补充新出口订单、产成品库存、主要原材料购进价格、出厂价格（取最新行即末行）
    rows = _table_rows(html)
    exp_orders = fin_inv = raw_px = ex_px = None
    for idx, row in enumerate(rows):
        header_join = " | ".join(row).lower()
        if "new export order" in header_join and "finished goods inventory" in header_join:
            col_map: dict[str, int] = {}
            for ci, cell in enumerate(row):
                cl = cell.lower()
                if "new export order" in cl:
                    col_map["exp"] = ci
                elif "finished goods inventory" in cl:
                    col_map["inv"] = ci
                elif "raw materials purchase price" in cl:
                    col_map["raw"] = ci
                elif "producer price" in cl or "ex-factory price" in cl:
                    col_map["ex"] = ci
            # 向后找最后一行含数值的行（表内按月从旧到新排列，末行即当月）
            data_row: list[str] | None = None
            for cand in rows[idx + 1 : idx + 20]:
                nums = [c for c in cand if re.fullmatch(r"\d+(?:\.\d+)?", c.strip())]
                if len(nums) >= 6:
                    data_row = cand
                elif data_row is not None:
                    break
            if data_row is not None:
                # 表格可能多一列月份标签导致索引右移 1
                offset = 1 if len(data_row) == len(row) + 1 else 0
                for key, ci in col_map.items():
                    pos = ci + offset
                    if 0 <= pos < len(data_row):
                        try:
                            v = round(float(data_row[pos]), 2)
                        except ValueError:
                            continue
                        if key == "exp":
                            exp_orders = v
                        elif key == "inv":
                            fin_inv = v
                        elif key == "raw":
                            raw_px = v
                        elif key == "ex":
                            ex_px = v
            break

    return {
        "date": obs,
        "mfg_pmi": mfg,
        "mfg_production": prod,
        "mfg_new_orders": new_orders,
        "mfg_new_export_orders": exp_orders,
        "mfg_finished_inventory": fin_inv,
        "mfg_raw_material_price": raw_px,
        "mfg_ex_factory_price": ex_px,
        "non_mfg_pmi": non_mfg,
        "composite_pmi": composite,
    }


def parse_industrial_release(title: str, html: str) -> dict[str, object] | None:
    """解析规模以上工业增加值月度发布稿表格。"""
    obs = observation_end(title)
    rows = _table_rows(html)
    va_yoy = va_ytd = ht_yoy = None
    for row in rows:
        if not row:
            continue
        label = row[0].lower()
        nums: list[float] = []
        for cell in row[1:]:
            c = cell.replace(",", "").replace(" ", "").replace("−", "-").replace("–", "-")
            if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", c):
                nums.append(float(c))
        if not nums:
            continue
        if "value added of industrial enterprises above the designated size" in label:
            if len(nums) >= 2:
                va_yoy, va_ytd = round(nums[0], 2), round(nums[1], 2)
            else:
                va_ytd = round(nums[0], 2)
        elif "high-technology manufacturing" in label or "high-tech manufacturing" in label:
            ht_yoy = round(nums[0], 2)
    if va_yoy is None and va_ytd is None:
        return None
    return {
        "date": obs,
        "industrial_va_yoy_pct": va_yoy,
        "industrial_va_ytd_yoy_pct": va_ytd,
        "high_tech_mfg_yoy_pct": ht_yoy,
    }


def _signed_pct(direction: str, num_str: str) -> float:
    val = round(float(num_str), 2)
    neg = {"down", "decrease", "decreased", "fell", "drop", "dropped"}
    return -val if direction.lower() in neg else val


def parse_trade_from_economy_release(title: str, html: str) -> dict[str, object] | None:
    """从国家统计局月度《National Economy ...》发布稿提取单月货物进出口总值、增速与顺差。"""
    text = _strip_html(html)
    m_sec = re.search(
        r"Imports\s+and\s+Exports\s+of\s+Goods(.*?)(?:\b[6-9]\.\s|\b10\.\s|$)", text, flags=re.I
    )
    if not m_sec:
        return None
    sec = m_sec.group(1)

    m_mon = re.search(
        r"In\s+(January|February|March|April|May|June|July|August|September|October|November|December),\s*"
        r"the\s+total\s+value\s+of\s+imports\s+and\s+exports(?:\s+of\s+goods)?\s+was\s+([\d,.]+)\s+billion\s+yuan,\s*"
        r"(?:an\s+(increase|decrease)\s+of|((?:up|down))\s+by)\s+([\d.]+)\s*(?:percent|%)\s+year\s+on\s+year.*?"
        r"exports\s+was\s+([\d,.]+)\s+billion\s+yuan,\s*(up|down)\s+by\s+([\d.]+)\s*(?:percent|%).*?"
        r"imports\s+was\s+([\d,.]+)\s+billion\s+yuan,\s*(up|down)\s+by\s+([\d.]+)\s*(?:percent|%)",
        sec,
        flags=re.I,
    )
    if not m_mon:
        return None
    month_name = m_mon.group(1)
    # 优先从正文发文日期推断单月所属年份（1 月发布 12 月数据时减 1 年）
    m_pub = re.search(
        r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December),?\s+(20\d{2})\b",
        text,
        flags=re.I,
    )
    m_yr = re.search(r"\b(20\d{2})\b", title)
    if m_pub:
        pub_year = int(m_pub.group(3))
        pub_month_name = m_pub.group(2).lower()
        is_prev_dec = pub_month_name == "january" and month_name.lower() == "december"
        target_year = pub_year - 1 if is_prev_dec else pub_year
    elif m_yr:
        target_year = int(m_yr.group(1))
    else:
        return None
    obs = observation_end(f"{month_name} {target_year}")

    total_dir = m_mon.group(3) or m_mon.group(4)
    total_yoy = _signed_pct(total_dir, m_mon.group(5))
    exp_b = round(float(m_mon.group(6).replace(",", "")), 2)
    exp_yoy = _signed_pct(m_mon.group(7), m_mon.group(8))
    imp_b = round(float(m_mon.group(9).replace(",", "")), 2)
    imp_yoy = _signed_pct(m_mon.group(10), m_mon.group(11))
    return {
        "date": obs,
        "exports_b_cny": exp_b,
        "exports_yoy_pct": exp_yoy,
        "imports_b_cny": imp_b,
        "imports_yoy_pct": imp_yoy,
        "trade_balance_b_cny": round(exp_b - imp_b, 2),
        "total_trade_yoy_pct": total_yoy,
    }


def _to_frame(records: list[dict[str, object]], columns: list[str]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame(columns=columns)
    by_date: dict[pd.Timestamp, dict[str, object]] = {}
    for rec in records:
        dt = pd.Timestamp(rec["date"])
        row = by_date.setdefault(dt, {})
        for k, v in rec.items():
            if k != "date" and v is not None:
                row[k] = v
    df = pd.DataFrame.from_dict(by_date, orient="index").sort_index()
    df.index = pd.DatetimeIndex(df.index, name="date")
    return df.reindex(columns=columns)


def fetch_cn_macro(
    cache_dir: Path | None = CACHE_PATH,
    max_pages: int = 34,
    delay: float = 0.5,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """遍历国家统计局英文发布索引，返回 (pmi_df, industrial_df, trade_df)。"""
    session = _new_session()
    last_started = 0.0

    def get(url: str, cache: bool = True, max_age: float | None = None) -> str:
        nonlocal last_started
        cache_file = cache_dir / Path(urlparse(url).path).name if cache_dir and cache else None
        if cache_file is not None and cache_file.exists():
            age = time.time() - cache_file.stat().st_mtime
            if max_age is None or age <= max_age:
                return cache_file.read_text(encoding="utf-8")
        wait = delay - (time.monotonic() - last_started)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            last_started = time.monotonic()
            resp = session.get(url, timeout=35)
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                time.sleep(2**attempt)
                continue
            resp.raise_for_status()
            text = resp.content.decode("utf-8", errors="replace")
            if is_access_challenge(text):
                if attempt < 2:
                    time.sleep(5 * 2**attempt)
                    continue
                raise RuntimeError(f"NBS 页面返回 JavaScript 访问验证: {url}")
            if cache_file is not None:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(text, encoding="utf-8")
            return text
        raise RuntimeError(f"NBS 请求失败: {url}")

    first_html = get(INDEX_URL, cache=True, max_age=3600)
    page_count = min(parse_page_count(first_html), max_pages)
    refs = parse_macro_index(first_html, base_url=INDEX_URL)
    for page in range(1, page_count):
        url = urljoin(INDEX_URL, f"index_{page}.html")
        html = get(url, cache=True, max_age=3600)
        refs.extend(parse_macro_index(html, base_url=url))

    seen: set[str] = set()
    pmi_recs: list[dict[str, object]] = []
    ind_recs: list[dict[str, object]] = []
    trade_recs: list[dict[str, object]] = []
    for kind, title, url in refs:
        if url in seen:
            continue
        seen.add(url)
        art = get(url, cache=True)
        if kind == "pmi":
            rec = parse_pmi_release(title, art)
            if rec:
                pmi_recs.append(rec)
        elif kind == "industrial":
            rec = parse_industrial_release(title, art)
            if rec:
                ind_recs.append(rec)
        elif kind == "trade":
            rec = parse_trade_from_economy_release(title, art)
            if rec:
                trade_recs.append(rec)

    pmi_df = _to_frame(pmi_recs, PMI_COLUMNS)
    ind_df = _to_frame(ind_recs, INDUSTRIAL_COLUMNS)
    trade_df = _to_frame(trade_recs, TRADE_COLUMNS)
    if pmi_df.empty or ind_df.empty or trade_df.empty:
        raise RuntimeError(
            f"NBS 宏观抓取结果不完整: "
            f"pmi={len(pmi_df)}, industrial={len(ind_df)}, trade={len(trade_df)}"
        )
    return pmi_df, ind_df, trade_df


def fetch_cn_macro_api(
    start: str = DEFAULT_MONTHLY_START,
    end: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """从国家统计局新版数据发布库拉取 2016 年起 PMI、规上工业增加值与海关美元口径外贸全量历史。"""
    end = end or _current_month()
    session = _new_nbs_api_session()
    session.headers["Referer"] = (
        "https://data.stats.gov.cn/dg/website/page.html#/pc/national/monthData"
    )

    pmi_mfg = fetch_es_series(session, _PMI_MFG_SPEC, start, end)
    pmi_non = fetch_es_series(session, _PMI_NON_MFG_SPEC, start, end)
    pmi_comp = fetch_es_series(session, _PMI_COMPOSITE_SPEC, start, end)
    pmi_df = pmi_mfg.join(pmi_non, how="outer").join(pmi_comp, how="outer").sort_index()
    pmi_df.index = pd.DatetimeIndex(pmi_df.index, name="date")
    pmi_df = pmi_df.reindex(columns=PMI_COLUMNS)

    ind_df = fetch_es_series(session, _INDUSTRIAL_SPEC, start, end).sort_index()
    ind_df.index = pd.DatetimeIndex(ind_df.index, name="date")
    ind_df = ind_df.reindex(columns=INDUSTRIAL_COLUMNS)

    trade_df = fetch_es_series(session, _TRADE_SPEC, start, end).sort_index()
    # 千美元转十亿美元（1 billion USD = 1e6 thousand USD）
    for col in ("exports_b_usd", "imports_b_usd", "trade_balance_b_usd"):
        if col in trade_df.columns:
            trade_df[col] = (pd.to_numeric(trade_df[col], errors="coerce") / 1e6).round(2)
    trade_df.index = pd.DatetimeIndex(trade_df.index, name="date")
    trade_df = trade_df.reindex(columns=TRADE_COLUMNS)

    if pmi_df.empty or ind_df.empty or trade_df.empty:
        raise RuntimeError(
            f"NBS 宏观官方库结果不完整: "
            f"pmi={len(pmi_df)}, industrial={len(ind_df)}, trade={len(trade_df)}"
        )
    return pmi_df, ind_df, trade_df


def _fetch_high_tech_press(max_pages: int = 8, delay: float = 0.5) -> pd.Series:
    """从国家统计局英文工业发布稿补充近期高技术制造业当月同比。"""
    session = _new_session()
    last_started = 0.0

    def get(url: str) -> str:
        nonlocal last_started
        cache_file = CACHE_PATH / Path(urlparse(url).path).name
        if cache_file.exists():
            return cache_file.read_text(encoding="utf-8")
        wait = delay - (time.monotonic() - last_started)
        if wait > 0:
            time.sleep(wait)
        last_started = time.monotonic()
        resp = session.get(url, timeout=35)
        resp.raise_for_status()
        text = resp.content.decode("utf-8", errors="replace")
        if is_access_challenge(text):
            raise RuntimeError(f"NBS 页面返回 JavaScript 访问验证: {url}")
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(text, encoding="utf-8")
        return text

    first_html = get(INDEX_URL)
    page_count = min(parse_page_count(first_html), max_pages)
    refs = [r for r in parse_macro_index(first_html, base_url=INDEX_URL) if r[0] == "industrial"]
    for page in range(1, page_count):
        url = urljoin(INDEX_URL, f"index_{page}.html")
        refs.extend(r for r in parse_macro_index(get(url), base_url=url) if r[0] == "industrial")
    vals: dict[pd.Timestamp, float] = {}
    for _, title, url in refs:
        rec = parse_industrial_release(title, get(url))
        if rec and rec.get("high_tech_mfg_yoy_pct") is not None:
            vals[pd.Timestamp(rec["date"])] = float(rec["high_tech_mfg_yoy_pct"])
    return pd.Series(vals, name="high_tech_mfg_yoy_pct").sort_index()


def main() -> None:
    parser = argparse.ArgumentParser(description="中国 PMI、规模以上工业增加值与货物外贸月度数据")
    parser.add_argument("--start", default=DEFAULT_MONTHLY_START, help="起始月份，格式 YYYYMMMM")
    parser.add_argument("--end", default=None, help="结束月份，格式 YYYYMMMM，默认当前月")
    parser.add_argument("--pages", type=int, default=8, help="补充高技术制造业同比的英文索引页数")
    parser.add_argument("--backfill", action="store_true", help="全量覆盖输出")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    pmi_df, ind_df, trade_df = fetch_cn_macro_api(start=args.start, end=args.end)
    ht = _fetch_high_tech_press(max_pages=args.pages)
    if not ht.empty:
        ind_df.loc[ht.index.intersection(ind_df.index), "high_tech_mfg_yoy_pct"] = ht.reindex(
            ind_df.index.intersection(ht.index)
        )
    out_dir = ROOT / "data" / "china" / "macro"

    for name, df, cols in (
        ("pmi", pmi_df, PMI_COLUMNS),
        ("industrial", ind_df, INDUSTRIAL_COLUMNS),
        ("trade", trade_df, TRADE_COLUMNS),
    ):
        path = out_dir / f"{name}.csv"
        upsert_timeseries(path, df, backfill=args.backfill, column_order=cols)
        print(f"NBS {name} → {path}（{len(df)} 期，{df.index[0].date()} → {df.index[-1].date()}）")


if __name__ == "__main__":
    main()
