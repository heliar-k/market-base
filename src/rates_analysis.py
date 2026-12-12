"""利率研判规则引擎 — 复刻 timsun.net/rates 风格的确定性研判生成。

规则引擎先行：全部结论由本地 CSV（FRED rates/tips/inflation + rate_expectations
+ treasury auctions）确定性推导，无 LLM 依赖、可测试。

LLM 预留：`generate_analysis()` 是唯一入口，内部先尝试 `_llm_generate()`（当前
返回 None = 未启用），None 则回落规则引擎。接好 LLM 后只需实现 `_llm_generate()`
返回同构 dict，调用方（server.py /api/rates/analysis）零改动。

输出结构（两段）：
  yield_curve: 曲线形态/变动驱动/关键利差/验证指标/交易含义/失效条件/时间框架
  overview:    利率研判四段文（曲线形态/实际利率/联储预期/展望）
"""

from __future__ import annotations

from datetime import date as date_mod
from datetime import timedelta

import pandas as pd

from src.analysis_utils import read_csv_or_empty as _read
from src.config import ROOT, TERM_SERIES
from src.llm import generate_narrative, llm_cache_only, llm_enabled

TENORS = ["1M", "3M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y"]

# 时间窗（天）：当前 / 1周前 / 1月前 / 3月前
_WINDOWS = {"current": 0, "1w": 7, "1m": 30, "3m": 90}

_BP = 100  # 百分数 → bp


# ═══════════════════════════════════════════════════════════════════════════════
# 数据装载
# ═══════════════════════════════════════════════════════════════════════════════


_LOAD_PATHS = (
    (ROOT / "data" / "fred" / "rates" / "rates.csv", "date"),
    (ROOT / "data" / "fred" / "tips" / "tips.csv", "date"),
    (ROOT / "data" / "fred" / "inflation" / "inflation.csv", "date"),
    (ROOT / "data" / "rate_expectations" / "fomc_probabilities.csv", "date"),
    (ROOT / "data" / "treasury" / "auction_results.csv", "auction_date"),
    (ROOT / "data" / "fred" / "rates" / "cgb.csv", "date"),  # chinamoney，FRED 无
    (ROOT / "data" / "euro_sovereign" / "yields.csv", "date"),  # CNBC，欧洲官方无分国日频
)

_load_cache: dict[tuple, tuple] = {}


def _load() -> tuple[
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
]:
    """rates / tips / inflation / rate_expectations / auction_results / cgb / euro
    七张本地表。按文件 mtime 记忆：同一请求 overview + yield_curve 只读一次盘
    （rates.csv ~2MB，原实现每请求读两遍）。返回的 DataFrame 共享，调用方只读。"""
    key = tuple(p.stat().st_mtime_ns if p.exists() else -1 for p, _ in _LOAD_PATHS)
    hit = _load_cache.get(key)
    if hit is None:
        hit = tuple(_read(p, idx) for p, idx in _LOAD_PATHS)
        _load_cache.clear()  # 只留当前版本，防旧版 DataFrame 堆积
        _load_cache[key] = hit
    return hit


def _snapshot(rates: pd.DataFrame, col: str, window: int) -> float | None:
    """col 序列在 last_date − window 天前最近一个非空值；列缺失/全空返回 None。"""
    if col not in rates.columns:
        return None
    s = rates[col].dropna()
    if s.empty:
        return None
    last = s.index[-1]
    cutoff = last - timedelta(days=window)
    if window == 0:
        return float(s.iloc[-1])
    prev = s[s.index <= cutoff]
    return float(prev.iloc[-1]) if not prev.empty else None


def _bp_change(rates: pd.DataFrame, col: str, window: int) -> float | None:
    cur, prev = _snapshot(rates, col, 0), _snapshot(rates, col, window)
    if cur is None or prev is None:
        return None
    return round((cur - prev) * _BP, 1)


def _spread_vals(va: float | None, vb: float | None) -> float | None:
    """利差核心：va − vb（bp）；任一侧缺失返回 None，不伪造 0。"""
    if va is None or vb is None:
        return None
    return round((va - vb) * _BP, 1)


def _spread(rates: pd.DataFrame, a: str, b: str, window: int = 0) -> float | None:
    va, vb = _snapshot(rates, a, window), _snapshot(rates, b, window)
    return _spread_vals(va, vb)


