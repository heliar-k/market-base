"""
Fetch SEC filings (original text) from EDGAR.

数据源: data.sec.gov / www.sec.gov（免费、无需认证；
UA 须为「机构名 + 联系邮箱」格式，否则 WAF 403）
输出: data/sec/{SYMBOL}/{FORM}_{filing_date}.txt.gz
  = 主文档（10-Q/10-K/20-F 正文，iXBRL HTML）去标签后的纯文本，gzip 压缩
  = 6-K 则存完整提交文本 {accession}.txt（6-K 主文档只是封面，正文全在附件里）
存储模式: 文档库（非时间序列），目标文件已存在即跳过 → 自然增量，无全量覆盖逻辑
默认回溯 2 年（10-K × 2 + 10-Q × 8），与 yfinance 三张表（financials_fetcher）深度匹配；
--years N 可加长。默认仅收录 10-K / 10-Q / 20-F 正本（跳过 /A 修正件；
20-F 是外国私人发行人（FPI，如 TSM）的年度报告，与 10-K 同级）。
6-K（FPI 季报/临时披露）噪音大，须配 --doc-pattern 按主文档名过滤，
如 TSM 季报+月度营收: --forms 6-K --doc-pattern "^(tsm-[0-9]{8}x6k|tsm-fs|tsm-revenue)"
注意: EDGAR 新架构文档直链必须用无破折号 accession（带破折号 404）。

用法:
  uv run python -m src.fetchers.sec_fetcher
  uv run python -m src.fetchers.sec_fetcher --symbols AAPL,MSFT
  uv run python -m src.fetchers.sec_fetcher --years 5
  uv run python -m src.fetchers.sec_fetcher --symbols TSM --forms 6-K
      --doc-pattern "..."
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import re
import threading
import time
from datetime import datetime
from html import unescape
from pathlib import Path

import requests

from ..config import ROOT, STOCKS

logger = logging.getLogger(__name__)

BASE = "https://www.sec.gov"
DATA_BASE = "https://data.sec.gov"
# SEC 要求自动化工具声明身份：UA 必须是「机构名 + 联系邮箱」，否则 WAF 403
HEADERS = {"User-Agent": "MarketBase Research marketbase@example.com"}
DELAY = 0.3  # 全局最小请求间隔（秒），≈3.3 req/s，SEC 限 10 req/s
# EDGAR 偶发 502/504 与限流 429：退避重试，避免单次抖动丢一天数据
RETRIES = 4
RETRY_STATUS = {429, 500, 502, 503, 504}
# 退避秒数：DNS 抖动与 Akamai 限流都持续几百毫秒到几秒，
# 用 DELAY*attempt（0.3/0.6s）重试跟立即重试没区别，2026-12-08 就这样丢过一整轮。
RETRY_BACKOFF = (1.0, 3.0, 8.0)
# (连接, 读取) 超时。Akamai 会静默断开空闲的 keep-alive 连接，客户端不知情
# 地往上写就卡到读超时；读取超时压到 20s，卡顿代价不至于放大。
TIMEOUTS = (10, 30)
# 并发上限：insider 要逐条拉几百份 filing，串行下每请求 ~2s 会拖到小时级。
# 限速交给全局节奏器（_pace），并发只用来掩盖 RTT。
WORKERS = 4

# 直连会话：忽略 .env 的 SOCKS5 代理（yfinance 用），与 fed_fetcher 一致。
# 每个线程一份：requests.Session 不是为并发共享设计的。
_SESSION = requests.Session()
_SESSION.trust_env = False
_SESSION.headers.update(HEADERS)

_local = threading.local()
_pace_lock = threading.Lock()
_last_call = 0.0


def _thread_session() -> requests.Session:
    """当前线程的会话；主线程直接用模块级 _SESSION（测试打猴子都打它）。"""
    if threading.current_thread() is threading.main_thread():
        return _SESSION
    sess = getattr(_local, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.trust_env = False
        sess.headers.update(HEADERS)
        _local.session = sess
    return sess


def _pace() -> None:
    """全局请求节奏：无论多少线程，整体不超 1/DELAY 次每秒。"""
    global _last_call
    with _pace_lock:
        wait = DELAY - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()


OUT_DIR = ROOT / "data" / "sec"
# 10-K/10-Q 为美国本土发行人，20-F 为外国发行人（FPI，如 TSM）年度报告
FORMS = ("10-K", "10-Q", "20-F")

# 全部公司 ticker→CIK 映射（~1.4MB，SEC 官方文件，每轮拉一次）
# 注意在 www 域，data 域无此文件
CIK_MAP_URL = f"{BASE}/files/company_tickers.json"
CIK_CACHE_PATH = ROOT / "data" / "cache" / "sec_company_tickers.json"

# 去标签（fed_fetcher 同款；iXBRL 内联标签直接剥离）
_TAG_RE = re.compile(r"<[^>]+>")
_SKIP_RE = re.compile(r"<script.*?</script>|<style.*?</style>", re.S)
# iXBRL 文档头部有命名空间/上下文定义块（无实际内容），剥离后再去标签
_IX_HEADER_RE = re.compile(r"<ix:header>.*?</ix:header>", re.S)
# 完整提交文本中的 SGML 元数据块/文档分隔标记
_SEC_HEADER_RE = re.compile(r"<SEC-HEADER>.*?</SEC-HEADER>", re.S)
_SEC_DOC_RE = re.compile(r"<SEC-DOCUMENT>[^\n]*\n", re.S)

# 6-K 主文档只是封面页（~18KB），正文在附件里 → 必须下完整提交文本
FULL_TEXT_FORMS = ("6-K",)


def _get(url: str) -> str | bytes:
    """EDGAR 请求：全局限速 + 5xx/429 与超时退避重试。

    Archives 端口偶发 502（实测每小时可能撞上一次），直接 raise_for_status
    会让整轮两个 fetcher 都丢一天的数据。另一类是读超时：SEC 的 Akamai 会
    静默关掉空闲的 keep-alive 连接，同一个池里的下一次请求就卡满超时。
    所以超时后必须丢弃旧连接再重试，否则重试还是打在同一条死连接上，
    单条 filing 会从 2s 放大到 90s（2026-12-08 实测进程 34 分钟一行未写）。

    并发安全：每个线程一份 Session，速率由 _pace() 全局控制。
    """
    sess = _thread_session()
    for attempt in range(1, RETRIES + 1):
        _pace()
        backoff = RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF)) - 1]
        try:
            r = sess.get(url, timeout=TIMEOUTS)
        except requests.Timeout:
            if attempt == RETRIES:
                raise
            logger.warning("EDGAR %s 超时，丢弃连接后第 %d 次重试", url, attempt)
            sess.close()  # 丢掉可能已失效的 keep-alive 连接
            sess = _thread_session()
            time.sleep(backoff)
            continue
        except requests.RequestException as e:
            if attempt == RETRIES:
                raise
            # 读取正文时超时会被 requests 包成 ConnectionError（而非 Timeout），
            # 那条连接已经作废，重试前一律丢弃重建
            logger.warning("EDGAR %s 请求失败（%s），第 %d 次重试", url, type(e).__name__, attempt)
            sess.close()
            sess = _thread_session()
            time.sleep(backoff)
            continue
        if r.status_code in RETRY_STATUS and attempt < RETRIES:
            logger.warning("EDGAR %s → %s，第 %d 次重试", url, r.status_code, attempt)
            time.sleep(backoff)
            continue
        r.raise_for_status()
        return r.content
    raise RuntimeError(f"EDGAR 重试 {RETRIES} 次仍失败：{url}")


def _normalize_ticker(ticker: str) -> str:
    """去符号统一 ticker：BRK.B / BRK-B / brk.b → BRKB。"""
    return "".join(ch for ch in ticker.upper() if ch.isalnum())


def fetch_cik_map(max_age_days: int = 7) -> dict[str, str]:
    """公司官方 ticker → CIK（str）。无匹配的符号（韩股/部分 ETF）不在映射里。

    1.4MB 的官方文件，每日跑一遍纯属浪费，而且大文件在慢线上容易读到一半超时。
    缓存 7 天；新上市/改名的标的晚一周才认到，对本库的使用场景无影响。
    """
    cache = CIK_CACHE_PATH
    if cache.exists():
        age = time.time() - cache.stat().st_mtime
        if age < max_age_days * 86400:
            data = json.loads(cache.read_bytes())
            return {_normalize_ticker(t): str(c) for t, c in data.items()}
    raw = _get(CIK_MAP_URL)
    parsed = json.loads(raw)
    mapping = {_normalize_ticker(v["ticker"]): str(v["cik_str"]) for v in parsed.values()}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(mapping), encoding="utf-8")
    return mapping


def _filing_url(cik: str, accession: str, primary_doc: str) -> str:
    """主文档 HTML 直链（EDGAR 新架构要求无破折号 accession，否则 404）。"""
    url = f"{BASE}/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{primary_doc}"
    return url


def _extract_text(html: str) -> str:
    """去 ix:header / script / style / 标签 → 纯文本。"""
    body = _IX_HEADER_RE.sub("", html)
    body = _SKIP_RE.sub("", body)
    text = unescape(_TAG_RE.sub(" ", body))
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def _full_text_url(cik: str, accession: str) -> str:
    """完整提交文本（封面+全部附件合并）。目录无破折号、文件名带破折号。"""
    nodash = accession.replace("-", "")
    return f"{BASE}/Archives/edgar/data/{cik}/{nodash}/{accession}.txt"


def recent_filings(
    cik: str,
    years: int,
    forms: tuple[str, ...] | None = None,
    doc_pattern: str | None = None,
) -> list[tuple[str, str, str]]:
    """该 CIK 近 N 年的 (form, filing_date, url) 列表，按日期升序。

    forms=None 用默认 FORMS；跳过 /A 修正件；primaryDocument 非 HTML 跳过；
    doc_pattern 为正则，匹配主文档名（6-K 噪音过滤用）。
    """
    forms = forms or FORMS
    pat = re.compile(doc_pattern) if doc_pattern else None
    raw = _get(f"{DATA_BASE}/submissions/CIK{cik:0>10}.json")
    recent = json.loads(raw)["filings"]["recent"]
    cutoff = datetime.now().timestamp() - years * 365.25 * 86400

    items = []
    for acc, fdate, form, doc in zip(
        recent["accessionNumber"],
        recent["filingDate"],
        recent["form"],
        recent["primaryDocument"],
        strict=True,
    ):
        if form not in forms:  # 排除 10-K/A、10-Q/A 等修正件
            continue
        if not doc.lower().endswith((".htm", ".html")):
            logger.debug("跳过非 HTML 主文档 %s %s", cik, doc)
            continue
        if pat and not pat.search(doc):
            continue
        if datetime.strptime(fdate, "%Y-%m-%d").timestamp() < cutoff:
            continue
        if form in FULL_TEXT_FORMS:
            items.append((form, fdate, _full_text_url(cik, acc)))
        else:
            items.append((form, fdate, _filing_url(cik, acc, doc)))
    return sorted(items, key=lambda x: x[1])


def _download_filing(url: str, dest: Path) -> bool:
    """下载文档 → 提取纯文本 → gzip 落盘。返回是否成功。"""
    try:
        raw = _get(url)
    except Exception as e:  # noqa: BLE001 — 单条失败不阻断整体
        logger.warning("下载失败 %s: %s", url, e)
        return False
    # 完整提交文本：剥 SGML 元数据后仍含 <DOCUMENT> 标记 + 附件原始 HTML
    if url.endswith(".txt"):
        text = _SEC_HEADER_RE.sub("", raw.decode("utf-8", errors="replace"))
        text = _extract_text(text)
    else:
        text = _extract_text(raw.decode("utf-8", errors="replace"))
    if len(text) < 1000:
        logger.warning("文本过短 %s（%d 字符），跳过", url, len(text))
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(dest, "wt", encoding="utf-8") as f:
        f.write(text)
    return True


def fetch_sec(
    symbols: list[str] | None = None,
    years: int = 2,
    forms: tuple[str, ...] | None = None,
    doc_pattern: str | None = None,
) -> dict[str, tuple[int, int]]:
    """拉取指定股票的申报原文。symbols=None 时用配置全部股票。"""
    cik_map = fetch_cik_map()
    result: dict[str, tuple[int, int]] = {}
    for sc in STOCKS:
        ticker = sc.yf_ticker or sc.name
        if symbols and sc.name not in symbols and ticker not in symbols:
            continue
        cik = cik_map.get(_normalize_ticker(ticker))
        if not cik:
            logger.info("%s: EDGAR 无 CIK（非美股），跳过", sc.name)
            continue
        new = skipped = 0
        out_dir = OUT_DIR / sc.name
        for form, fdate, url in recent_filings(cik, years, forms, doc_pattern):
            if form in FULL_TEXT_FORMS:
                name = f"{form}_{fdate}_{url.rsplit('/', 1)[-1].split('.')[0]}.txt.gz"
            else:
                name = f"{form}_{fdate}.txt.gz"
            dest = out_dir / name
            if dest.exists():
                skipped += 1
                continue
            if _download_filing(url, dest):
                new += 1
        result[sc.name] = (new, skipped)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch SEC filings original text")
    parser.add_argument("--symbols", help="逗号分隔的股票列表（默认全部）")
    parser.add_argument("--years", type=int, default=2, help="回溯年数（默认 2）")
    parser.add_argument(
        "--forms",
        default=",".join(FORMS),
        help="表单（逗号分隔，默认 %(default)s；6-K 需配 --doc-pattern）",
    )
    parser.add_argument("--doc-pattern", help="主文档名正则过滤（如 TSM 季报/营收）")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    symbols = [s.strip() for s in args.symbols.split(",")] if args.symbols else None
    forms = tuple(f.strip() for f in args.forms.split(","))
    result = fetch_sec(symbols, args.years, forms, args.doc_pattern)
    total_new = total_skip = 0
    for name, (new, skipped) in result.items():
        logger.info("%s: 新增 %d，跳过 %d", name, new, skipped)
        total_new += new
        total_skip += skipped
    logger.info("合计: 新增 %d，跳过 %d", total_new, total_skip)


if __name__ == "__main__":
    main()
