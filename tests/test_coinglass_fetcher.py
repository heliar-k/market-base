"""Coinglass 全市场衍生品聚合 fetcher 单元测试。

样本取自 Cloudflare Browser Run 实际渲染出的 markdown（2026-11-22 抓取）：
导航栏一行链接 + OI 分布管道表（表头 / 分隔行 / All 合计行 / 交易所行）。
"""

import pytest
import requests

from src.fetchers import coinglass_fetcher
from src.fetchers.coinglass_fetcher import (
    _pct,
    _qty,
    _render_cf,
    parse_oi_table,
    parse_snapshot,
    parse_top,
    render_markdown,
)

# 真实导航栏行（四种链接在同一行）
_NAV = (
    "[24h Volume $135,203,236,834 -59.39%]"
    "(https://www.coinglass.com/pro/futures/FuturesVolume) "
    "[Open Interest $102,447,937,628 +1.12%]"
    "(https://www.coinglass.com/pro/futures/Cryptofutures) "
    "[24h Liquidation $394,896,766 -84.67%](https://www.coinglass.com/liquidations) "
    "[24h Long/Short 49.46%/50.54%](https://www.coinglass.com/LongShortRatio)\n"
)

# 真实表头 + 分隔行
_HEADER = (
    "| Ranking | Exchanges | OI(BTC) | OI | Rate | OI Change (1h) | OI Change (4h) | "
    "OI Change (24h) | OI/24h\\_Vol | Trade |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
)


def _row(
    rank: int | str,
    name: str,
    oi_btc: str,
    oi_usd: str,
    share: str,
    chg: tuple[str, str, str],
    nested_link: bool = False,
    extra_col: bool = False,
) -> str:
    """一行 OI 分布表。nested_link=True 用真实页面的 `[![X](img) X](url)` 形式。"""
    img = f"![{name}](https://cdn/u.png)"
    if nested_link:
        cell = f"[{img} {name}](https://www.coinglass.com/exchanges/{name})"
    else:
        cell = f"{img} {name}"
    cells_row = [str(rank), cell, f"{oi_btc} BTC", f"${oi_usd}", f"{share}%", *chg, "0.8124", ""]
    if extra_col:  # 页面多出一列 → 行宽与表头不一致
        cells_row.append("x")
    return "| " + " | ".join(cells_row) + " |\n"


_ALL = _row("", "All", "656.28K", "38.78B", "100", ("+0.04%", "+0.72%", "+1.48%"))
_SAMPLE = (
    _NAV
    + "\n"
    + _HEADER
    + _ALL
    + _row(1, "CME", "92.56K", "5.47B", "14.09", ("-0.07%", "-0.47%", "+1.42%"))
    + _row(
        2, "Binance", "135.68K", "8.01B", "20.66", ("+0.18%", "+0.78%", "-1.37%"), nested_link=True
    )
    + _row(3, "OKX", "44.69K", "2.64B", "6.8", ("-0.10%", "-0.07%", "-2.71%"), nested_link=True)
)


def test_units_kmb():
    assert _qty("125.95K") == 125950.0
    assert _qty("9.74B") == 9.74e9
    assert _qty("576.11M") == 576.11e6
    assert _qty("992.38") == 992.38  # 无单位（小交易所）
    assert _pct("17.56%") == 17.56
    assert _pct("+2.01%") == 2.01
    assert _pct("-66.36%") == -66.36


def test_parse_top():
    out = parse_top(_SAMPLE)
    assert out["all_open_interest_usd"] == 102_447_937_628
    assert out["liq24h_usd"] == 394_896_766
    assert out["liq24h_chg_pct"] == -84.67
    assert out["ls_ratio"] == {"long_pct": 49.46, "short_pct": 50.54}


def test_parse_oi_table():
    out = parse_oi_table(_SAMPLE)
    # All 合计行 → BTC OI（BTC 等价 + USD）
    assert out["btc_oi_btc"] == 656_280.0
    assert out["btc_oi_usd"] == 38.78e9
    # 裸图片与嵌套链接两种单元格都能取到名字，页面顺序保持
    assert [e["name"] for e in out["exchanges"]] == ["CME", "Binance", "OKX"]
    cme = out["exchanges"][0]
    assert cme["oi_btc"] == 92_560.0
    assert cme["oi_usd"] == 5.47e9
    assert cme["share_pct"] == 14.09
    assert cme["chg_1d_pct"] == 1.42
    assert out["exchanges"][1]["chg_1d_pct"] == -1.37


def test_missing_table_warns_but_does_not_raise(caplog):
    """没有表（拦截页/改版）→ 不出表字段，只告警，严格性交给 parse_snapshot。"""
    import logging

    caplog.set_level(logging.WARNING, logger="src.fetchers.coinglass_fetcher")
    assert parse_top("no nav here") == {}
    assert parse_oi_table("## Exchange BTC Open Interest (USD)\nempty") == {}
    assert "未找到 OI 分布表" in caplog.text