def _spread_vs_us(local: float | None, us: float | None) -> float | None:
    """该市场相对美国的利差（bp）。约定 美国 − 该市场（与 timsun 符号一致，
    审计 P1-④）；复用 _spread_vals 核心公式（审计 D-5），缺失不伪造 0。"""
    return _spread_vals(us, local)


def _effr_col(rates: pd.DataFrame) -> str:
    """EFFR 日频列：DFF（1999-03 起）优先；FEDFUNDS 是月频均值，仅作回退
    （与 server /api/rates/fed-funds 同口径，审计 P1-②；原研判文本用月频
    FEDFUNDS，与页首卡片的 DFF 日频值同屏不一致）。"""
    return "DFF" if "DFF" in rates.columns else "FEDFUNDS"


def _last_with_date(df: pd.DataFrame, col: str) -> tuple[float | None, str | None]:
    """列的最新非空值 + 观测日（ISO）；列缺失/全空返回 (None, None)。"""
    if col not in df.columns:
        return None, None
    s = df[col].dropna()
    if s.empty:
        return None, None
    return float(s.iloc[-1]), s.index[-1].strftime("%Y-%m-%d")


# ═══════════════════════════════════════════════════════════════════════════════
# 规则：收益率曲线解读
# ═══════════════════════════════════════════════════════════════════════════════


def _shape_label(s2s10_1m: float | None, y10_1m: float | None) -> str:
    """按 1 月变化判定曲线形态：熊陡/牛陡/熊平/牛平/走平。"""
    if s2s10_1m is None or y10_1m is None:
        return "数据不足"
    steep = s2s10_1m > 8  # 2s10s 走扩 > 8bp
    flat = s2s10_1m < -8
    if steep:
        return "熊陡" if y10_1m > 0 else "牛陡"
    if flat:
        return "熊平" if y10_1m > 0 else "牛平"
    return "走平"


def _driver_label(real_1m: float | None, be_1m: float | None) -> str:
    """变动驱动的唯一判据：1 月内 10Y 实际利率 vs 盈亏平衡通胀的变动幅度。

    名义 = 实际 + 盈亏平衡，所以这个分解能直接对上同页【验证指标】里的
    T10YIE / DFII10 两条判据。入口页原先另按「10Y 涨幅 vs 2Y 涨幅」写了一套
    长端/短端驱动，与这里同页并存、措辞互相矛盾，已合并到本函数。"""
    if real_1m is None or be_1m is None:
        return "数据不足"
    return "实际利率/期限溢价主导" if abs(real_1m) >= abs(be_1m) else "通胀预期主导"


def _spread_note(spread: float | None, name: str) -> str:
    if spread is None:
        return f"{name} 数据缺失"
    sign = "正" if spread > 0 else "负"
    if name == "2s10s":
        if spread > 0:
            return f"{name} {spread:+.0f}bp → {sign}利差，衰退概率低、软着陆预期"
        return f"{name} {spread:+.0f}bp → 倒挂，衰退预警信号"
    if name == "3m10s":
        if spread > 0:
            return f"{name} {spread:+.0f}bp → 政策利率或已偏紧，市场计入降息预期"
        return f"{name} {spread:+.0f}bp → 政策利率偏低，加息预期"
    # 5s30s
    if spread > 30:
        return f"{name} {spread:+.0f}bp → 超长端期限溢价高企，供给担忧明显"
    return f"{name} {spread:+.0f}bp → 超长端补偿正常"


def _coupon_cover(auc: pd.DataFrame) -> float | None:
    """近 10 场付息券平均 Bid-to-Cover；无数据返回 None。"""
    if auc.empty:
        return None
    coupon = auc[auc["security_type"] != "Bill"]
    cover = pd.to_numeric(coupon["bid_to_cover_ratio"], errors="coerce").dropna().tail(10)
    return float(cover.mean()) if not cover.empty else None


def _breakeven(nominal: float | None, real: float | None) -> float | None:
    """盈亏平衡通胀 = 名义 − 实际；任一缺失返回 None（不伪造 0）。"""
    if nominal is None or real is None:
        return None
    return round(nominal - real, 2)


