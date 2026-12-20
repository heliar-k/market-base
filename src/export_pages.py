"""静态站点导出：预渲染 API 为 JSON，直落 frontend/public/api/（部署链，ADR-0003）。

用法：
    uv run python -m src.export_pages
    （JSON 落 frontend/public/api/，astro build 自动拷进 dist/，
     wrangler 部署 frontend/dist；工单 #12 删除了旧 site/ 全量链与
     PAGES_BASE/_PATH_PREFIXES 路径改写机制——CF 根路径部署后已空转，
     Astro base 接管子路径需求，PAGES_JSON_ONLY env 随之退役）

原理：
- 直接调用 src.server 的路由函数（与 HTTP 同一代码路径），结果 _sanitize 后写 JSON
- K 线导出近 3 年全量 + _d2/_d5 尾部小文件（前端预取价格只用尾部几行）
- diag 的 as_of 变体（光标回看）无法预渲染所有日期 → 前端已降级为固定取最新
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import pandas as pd

from src.config import FRED_SERIES, ROOT
from src.macro import categories_for, load_macro_categories
from src.server import (  # noqa: PLC2701 复用路由函数
    _RANGE_MONTHS,
    HTTPException,
    _sanitize,
    get_ai_cycle_overview,
    get_assets_prices,
    get_china_credit,
    get_china_equities,
    get_china_growth,
    get_china_inflation,
    get_china_liquidity,
    get_china_overview,
    get_china_rates,
    get_compute_overview,
    get_consensus,
    get_credit_cds,
    get_credit_euro,
    get_credit_overview,
    get_credit_stress,
    get_cross_asset,
    get_daily_brief,
    get_diag,
    get_fed_overview,
    get_fomc_calendar,
    get_freshness,
    get_geo_overview,
    get_home_lines,
    get_inflation_overview,
    get_kline,
    get_labor_overview,
    get_liquidity_overview,
    get_macro,
    get_macro_correlate,
    get_macro_presets,
    get_polymarket_history,
    get_rate_expectations,
    get_rate_expectations_history,
    get_rates_analysis,
    get_rates_auctions,
    get_rates_fed_funds,
    get_rates_real_rates,
    get_rates_yield_curve,
    get_symbols,
    get_tech_overview,
    get_treasury_overview,
    get_volatility_analysis,
)

# 工单 #11：JSON 直落 Astro public/（astro build 拷进 dist/）；工单 #12：旧
# site/ 全量链（复制前端 + PAGES_BASE 前缀注入）删除，本模块只剩 JSON 导出
SITE = ROOT / "frontend" / "public"
KLINE_YEARS = 3
CORRELATE_YEARS = 5  # 全指标合并文件体积大，截 5 年（10Y/30Y/All 按钮显示止于此处）

# 静态站 K 线只服务 frontend/public/js/tech-view.js 的 3 张图 + 叠加线：
# 保留 OHLCV 与图表实际读取的指标列（22 列）。完整 77 列里 SMC/ATR/OBV 等
# 是 TUI/分析层用的，前端不读。无扩展名文件默认被 Pages 当 octet-stream，
# 已由 frontend/public/_headers 声明 application/json 触发边缘压缩；
# 收窄后约 0.28MB（-80%），gzip 约 76KB。
KLINE_FIELDS = (
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "RSI",
    "MA5",
    "MA10",
    "MA20",
    "MA50",
    "MA60",
    "MA120",
    "MA200",
    "BB_upper",
    "BB_mid",
    "BB_lower",
    "MACD",
    "MACD_hist",
    "MACD_signal",
    "SUPERT",
    "SUPERT_dir",
)


def _compact_kline(records: list[dict]) -> list[dict]:
    """按图表白名单裁列，并把浮点小数收到 4 位（原始 pandas 浮点常有 15+ 位尾巴）。"""
    out: list[dict] = []
    for r in records:
        item: dict = {}
        for k in KLINE_FIELDS:
            v = r.get(k)
            item[k] = round(v, 4) if isinstance(v, float) else v
        out.append(item)
    return out


def _dump(rel: str, obj: object) -> None:
    """写 JSON（NaN → null），建父目录，打印体积。"""
    path = SITE / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(_sanitize(obj), ensure_ascii=False, separators=(",", ":"))
    path.write_text(payload, encoding="utf-8")
    size = len(payload.encode()) / 1024
    print(f"  {size:9.0f} KB  {rel}")


# 跳过清单：出口统一汇总，缺源不能只留在 stdout 里（部署照常 success，没人会翻日志）。
# 分两档，因为两者的处置不同：
#   _SKIPPED    HTTPException = 数据缺失（该页进空态）。预期内，告警但不阻断 ——
#               一个可选源没数据不该拦下整站更新。
#   _FAILED     其它异常 = 分析层崩了（代码 bug / 数据形状变了）。这不是「等数据」，
#               是坏了，必须让部署失败，否则线上静默换成空态或旧值。
_SKIPPED: list[str] = []
_FAILED: list[str] = []


def _safe(rel: str, fn: Callable[..., object], *args: object, **kwargs: object) -> None:
    """调用路由函数；数据缺失跳过并告警，其它异常记录待出口处判失败。"""
    try:
        _dump(rel, fn(*args, **kwargs))
    except HTTPException as e:
        _SKIPPED.append(f"{rel}: {e.detail}")
        print(f"  SKIP {rel}: {e.detail}")
    except Exception as e:  # 记下但不在此中断：让其余端点照常导出，出口处统一判
        _FAILED.append(f"{rel}: {type(e).__name__}: {e}")
        print(f"  SKIP {rel}: {type(e).__name__}: {e}")


def export_api() -> None:
    # 构建版本单源：侧栏底部展示（专题页 astro build 期读同一份文件，SPA 运行时 fetch）。
    # 放在导出入口最前：CI 里 GITHUB_SHA 由 Actions 自带，本地无则只显示时间。
    _dump(
        "api/build",
        {
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "sha": os.environ.get("GITHUB_SHA", "")[:7],
        },
    )
    symbols = get_symbols()
    _dump("api/symbols", symbols)
    # 页头时效标红（R.setAsOf 的第三段查这张表）：走 _safe，取数出问题时其余端点照常导出
    _safe("api/freshness", get_freshness)
    _safe("api/tech/overview", get_tech_overview)

    # K 线：近 3 年（导出侧按日期过滤，cutoff 之前的老数据不进静态包）；
    # days=2/5 变体取过滤后尾部（静态托管忽略 query，前端预取价格只用尾部几行）
    # CDL_* 62 列前端未使用，连同其余非图表列一起由 KLINE_FIELDS 收窄（1.4MB → ~0.28MB，gzip ~76KB）
    # 注意：不能用 get_kline 的 as_of 参数——那是「数据截至」语义（保留
    # cutoff 之前），传「今天-3年」会把近 3 年全部切丢（2026-09 曾因此
    # 导出成 2016→2023-09-07 的数据，静态站 SPX 停在 4451.14）
    cutoff = (date.today() - timedelta(days=365 * KLINE_YEARS)).isoformat()
    for s in symbols:
        # 直接函数调用（非 HTTP）时 as_of 必须显式传 None：
        # FastAPI Query(None) 默认对象不能直接当值用（先例：get_diag）
        records = get_kline(s["name"], as_of=None, interval="1d", days=0)
        records = [r for r in records if r["date"] >= cutoff]
        records = _compact_kline(records)
        _dump(f"api/kline/{s['name']}", records)
        # 尾部小文件：?days=N 变体（静态托管忽略 query，前端预取价格只用尾部几行）
        for n in (2, 5):
            _dump(f"api/kline/{s['name']}_d{n}", records[-n:])
        _safe(f"api/diag/{s['name']}", get_diag, s["name"], as_of=None)

    # 宏观：presets + 全分类 + correlate 全指标合并（截 5 年控体积）
    _dump("api/macro/presets", get_macro_presets())
    for cat in FRED_SERIES:
        _safe(f"api/macro/{cat}", get_macro, cat)
    merged = load_macro_categories(list(FRED_SERIES))
    all_indicators = [c for c in merged.columns if categories_for(c) is not None]
    correlate = get_macro_correlate(indicators=",".join(all_indicators))
    cutoff = (pd.Timestamp.now() - pd.DateOffset(years=CORRELATE_YEARS)).strftime("%Y-%m-%d")
    for info in correlate["indicators"].values():
        info["data"] = [d for d in info["data"] if d["date"] >= cutoff]
    correlate["date_range"]["from"] = cutoff
    # 无后缀：前端请求 /api/macro/correlate?indicators=…，静态托管忽略 query 直接命中此文件
    _dump("api/macro/correlate", correlate)

    # 流动性：全部 range 变体（前端 toolbar 可点）
    for range_ in ["all", *_RANGE_MONTHS]:
        _safe(f"api/liquidity/overview_{range_}.json", get_liquidity_overview, range_)

    # 专题页（FOMC / rates / volatility / fed / credit / daily-brief）
    _safe("api/fomc/calendar", get_fomc_calendar)
    _safe("api/daily-brief", get_daily_brief)
    _safe("api/consensus", get_consensus)
    _safe("api/home-lines", get_home_lines)
    _safe("api/rate-expectations", get_rate_expectations)
    _safe("api/rate-expectations-history", get_rate_expectations_history)
    _safe("api/polymarket/history", get_polymarket_history)
    # 流动性专题（复刻 timsun.net/liquidity 主页面 + 7 子页）
    from src.liquidity_analysis import (
        liquidity_snapshot,
        lpi,
        page_fed_balance_sheet,
        page_global_dollar,
        page_operations,
        page_reserves,
        page_rrp_tga,
        page_subsurface,
    )

    _safe("api/liquidity/snapshot", liquidity_snapshot)
    _safe("api/liquidity/transmission-chain", lpi)
    _safe("api/liquidity/fed-balance-sheet", page_fed_balance_sheet)
    _safe("api/liquidity/operations", page_operations)
    _safe("api/liquidity/rrp-tga", page_rrp_tga)
    _safe("api/liquidity/reserves", page_reserves)
    _safe("api/liquidity/global-dollar", page_global_dollar)
    _safe("api/liquidity/subsurface", page_subsurface)
    for name, fn in [
        ("analysis", get_rates_analysis),
        ("fed-funds", get_rates_fed_funds),
        ("yield-curve", get_rates_yield_curve),
        ("real-rates", lambda: get_rates_real_rates(days=365)),
        ("auctions", get_rates_auctions),
    ]:
        _safe(f"api/rates/{name}", fn)
    _safe("api/volatility/analysis", get_volatility_analysis)
    from src.server import get_volatility_microstructure
    from src.volatility_dashboard import generate_dashboard

    _safe("api/volatility/dashboard", generate_dashboard)
    _safe("api/volatility/microstructure", get_volatility_microstructure)
    _safe("api/fed/overview", get_fed_overview)
    _safe("api/geo", get_geo_overview)
    _safe("api/credit/overview", get_credit_overview)
    _safe("api/credit/cds", get_credit_cds)
    _safe("api/credit/stress", get_credit_stress)
    _safe("api/credit/euro", get_credit_euro)
    _safe("api/inflation/overview", get_inflation_overview)
    _safe("api/cross-asset", get_cross_asset)
    _safe("api/assets/prices", get_assets_prices)
    _safe("api/treasury/overview", get_treasury_overview)
    _safe("api/labor/overview", get_labor_overview)
    _safe("api/china/overview", get_china_overview)
    _safe("api/china/equities", get_china_equities)
    _safe("api/china/rates", get_china_rates)
    _safe("api/china/liquidity", get_china_liquidity)
    _safe("api/china/credit", get_china_credit)
    _safe("api/china/inflation", get_china_inflation)
    _safe("api/china/growth", get_china_growth)

    # 大类资产专题（复刻 timsun.net/assets 主页 + 子页）
    from src.assets_analysis import (
        agriculture,
        bonds,
        commodities,
        crypto,
        crypto_derivatives,
        equities,
        etfs,
        fx,
        metals,
        options_board,
        overview,
        positioning,
    )

    _safe("api/assets/overview", overview)
    _safe("api/ai-cycle", get_ai_cycle_overview)
    _safe("api/compute/overview", get_compute_overview)
    _safe("api/assets/equities", equities)
    _safe("api/assets/equities-options", options_board)
    _safe("api/assets/positioning", positioning)
    _safe("api/assets/bonds", bonds)
    _safe("api/assets/commodities", commodities)
    _safe("api/assets/agriculture", agriculture)
    _safe("api/assets/metals", metals)
    _safe("api/assets/crypto", crypto)
    _safe("api/assets/crypto-derivatives", crypto_derivatives)
    _safe("api/assets/etfs", etfs)
    _safe("api/assets/fx", fx)


def main() -> None:
    # 清残留：_safe 跳过的旧 JSON 不能混进下一次 astro build 的产物
    if (SITE / "api").exists():
        shutil.rmtree(SITE / "api")
    from src.llm import format_stats, reset_stats

    reset_stats()
    print("导出 API JSON → frontend/public/api/（astro build 拷进 dist/）...")
    export_api()
    total = sum(f.stat().st_size for f in (SITE / "api").rglob("*") if f.is_file()) / 1024 / 1024
    print(f"完成：frontend/public/api/ 共 {total:.1f} MB（含未压缩 JSON）")
    if (llm_summary := format_stats()) is not None:
        print(llm_summary)

    # 出口汇总。`::warning::` / `::error::` 是 GitHub Actions 的注解语法，会挂到
    # run 页面上（本地跑只是多两行文字），比埋在几百行日志里靠谱。
    if _SKIPPED:
        print(f"\n缺源 {len(_SKIPPED)} 个（对应页面进空态）:")
        for x in _SKIPPED:
            print(f"  - {x}")
            print(f"::warning::导出缺源 {x}")
    if _FAILED:
        print(f"\n导出失败 {len(_FAILED)} 个（分析层异常，非数据缺失）:")
        for x in _FAILED:
            print(f"  - {x}")
            print(f"::error::导出失败 {x}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