def test_header_missing_column_returns_empty(caplog):
    """表头缺 OI Change (24h) 列 → 不出表，告警（按名称定位列，不按下标猜）。"""
    import logging

    caplog.set_level(logging.WARNING, logger="src.fetchers.coinglass_fetcher")
    header = (
        "| Ranking | Exchanges | OI(BTC) | OI | Rate | OI Change (1h) |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
    )
    cme = _row(1, "CME", "92.56K", "5.47B", "14.09", ("-0.07%", "-0.47%", "+1.42%"))
    out = parse_oi_table(header + cme)
    assert out == {}
    assert "缺列" in caplog.text


def test_eight_good_rows_no_warning(caplog):
    """8 行好数据 → 零告警（负断言，防正常页面误报）。"""
    import logging

    caplog.set_level(logging.WARNING, logger="src.fetchers.coinglass_fetcher")
    rows = "".join(
        _row(i, f"Ex{i}", "10.0K", "1.0B", "2.50", ("+0.10%", "+0.20%", "+0.30%"))
        for i in range(1, 9)
    )
    out = parse_oi_table(_HEADER + rows)
    assert [e["name"] for e in out["exchanges"]] == [f"Ex{i}" for i in range(1, 9)]
    assert "Coinglass" not in caplog.text


def test_na_in_24h_column_counted_as_drifted(caplog):
    """24h 格不是百分比（N/A）→ 弃行并告警，不错标成 0。"""
    import logging

    caplog.set_level(logging.WARNING, logger="src.fetchers.coinglass_fetcher")
    rows = _row(1, "OKX", "44.69K", "2.64B", "6.8", ("-0.10%", "-0.07%", "N/A")) + _row(
        2, "CME", "92.56K", "5.47B", "14.09", ("-0.07%", "-0.47%", "+1.42%")
    )
    out = parse_oi_table(_HEADER + rows)
    assert [e["name"] for e in out["exchanges"]] == ["CME"]
    assert "1 行变化列缺失/异常" in caplog.text


def test_extra_column_row_counted_as_drifted(caplog):
    """行宽与表头不一致（页面加了一列）→ 弃行并告警，不按错位下标取值。"""
    import logging

    caplog.set_level(logging.WARNING, logger="src.fetchers.coinglass_fetcher")
    good = _row(1, "CME", "92.56K", "5.47B", "14.09", ("-0.07%", "-0.47%", "+1.42%"))
    wide = _row(
        2, "Binance", "135.68K", "8.01B", "20.66", ("+0.18%", "+0.78%", "-1.37%"), extra_col=True
    )
    out = parse_oi_table(_HEADER + good + wide)
    assert [e["name"] for e in out["exchanges"]] == ["CME"]
    assert "1 行变化列缺失/异常" in caplog.text


def _full_sample(n: int = 8) -> str:
    """导航 + All 行 + n 家交易所行（parse_snapshot 要求 8 家齐才算渲染完整）。"""
    rows = "".join(
        _row(i, f"Ex{i}", "10.0K", "1.00B", "2.50", ("+0.10%", "+0.20%", "+0.30%"))
        for i in range(1, n + 1)
    )
    return _NAV + "\n" + _HEADER + _ALL + rows


def test_parse_snapshot_complete():
    """导航、All 行、8 家交易所都在 → 快照字段齐。"""
    snap = parse_snapshot(_full_sample())
    assert snap["all_open_interest_usd"] == 102_447_937_628
    assert snap["btc_oi_usd"] == 38_780_000_000.0
    assert len(snap["exchanges"]) == 8


def test_parse_snapshot_degenerate_raises():
    """仅拿到占位页（cookie 提示）时直接报错，不写 75 字节空快照。"""
    with pytest.raises(RuntimeError, match="渲染不全"):
        parse_snapshot("We use essential cookies to make our site work.")


def test_parse_snapshot_few_exchanges_raises():
    """交易所行不足 8 家 → 报错（页面改版或半渲染）。"""
    with pytest.raises(RuntimeError, match="仅 3 家"):
        parse_snapshot(_SAMPLE)