def _time_frame(shape: str, s2s10_1m: float | None) -> str:
    """时间框架：利差快速变动时窗口缩短，平稳时放宽。"""
    if shape == "走平":
        return "未来 15-20 个交易日（等待方向确认）"
    if s2s10_1m is not None and abs(s2s10_1m) > 15:
        return "未来 15-20 个交易日"
    return "未来 30 个交易日"


def _trade_implications(shape: str, s2s10: float | None) -> list[str]:
    table = {
        "熊陡": [
            "做陡 2s10s：买入 2Y 国债/期货（ZT/ZF），卖出 10Y（ZN），博利差继续走扩",
            "做空超长端：卖出 TLT 或 30Y 期货（ZB），捕捉期限溢价上行",
            "短端受益于降息预期：持有/买入 SHY 或 2Y 现券",
        ],
        "牛陡": [
            "做陡 2s10s：利差走扩中长端弹性更大，卖出 2Y 买入 10Y",
            "做多长端：TLT/EDV 直接受益于长端收益率下行",
        ],
        "熊平": [
            "做平 2s10s：卖出 2Y 买入 10Y，利差收窄交易",
            "长端承压：回避或做空 TLT",
        ],
        "牛平": [
            "做平 2s10s：买入 2Y 卖出 10Y，利差收窄交易",
            "短端受益最大：做多 2Y/SHY",
        ],
        "走平": ["形态信号中性，等待 2s10s 突破 ±8bp 再建仓"],
    }
    trades = table.get(shape, ["形态信号中性，等待方向明确"])
    if s2s10 is not None:
        if shape in ("熊陡", "牛陡"):
            trades.append(
                f"目标/止损：2s10s 走扩至 {s2s10 + 15:.0f}bp 为目标，"
                f"收窄至 {s2s10 - 15:.0f}bp 以下止损"
            )
        elif shape in ("熊平", "牛平"):
            trades.append(
                f"目标/止损：2s10s 收窄至 {s2s10 - 15:.0f}bp 为目标，"
                f"走扩至 {s2s10 + 15:.0f}bp 以上止损"
            )
    return trades


def _invalidation(shape: str, s2s10: float | None, y10: float | None) -> list[str]:
    conds = []
    if s2s10 is not None:
        if shape in ("熊陡", "牛陡"):
            conds.append(f"2s10s 利差收窄至 {s2s10 - 20:.0f}bp 以下")
        elif shape in ("熊平", "牛平"):
            conds.append(f"2s10s 利差走扩至 {s2s10 + 20:.0f}bp 以上")
        else:
            conds.append(
                f"2s10s 单方向移动超 20bp（{s2s10 - 20:.0f}bp 以下或 {s2s10 + 20:.0f}bp 以上）"
            )
    if y10 is not None:
        conds.append(f"10Y 名义收益率反向突破 {y10 + 0.30:.2f}% 或跌破 {y10 - 0.40:.2f}%")
    conds.append("FOMC 意外转向（加息/降息信号与当前定价相反）")
    return conds


def yield_curve_analysis() -> dict:
    """收益率曲线解读（规则版，对应 timsun 的『曲线变动解读』）。"""
    rates, tips, infl, _, auc, cgb, euro = _load()
    if rates.empty:
        return {"error": "data/fred/rates/rates.csv 缺失，先运行 ./bin/fetch_fred"}

    # 日期轴末尾可能比国债序列更靠后：IORB / DFEDTAR* 按生效日填充（周末也有值），
    # 直接取 index.max() 会把页头写成未来日期（2026-10-26 周日，而 DGS10 只到 10-22）。
    # 本页所有读数都是 DGS 系列，时点一律取 DGS10 的最后有效观测
    as_of = _last_with_date(rates, "DGS10")[1] or rates.index.max().strftime("%Y-%m-%d")
    s2s10 = _spread(rates, "DGS10", "DGS2")
    s3m10 = _spread(rates, "DGS10", "DGS3MO")
    s5s30 = _spread(rates, "DGS30", "DGS5")
    y10_1m = _bp_change(rates, "DGS10", 30)
    y2_1m = _bp_change(rates, "DGS2", 30)

    # 实际 2s10s 1m 变化
    s2s10_1m = None
    if s2s10 is not None:
        prev_s2s10 = _spread(rates, "DGS10", "DGS2", 30)
        s2s10_1m = round(s2s10 - prev_s2s10, 1) if prev_s2s10 is not None else None
    shape = _shape_label(s2s10_1m, y10_1m)

    # 驱动归因：1 月内实际利率 vs 盈亏平衡变动（_bp_change 已列缺失安全）
    real_1m = _bp_change(tips, "DFII10", 30)
    be_1m = _bp_change(infl, "T10YIE", 30)
    driver = _driver_label(real_1m, be_1m)

    # 验证指标
    checks = []
    if be_1m is not None:
        ok = be_1m < 5
        checks.append(
            {
                "name": "通胀预期（T10YIE）",
                "value": f"{be_1m:+.1f}bp",
                "ok": ok,
                "note": "未明显上行，不支持通胀驱动" if ok else "明显上行，通胀驱动占优",
            }
        )
    d10 = _snapshot(tips, "DFII10", 0)
    if d10 is not None:
        checks.append(
            {
                "name": "实际利率（DFII10）",
                "value": f"{d10:.2f}%",
                "ok": d10 > 2.0,
                # 不写形态：原 文案写死「与熊陡逻辑一致」，形态为走平/牛平时自相矛盾
                # （驱动归因已由 _driver_label 单源给出，这里只陈述水平）
                "note": "高位主导长端" if d10 > 2.0 else "低于 2%，压制长端",
            }
        )
    effr = _snapshot(rates, _effr_col(rates), 0)
    y2 = _snapshot(rates, "DGS2", 0)
    if effr is not None and y2 is not None:
        # 短端定价与曲线形态的一致性（审计 P1-⑥）：
        # 熊陡/熊平 = 长端驱动 → 短端应未定价降息（higher-for-longer，2Y ≥ EFFR）；
        # 牛陡/牛平 = 短端驱动 → 短端应定价降息（2Y < EFFR）。
        # 原判据恒取 y2 < effr，与同页熊陡归因自相矛盾（timsun 同场景标 ✓）。
        if shape in ("熊陡", "熊平"):
            ok = y2 >= effr
            note = (
                f"降息预期回落，2Y 在 {y2:.2f}% 处获得支撑，与长端驱动一致"
                if ok
                else "短端定价降息，与长端驱动矛盾"
            )
        elif shape in ("牛陡", "牛平"):
            ok = y2 < effr
            note = "短端定价降息，与短端驱动一致" if ok else "短端未定价降息，与牛向形态矛盾"
        else:
            ok = True
            note = "形态中性，短端定价不构成矛盾"
        checks.append(
            {
                "name": "联储利率预期",
                "value": f"EFFR {effr:.2f}% vs 2Y {y2:.2f}%",
                "ok": ok,
                "note": note,
            }
        )
    if not auc.empty:
        avg = _coupon_cover(auc)
        if avg is not None:
            ok = avg >= 2.5
            checks.append(
                {
                    "name": "国债拍卖需求",
                    "value": f"近 10 场付息券 {avg:.2f}x",
                    "ok": ok,
                    "note": "需求良好，长端压力有限" if ok else "投标倍数偏低，长端供给压力",
                }
            )
    confidence = sum(1 for c in checks if c["ok"])

    # 全球长端对照（美/日/中 10Y + 30Y）：
    # spread = 美国 − 该市场（bp，与 timsun 符号一致）；缺数据返回 None 不伪造
    us10, us30 = _snapshot(rates, "DGS10", 0), _snapshot(rates, "DGS30", 0)
    jp10, jp10_d = _last_with_date(rates, "JP10Y")
    cn10, cn10_d = _last_with_date(cgb, "cgb_10y") if not cgb.empty else (None, None)
    cn30, _ = _last_with_date(cgb, "cgb_30y") if not cgb.empty else (None, None)
    # 来源标注观测日：日本是月频序列，与日频的美/中同列比利差时必须亮出时点
    jp_src = "FRED IRLTLT01JPM156N · monthly" + (f" · {jp10_d}" if jp10_d else "")
    # 欧洲四国：CNBC 市场报价（欧洲官方体系只发布欧元区聚合曲线，无分国日频 10Y），
    # 各自观测日可能不同（长假/采集缺口），故 source 逐条带日期而不是共用 as_of
    eu_rows = []
    for code, name, note in (
        ("DE", "德国", "10Y Bund"),
        ("FR", "法国", "10Y OAT"),
        ("IT", "意大利", "10Y BTP"),
        ("ES", "西班牙", "10Y Bono"),
    ):
        v, d = _last_with_date(euro, code)
        eu_rows.append(
            {
                "market": name,
                "note": note,
                "rate": v,
                "rate30": None,  # 源只有 10Y
                "spread_vs_us": _spread_vs_us(v, us10),
                "spread30_vs_us": None,
                "source": f"CNBC · daily · {d}" if d else "CNBC · daily",
            }
        )
    cn_src = "chinamoney RtimeYldCurv · daily" + (f" · {cn10_d}" if cn10_d else "")

    return {
        "as_of": as_of,
        "shape": shape,
        "driver": driver,
        "spreads": {
            "2s10s": s2s10,
            "3m10s": s3m10,
            "5s30s": s5s30,
            "2s10s_1m_chg": s2s10_1m,
            "10y_1m_chg": y10_1m,
            "2y_1m_chg": y2_1m,
        },
        "spread_notes": [
            _spread_note(s2s10, "2s10s"),
            _spread_note(s3m10, "3m10s"),
            _spread_note(s5s30, "5s30s"),
        ],
        "validation": checks,
        "confidence": f"{confidence}/{len(checks)}",
        "trades": _trade_implications(shape, s2s10),
        "invalidation": _invalidation(shape, s2s10, _snapshot(rates, "DGS10", 0)),
        "time_frame": _time_frame(shape, s2s10_1m),
        "tenors": [
            {
                "tenor": t,
                "current": _snapshot(rates, c, 0),
                "prev_1w": _snapshot(rates, c, 7),
                "prev_1m": _snapshot(rates, c, 30),
                "prev_3m": _snapshot(rates, c, 90),
                "chg_1w": _bp_change(rates, c, 7),
                "chg_1m": _bp_change(rates, c, 30),
                "chg_3m": _bp_change(rates, c, 90),
            }
            for t, c in zip(TENORS, TERM_SERIES["rates"], strict=True)
        ],
        "tips": [
            {
                "tenor": t,
                "nominal": _snapshot(rates, dgs, 0),
                "real": _snapshot(tips, tip, 0),
                "breakeven": _breakeven(_snapshot(rates, dgs, 0), _snapshot(tips, tip, 0)),
            }
            for t, dgs, tip in zip(
                ["5Y", "7Y", "10Y", "20Y", "30Y"],
                ["DGS5", "DGS7", "DGS10", "DGS20", "DGS30"],
                TERM_SERIES["tips"],
                strict=True,
            )
        ],
        # 全球长端对照（美/日/中 10Y + 30Y）
        "global_long_end": [
            {
                "market": "美国",
                "note": "10Y Treasury",
                "rate": us10,
                "rate30": us30,
                "spread_vs_us": 0.0,
                "spread30_vs_us": 0.0,
                "source": f"FRED DGS10 · daily · {as_of}",
            },
            {
                "market": "日本",
                "note": "10Y JGB",
                "rate": jp10,
                "rate30": None,
                "spread_vs_us": _spread_vs_us(jp10, us10),
                "spread30_vs_us": None,
                "source": jp_src,
            },
            {
                "market": "中国",
                "note": "10Y CGB",
                "rate": cn10,
                "rate30": cn30,
                "spread_vs_us": _spread_vs_us(cn10, us10),
                "spread30_vs_us": _spread_vs_us(cn30, us30),
                "source": cn_src,
            },
            *eu_rows,
        ],
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 规则：利率研判四段文（入口页）
#
# 每段 body 用 \n 分三行：结论 / 依据 / 触发（前端 index.astro 按行渲染成
# .sig-block，末行走 .note 弱化）。单行 = 降级文案（数据缺失），前端不挂标签。
# 依据行只写概览统计卡没有的东西（1 周/1 月变动、区间、投标倍数、FOMC 概率），
# 水平值不复述 —— 概览=读数、研判=判断，两屏不抢活。
# ═══════════════════════════════════════════════════════════════════════════════


def _curve_text(
    shape: str,
    s2s10: float | None,
    s2s10_1w: float | None,
    y10: float | None,
    driver: str,
) -> str:
    """曲线形态段。验证方向与形态一致：陡化看突破、平化看收窄（修复：原模板
    不分形态恒写「陡峭化大概率延续」，熊平/牛平时自相矛盾——同类 bug 在
    _invalidation 已修过，此路径漏修且无测试覆盖）。"""
    if s2s10 is None or y10 is None:
        return "收益率曲线数据不足（检查 ./bin/fetch_fred rates 分类）。"
    basis = f"驱动：{driver}"
    if s2s10_1w is not None:
        move = "走扩" if s2s10_1w > 0 else "收窄"
        basis = f"1 周 2s10s {move} {abs(s2s10_1w):.0f}bp · {basis}"
    if shape in ("熊陡", "牛陡"):
        return (
            f"曲线呈{shape}形态，陡峭化大概率延续。\n{basis}\n"
            f"若 2s10s 突破 {s2s10 + 15:.0f}bp 且拍卖需求未见恶化，本判断成立。"
        )
    if shape in ("熊平", "牛平"):
        return (
            f"曲线呈{shape}形态，平坦化大概率延续。\n{basis}\n"
            f"若 2s10s 收窄至 {s2s10 - 15:.0f}bp 以下且短端政策预期未转向，本判断成立。"
        )
    return (
        f"曲线呈{shape}形态，方向信号中性。\n{basis}\n"
        "2s10s 单方向突破 ±8bp 前不定调，等待方向确认。"
    )


def _fed_expectation_text(
    rates: pd.DataFrame,
    rex: pd.DataFrame,
    effr: float | None,
    y2: float | None,
) -> str:
    """联储预期段：EFFR + 目标区间 + ZQ 期货隐含的下一场 FOMC 概率（rex）。
    三行：结论（主导方向）/ 依据（概率 + 区间与 2Y 位置）/ 触发（概率反转）。
    原实现用 2Y−EFFR 符号猜加/降息并断言「与点阵图一致/背离」——宽松周期里
    2Y 高于 EFFR 是期限溢价而非加息定价，且数据里根本没有点阵图，两处均为伪推论。
    """
    effr_txt = f"联邦基金有效利率 {effr:.2f}%" if effr is not None else "EFFR 数据缺失"
    tarl, taru = _snapshot(rates, "DFEDTARL", 0), _snapshot(rates, "DFEDTARU", 0)
    if tarl is not None and taru is not None:
        effr_txt += f"（目标区间 {tarl:.2f}–{taru:.2f}%）"
    if y2 is not None and effr is not None:
        gap = y2 - effr
        effr_txt += (
            f" · 2Y 较 EFFR {'高' if gap >= 0 else '低'} {abs(gap):.2f}pp"
            f"，短端{'未计入降息' if gap >= 0 else '已计入降息'}"
        )
    elif y2 is not None:
        effr_txt += f"，2Y 收益率 {y2:.2f}%"
    mkt_txt = "ZQ 期货定价数据缺失，无法判断下一场 FOMC 方向（检查 ./bin/fetch_rate_expectations）"
    trigger = "取不到 FOMC 概率，暂无法给出失效条件。"
    cols = {"meeting_date", "prob_cut", "prob_hold", "prob_hike", "expectation"}
    if not rex.empty and cols.issubset(rex.columns):
        snap = rex.index.max()
        rows = rex.loc[rex.index == snap].sort_values("meeting_date")
        if not rows.empty:
            m = rows.iloc[0]  # 最新快照日的最近一场会议
            if all(pd.notna(m[c]) for c in ("prob_cut", "prob_hold", "prob_hike")):
                exp = m["expectation"] if pd.notna(m["expectation"]) else "主导方向"
                date = str(m["meeting_date"])[:10]
                mkt_txt = (
                    f"降息 {m['prob_cut']:.0%} / 维持 {m['prob_hold']:.0%} / "
                    f"加息 {m['prob_hike']:.0%}"
                    f"（ZQ 期货隐含，截至 {snap:%Y-%m-%d}）"
                )
                # 最近未开会议在快照里缺席（ZQ 两源都过期被时效闸门拒掉）时，
                # 正文取的是「剩下里最近的一场」，不说明会让读者以为那就是下一场。
                from src.config import FOMC_MEETINGS as _MTG

                _today_s = str(date_mod.today())
                _fut = sorted(
                    f"{x.year}-{x.month:02d}-{x.end_day:02d}"
                    for x in _MTG
                    if f"{x.year}-{x.month:02d}-{x.end_day:02d}" >= _today_s
                )
                _missing = _fut and _fut[0] != date
                _miss = f"（最近一场 {_fut[0][5:]} 定价缺失，可能 ZQ 期货数据过期）"
                verdict = f"市场定价 {date} FOMC 以「{exp}」为主。" + (_miss if _missing else "")
                trigger = f"该场「{exp}」概率跌破 50% → 市场定价反转，本判断失效。"
                return f"{verdict}\n{mkt_txt} · {effr_txt}。\n{trigger}"
    return f"{mkt_txt}。\n{effr_txt}。\n{trigger}"


def overview_analysis() -> dict:
    """四段研判：曲线形态 / 实际利率 / 联储预期 / 展望。
    任一数据源缺失降级为占位文案（不伪造数值，不让入口页 500）。"""
    rates, tips, infl, rex, auc, cgb, euro = _load()
    if rates.empty:
        return {"sections": []}
    # 日期轴末尾可能比国债序列更靠后：IORB / DFEDTAR* 按生效日填充（周末也有值），
    # 直接取 index.max() 会把页头写成未来日期（2026-10-26 周日，而 DGS10 只到 10-22）。
    # 本页所有读数都是 DGS 系列，时点一律取 DGS10 的最后有效观测
    as_of = _last_with_date(rates, "DGS10")[1] or rates.index.max().strftime("%Y-%m-%d")

    # ── 1. 曲线形态 ──
    s2s10 = _spread(rates, "DGS10", "DGS2")
    prev_1w = _spread(rates, "DGS10", "DGS2", 7)
    prev_1m = _spread(rates, "DGS10", "DGS2", 30)
    s2s10_1w = round(s2s10 - prev_1w, 1) if s2s10 is not None and prev_1w is not None else None
    s2s10_1m = round(s2s10 - prev_1m, 1) if s2s10 is not None and prev_1m is not None else None
    y10 = _snapshot(rates, "DGS10", 0)
    y2 = _snapshot(rates, "DGS2", 0)
    y10_1m = _bp_change(rates, "DGS10", 30)
    shape = _shape_label(s2s10_1m, y10_1m)
    # 驱动与收益率曲线页同源（见 _driver_label），不再按 10Y vs 2Y 另判一套
    driver = _driver_label(_bp_change(tips, "DFII10", 30), _bp_change(infl, "T10YIE", 30))
    curve_text = _curve_text(shape, s2s10, s2s10_1w, y10, driver)

    # ── 2. 实际利率 ──
    d10 = _snapshot(tips, "DFII10", 0)
    d10_1w = _bp_change(tips, "DFII10", 7)
    be = _snapshot(infl, "T10YIE", 0)
    if d10 is None or be is None:
        real_text = (
            "TIPS 实际利率或盈亏平衡通胀数据缺失（检查 ./bin/fetch_fred tips、inflation 分类）。"
        )
    else:
        real_verdict = (
            "长端变动由实际利率贡献主导。" if (d10_1w or 0) > 0 else "长端变动由通胀预期贡献主导。"
        )
        real_basis = f"盈亏平衡通胀 {be:.2f}%"
        if d10_1w is not None:
            real_basis = f"10Y TIPS 1 周 {d10_1w:+.0f}bp · {real_basis}"
        real_text = (
            f"{real_verdict}\n{real_basis}。\n实际利率跌破 {d10 - 0.15:.2f}% → 推升黄金与长端债券。"
        )

    # ── 3. 联储预期 ──
    effr_col = _effr_col(rates)
    effr, effr_d = _last_with_date(rates, effr_col)
    fed_text = _fed_expectation_text(rates, rex, effr, y2)

    # ── 4. 展望 ──
    m1 = _snapshot(rates, "DGS1MO", 0)
    taru = _snapshot(rates, "DFEDTARU", 0)
    short_head = "短端平稳"
    if m1 is None:
        short_head, short_txt = "短端数据不足", "1M 国库券数据缺失"
    elif taru is None:
        short_txt = f"1M 国库券 {m1:.2f}%"
    else:
        # 与目标区间上限比（不与月频 EFFR 比）：bill 略高于 EFFR 是常态，
        # 突破区间上限才说明短端流动性分层（修复原判据的常态误报）
        tight = m1 > taru
        short_head = "短端流动性分层" if tight else "短端平稳"
        short_txt = f"1M 国库券 {m1:.2f}% {'高于' if tight else '低于'}目标区间上限（{taru:.2f}%）"
    long_head = "长端由供给与期限溢价主导" if y10 is not None else "长端数据不足"
    if not auc.empty:
        avg = _coupon_cover(auc)
        auc_txt = (
            f"近 10 场付息券投标倍数 {avg:.2f}x"
            f"（{'需求良好' if (avg or 0) >= 2.5 else '需求偏弱'}）"
            if avg is not None
            else "拍卖数据待接入"
        )
    else:
        auc_txt = "拍卖数据待接入"
    outlook_text = (
        f"{short_head}，{long_head}。\n"
        f"{short_txt} · {auc_txt} · 关注季度再融资与 TGA 余额变化。\n"
        "2s10s 利差单方向移动超 15bp 或 FOMC 措辞变化，决定下一阶段方向。"
    )

    return {
        "as_of": as_of,
        # 入口页 EFFR 卡片用（原前端为此拉整个 /api/rates/fed-funds ~84KB）
        "effr": {
            "value": effr,
            "as_of": effr_d,
            "chg_1w": _bp_change(rates, effr_col, 7),
        },
        "sections": [
            {"title": "曲线形态", "body": curve_text},
            {"title": "实际利率", "body": real_text},
            {"title": "联储预期", "body": fed_text},
            {"title": "展望", "body": outlook_text},
        ],
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 统一入口（LLM 替换点）
# ═══════════════════════════════════════════════════════════════════════════════


_RATES_PROMPT_HINT = """\
这是利率研判的叙事段组（overview 四段：曲线形态/实际利率/联储预期/展望）。
各段文风：第一行结论、第二行依据（数字全部保留）、第三行失效条件，节奏保持不变；
可重组语句、串联因果、补充不含数字的定性判断，但不得推翻结论方向。"""


def _llm_generate() -> dict | None:
    """LLM 生成入口（已接入，见 docs/llm-narrative-design.md）。"""
    if not llm_enabled():
        return None
    yc = yield_curve_analysis()
    rule = overview_analysis()
    yc_facts = {
        "as_of": yc.get("as_of"),
        "shape": yc.get("shape"),
        "driver": yc.get("driver"),
        "spreads": yc.get("spreads"),
    }
    payload = {
        "sections": rule["sections"],
        "yield_curve_facts": yc_facts,
    }
    out = generate_narrative("rates", payload, _RATES_PROMPT_HINT)
    if out is None:
        return None
    # 事实字段（as_of / effr）原样保留，LLM 只换叙事段；键与规则引擎路径完全一致
    return {"overview": {**rule, "sections": out["sections"]}, "yield_curve": yc}


_LLM_ENABLED = True


def generate_analysis() -> dict:
    """利率研判统一入口：LLM 优先（env 未配 key 或故障则回落规则引擎）。

    返回 {generator, overview: {...}, yield_curve: {...}}。generator ∈
    llm / rules-fallback（LLM 已启用但回落）/ rules（未接入或盘中只读缓存跳过）。
    """
    if _LLM_ENABLED:
        llm_out = _llm_generate()
        if llm_out is not None:
            return {**llm_out, "generator": "llm"}
        if llm_enabled() and not llm_cache_only():
            # key 配了但调用/校验失败：标记回落态（前端徽章橙色「已回落规则引擎」）
            return {
                "generator": "rules-fallback",
                "overview": overview_analysis(),
                "yield_curve": yield_curve_analysis(),
            }
    return {
        "generator": "rules",
        "overview": overview_analysis(),
        "yield_curve": yield_curve_analysis(),
    }


if __name__ == "__main__":
    # 自检：跑通 + 打印渲染结果
    import json

    out = generate_analysis()
    print(json.dumps(out, ensure_ascii=False, indent=1)[:4000])