def test_render_cf_needs_credentials(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_BROWSER_TOKEN", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    with pytest.raises(RuntimeError, match="缺 CLOUDFLARE_BROWSER_TOKEN"):
        _render_cf("https://example.com", 60)


def test_render_markdown_unwraps_result(monkeypatch):
    seen = {}

    class _Resp:
        def json(self):
            return {"success": True, "result": "# markdown"}

        def raise_for_status(self):
            pass

    def fake_post(url, **kw):
        seen["url"] = url
        seen.update(kw)
        return _Resp()

    monkeypatch.setenv("CLOUDFLARE_BROWSER_TOKEN", "tok")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
    monkeypatch.setattr(requests, "post", fake_post)
    assert render_markdown("https://example.com") == "# markdown"
    assert seen["url"].endswith("/accounts/acct-1/browser-run/markdown")
    assert seen["json"]["url"] == "https://example.com"
    assert seen["headers"]["Authorization"] == "Bearer tok"


def test_render_markdown_raises_on_cf_api_error(monkeypatch):
    class _Resp:
        def json(self):
            return {"success": False, "errors": [{"message": "quota exceeded"}]}

        def raise_for_status(self):
            pass

    monkeypatch.setenv("CLOUDFLARE_BROWSER_TOKEN", "tok")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
    monkeypatch.setattr(requests, "post", lambda url, **kw: _Resp())
    with pytest.raises(RuntimeError, match="渲染失败"):
        _render_cf("https://example.com", 60)


def test_render_markdown_falls_back_to_firecrawl(monkeypatch, caplog):
    """CF 挂（没凭据）→ 切 Firecrawl，并留下日志说明走了哪条。"""
    import logging

    caplog.set_level(logging.WARNING, logger="src.fetchers.coinglass_fetcher")

    class _Resp:
        def json(self):
            return {"success": True, "data": {"markdown": "# fc markdown"}}

        def raise_for_status(self):
            pass

    seen = {}

    def fake_post(url, **kw):
        seen["url"] = url
        seen.update(kw)
        return _Resp()

    monkeypatch.delenv("CLOUDFLARE_BROWSER_TOKEN", raising=False)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-key")
    monkeypatch.setattr(requests, "post", fake_post)
    assert render_markdown("https://example.com") == "# fc markdown"
    assert seen["url"] == "https://api.firecrawl.dev/v2/scrape"
    assert seen["headers"]["Authorization"] == "Bearer fc-key"
    # 页头三个全局值在导航栏，不能被 onlyMainContent 砍掉；也不能吃 2 天缓存
    assert seen["json"]["onlyMainContent"] is False
    assert seen["json"]["maxAge"] == 0
    assert "Firecrawl 兜底" in caplog.text


def test_render_markdown_raises_when_both_fail(monkeypatch):
    """两家都没配 → 报 Firecrawl 的错误（最后一道）。"""
    monkeypatch.delenv("CLOUDFLARE_BROWSER_TOKEN", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="缺 FIRECRAWL_API_KEY"):
        render_markdown("https://example.com")


def test_normalize_firecrawl_layout():
    """Firecrawl 的 `\\` 硬换行与 `\\<br>` 分隔不能影响取值。"""
    md = (
        "[24h Volume\\\n\\\n$135,203,236,834\\\n\\\n-59.39%](https://u) "
        "[Open Interest\\\n\\\n$102,447,937,628\\\n\\\n+1.12%](https://u) "
        "[24h Liquidation\\\n\\\n$394,896,766\\\n\\\n-84.67%](https://u) "
        "[24h Long/Short \\\n\\\n49.46%/50.54%](https://u)\n"
    )
    top = parse_top(md)
    assert top["all_open_interest_usd"] == 102_447_937_628
    assert top["liq24h_usd"] == 394_896_766
    assert top["ls_ratio"] == {"long_pct": 49.46, "short_pct": 50.54}
    row = (
        "| 1 | [![Binance](u.png)\\<br>\\<br>Binance](https://u) | 92.56K BTC | $5.47B | "
        "14.09% | -0.07% | -0.47% | +1.42% | 0.8 | |\n"
    )
    out = parse_oi_table(_HEADER + row)
    assert [e["name"] for e in out["exchanges"]] == ["Binance"]


def test_normalize_real_firecrawl_double_backslash():
    """Firecrawl 实际输出是每行两个反斜杠（硬换行），行内是 `\\<br>`。"""
    bs = chr(92)
    md = f"[Open Interest{bs * 2}\n{bs * 2}\n$102,447,937,628{bs * 2}\n{bs * 2}\n+1.12%](https://u)"
    assert parse_top(md)["all_open_interest_usd"] == 102_447_937_628
    row = (
        f"| 1 | [![Binance](u.png){bs}<br>{bs}<br>Binance](https://u) | 92.56K BTC | $5.47B | "
        "14.09% | -0.07% | -0.47% | +1.42% | 0.8 | |\n"
    )
    out = parse_oi_table(_HEADER + row)
    assert [e["name"] for e in out["exchanges"]] == ["Binance"]


def test_fetch_snapshot_falls_back_when_cf_render_incomplete(monkeypatch, caplog):
    """Browser Run 渲染成功但页面没加载全（2 万字符骨架）时必须换 Firecrawl 再解析。

    真实事故：CI 上 Browser Run 回 22006 字符、缺 page 头三个字段与交易所表，
    render_markdown 只兜「渲染抛错」，于是当天快照整张丢掉。
    """
    import logging

    caplog.set_level(logging.WARNING, logger="src.fetchers.coinglass_fetcher")

    calls = {"cf": 0, "fc": 0}

    def fake_cf(url, timeout):
        calls["cf"] += 1
        return "We use essential cookies to make our site work."  # 骨架页，缺必需字段

    def fake_fc(url, timeout):
        calls["fc"] += 1
        return _full_sample()

    monkeypatch.setattr(coinglass_fetcher, "_render_cf", fake_cf)
    monkeypatch.setattr(coinglass_fetcher, "_render_firecrawl", fake_fc)

    snap = coinglass_fetcher.fetch_snapshot()
    assert calls == {"cf": 1, "fc": 1}
    assert "btc_oi_btc" in snap and len(snap["exchanges"]) >= 8
    assert any("不完整" in r.message for r in caplog.records)


def test_fetch_snapshot_skips_firecrawl_when_cf_complete(monkeypatch):
    calls = {"fc": 0}

    monkeypatch.setattr(coinglass_fetcher, "_render_cf", lambda url, timeout: _full_sample())

    def fake_fc(url, timeout):
        calls["fc"] += 1
        raise AssertionError("主通道完整时不应走 Firecrawl（按次计费）")

    monkeypatch.setattr(coinglass_fetcher, "_render_firecrawl", fake_fc)
    snap = coinglass_fetcher.fetch_snapshot()
    assert snap["btc_oi_btc"] > 0
    assert calls["fc"] == 0


# ── 2026-12 改版：表头改名、总额行换词、序号与名称同格、份额被斜体包裹 ──
_REVAMPED = (
    "[Open Interest $91,796,927,877 -1.00%](https://x) "
    "[24h Liquidation $474,883,708 -14.38%](https://y) "
    "[24h Long/Short 49.75%/50.25%](https://z)\n\n"
    "| Exchange | OI (BTC) | OI (USD) | Share | OI (Coins) 5m | OI (Coins) 1h | "
    "OI (Coins) 4h | OI (Coins) 24h | Vol / OI 24h | OI / Market Cap |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
    "| **Total** | 768.21K BTC | $36.20B | _100.00%_ | -0.10% | -0.72% | -1.70% "
    "| +0.07% | 2.39 | 3.82% |\n"
    "| 1![CME](https://cdn/u.png) **CME** Institutional | 97.48K BTC | $4.62B | _12.76%_ "
    "| 0.00% | 0.00% | 0.00% | +2.79% | 1.84 | 0.49% |\n"
    "| [2![Binance](https://cdn/u.png) **Binance**](https://e/Binance) | 160.29K BTC | $7.54B "
    "| _20.83%_ | -0.05% | -0.10% | -1.51% | -0.12% | 3.40 | 0.80% |\n"
    "| [3![OKX](https://cdn/u.png) **OKX**](https://e/OKX) | 47.64K BTC | $2.24B "
    "| _6.19%_ | -0.16% | -0.03% | -1.98% | +1.10% | 5.12 | 0.24% |\n"
)


def test_revamped_table_layout_parses():
    """改版后：Exchange/OI (BTC)/OI (USD)/Share + 24h 列，总额行是 Total。"""
    table = parse_oi_table(_REVAMPED)
    assert table["btc_oi_btc"] == 768210.0
    assert table["btc_oi_usd"] == 36.2e9
    assert [r["name"] for r in table["exchanges"]] == ["CME", "Binance", "OKX"]
    # 24h 列取的是「OI (Coins) 24h」，不是 5m/1h/4h
    assert table["exchanges"][0]["chg_1d_pct"] == 2.79
    # 份额被斜体下划线包着（_12.76%_）也要能解析
    assert table["exchanges"][0]["share_pct"] == 12.76
    assert table["exchanges"][1]["oi_usd"] == 7.54e9


def test_revamped_snapshot_complete():
    snap = parse_snapshot(_REVAMPED + _rows_for(5))
    assert snap["all_open_interest_usd"] == 91796927877
    assert len(snap["exchanges"]) == 8


def _rows_for(count: int) -> str:
    """补足到 8 家（parse_snapshot 要求 ≥8），用改版格式的行。"""
    out = []
    for i in range(count):
        out.append(
            f"| [{i + 4}![X{i}](https://cdn/u{i}.png) **X{i}**](https://e/X{i}) | 1.0K BTC "
            f"| $1.0B | _1.00%_ | 0.00% | 0.00% | 0.00% | +1.00% | 1.00 | 0.10% |\n"
        )
    return "".join(out)
