"""今日研判数据引擎 — 头条区数据源（导语总评 + 时效分组 + 三情景匹配 + 报警 + Polymarket）。

只读本地 CSV（与 *_analysis 同构），产出单一 JSON：
  summary:    今日主线与锚点总评 + 三类投资者视角短评（LLM 改写优先，规则引擎兜底）
  indicators: 各分组最新观测日（页头多源时效分段用）
  scenarios:  同一组事实的三种可能解释（规则匹配，支持=规则命中数，不是概率）
  alerts:     跨资产结构报警（复用 assets_analysis.overview 的 alerts）
  polymarket: 衰退概率与地缘热点
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.analysis_utils import read_csv_or_empty
from src.llm import generate_narrative, llm_enabled

ROOT = Path(__file__).resolve().parent.parent

SCEN_WINDOW = 5

# 数据截至分组（页头多源分段用）
AS_OF_GROUPS = {
    "资产": ("SPX", "DXY", "BTC", "WTI", "Gold"),
    "利率/利差": ("Y10", "VIX", "HY_OAS"),
    "流动性": ("RRP", "TGA", "NET_LIQ"),
}

_DAILY_PROMPT_HINT = """\
这是美股宏观研究站「观澜台」的今日头版导语，含 4 段固定标题：
今日主线 / 中长线权益 / 配置 / 短期交易 / 节奏 / 期权收租 / 对冲。
写法定位：正式、凝练、克制的机构宏观研报书面语风格。
下方卡片已列出明细，这里只提炼主线、锚点与条件切换，不逐项罗列指标清单。
写作硬约束：
1. 第 1 段「今日主线」分两种情形：
   - `facts.scenarios` 中有 matched=true：严格 2 句、65-95 字。第一句点出当日核心交易主线，
     以及宏观背景与市场盘面之间的同向或张力；第二句写明该情景失效需要看到哪一项读数反向，
     沿用输入给出的读数与方向，不另造指标组合。
   - 全部未命中：只写 1 句、45-70 字，点出宏观与盘面的张力即可，不补写证伪或切换条件。
   跨资产报警在整张卡里只点名一次：有主导情景时写入「短期交易 / 节奏」段，
   无主导情景时写入第 1 段，另一段不得复述。提及必须点名报警标题与传导方向
   （如「债波压制股市」报警，利率波动向权益传染），任何段落都禁止只写「存在 N 项报警」。
2. 后 3 段各写 1-2 句，聚焦观察锚点与条件变化，不给出买卖指令，
   每段只挑 1-2 个关键数字：
   - 「中长线权益 / 配置」：2 句以内、不超过 140 字，需容纳 AI 触发项名称与确认门槛。
     看宏观条件、信用利差或衰退预期、AI 产业阶段（宏观紧缩是
     压制项、信用未走扩或产业扩张才是支撑项，因果勿写反；AI 周期若 `triggered_signals`
     非空，须点出具体触发项名称并说明未达 2/3 确认门槛，不要只写「有几项触发」）。
   - 「短期交易 / 节奏」：50-80 字，看市场共识格局、主导情景与跨资产报警何时解除（提到票数时
     必须写明「市场共识」，如「市场共识 6 项中 2 偏多 3 偏空」，禁止裸写「投票」）。
   - 「期权收租 / 对冲」：45-80 字，看 VIX、期限升贴水、SPY 净 GEX 与 MOVE 债波对卖权与
     保护性价比的影响。
3. 使用规范书面财经用语，禁止口语化表达（如「掂量」「亮着」「压着」「收着」「往上抬」
   等），禁止「快变量/慢变量」「属弱共振」「不是…而是…」「并非…」「激进/稳健/保守」
   等套话；严禁编造输入事实之外的任何数字。"""


def _llm_generate(rule_sections: list[dict], facts: dict) -> dict | None:
    """LLM 生成入口（与 rates_analysis 同款，未启用或失败返回 None 回落规则引擎）。"""
    if not llm_enabled():
        return None
    payload = {"sections": rule_sections, "facts": facts}
    return generate_narrative("daily_brief", payload, _DAILY_PROMPT_HINT)


# ── 数据层（只读）───────────────────────────────────────────────────────────


def _series() -> dict[str, pd.Series]:
    """11 个指标的日度序列（各自 dropna）。"""
    rates = read_csv_or_empty(ROOT / "data/fred/rates/rates.csv")
    vol = read_csv_or_empty(ROOT / "data/fred/volatility/volatility.csv")
    liq = read_csv_or_empty(ROOT / "data/fred/liquidity/liquidity.csv")
    prices = read_csv_or_empty(ROOT / "data/yfinance/asset_prices.csv")

    out: dict[str, pd.Series] = {}
    for k in ("SPX", "DXY", "BTC", "WTI", "Gold"):
        if k in prices.columns:
            out[k] = prices[k].dropna()
    if "DGS10" in rates.columns:
        out["Y10"] = rates["DGS10"].dropna()
    if "VIX" in vol.columns:
        out["VIX"] = vol["VIX"].dropna()
    if "HY_OAS" in vol.columns:
        out["HY_OAS"] = (vol["HY_OAS"] * 100).dropna()  # % → bp
    if "RRPONTSYD" in liq.columns:
        out["RRP"] = liq["RRPONTSYD"].dropna()
    if "WTREGEN" in liq.columns:
        out["TGA"] = liq["WTREGEN"].dropna()
    if {"WALCL", "RRPONTSYD", "WTREGEN"} <= set(liq.columns):
        out["NET_LIQ"] = (liq["WALCL"] - liq["RRPONTSYD"] - liq["WTREGEN"]).dropna()
    return out


def _indicators(series: dict[str, pd.Series]) -> dict:
    by_key = {
        k: s.index[-1].strftime("%Y-%m-%d")
        for k, s in series.items()
        if s is not None and not s.empty
    }
    groups = {}
    for g, keys in AS_OF_GROUPS.items():
        ds = [by_key[k] for k in keys if by_key.get(k)]
        if ds:
            groups[g] = max(ds)
    return {"as_of": max(by_key.values()) if by_key else None, "groups": groups}


# ── 三种可能解释（规则匹配）─────────────────────────────────────────────────


def _dir(s: pd.Series | None, n: int = SCEN_WINDOW) -> int | None:
    """近 n 个观测的方向：+1 上行 / -1 下行 / 0 持平 / None 数据不足。"""
    if s is None or len(s) < n + 1:
        return None
    cur, past = float(s.iloc[-1]), float(s.iloc[-1 - n])
    if abs(cur - past) < 1e-9:
        return 0
    return 1 if cur > past else -1


def _window(series: dict[str, pd.Series], keys: list[str]) -> tuple[str, str] | None:
    """情景窗口 = 所需序列共同覆盖的 [起点, 终点]（起点取最晚，终点取最早）。"""
    ok = [k for k in keys if series.get(k) is not None and len(series[k]) > SCEN_WINDOW]
    if not ok:
        return None
    start = max(series[k].index[-1 - SCEN_WINDOW] for k in ok)
    end = min(series[k].index[-1] for k in ok)
    if start >= end:
        return None
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


def _scenarios(series: dict[str, pd.Series]) -> list[dict]:
    spx, hy, vix, wti, y10 = (series.get(k) for k in ("SPX", "HY_OAS", "VIX", "WTI", "Y10"))
    d_spx, d_hy, d_vix, d_wti, d_y10 = (_dir(x) for x in (spx, hy, vix, wti, y10))
    win = lambda keys: _window(series, keys)  # noqa: E731

    def ev(label: str, d: int | None) -> str:
        arrow = {1: "上行", -1: "下行", 0: "持平", None: "数据不足"}[d]
        return f"{label}近 5 个观测{arrow}"

    return [
        {
            "key": "risk-on",
            "title": "风险偏好修复",
            "desc": "股市上涨若伴随信用利差收窄、隐含波动下降，风险承担改善更有广度。",
            "matched": d_spx == 1 and d_hy in (-1, 0) and d_vix in (-1, 0),
            # topics = 情景用到的序列归属的 home-lines 专题键（仪表盘给对应行标主次）
            "topics": ["assets", "credit", "vol"],
            "evidence": [
                ev("标普500", d_spx),
                ev("高收益债 OAS", d_hy),
                ev("VIX", d_vix),
            ],
            "window": win(["SPX", "HY_OAS", "VIX"]),
            "refute": "若股市上涨而信用利差扩大或 VIX 上升，应下调这一解释的权重。",
        },
        {
            "key": "risk-off",
            "title": "风险压力扩散",
            "desc": "股市下跌若同时传导到信用与期权市场，应检查融资及流动性条件。",
            "matched": d_spx == -1 and (d_hy == 1 or d_vix == 1),
            "topics": ["assets", "credit", "vol"],
            "evidence": [
                ev("标普500", d_spx),
                ev("高收益债 OAS", d_hy),
                ev("VIX", d_vix),
            ],
            "window": win(["SPX", "HY_OAS", "VIX"]),
            "refute": "若信用保持稳定、波动率回落，调整可能仍是局部估值或仓位变化。",
        },
        {
            "key": "energy-cost",
            "title": "能源成本压力",
            "desc": "油价涨、股市跌、长端利率升并存，与成本压力相容；仍需事件验证。",
            "matched": d_wti == 1 and d_spx == -1 and d_y10 == 1,
            "topics": ["assets", "rates"],
            "evidence": [
                ev("WTI 原油", d_wti),
                ev("标普500", d_spx),
                ev("10Y 收益率", d_y10),
            ],
            "window": win(["WTI", "SPX", "Y10"]),
            "refute": "油价回落、股票企稳或实际需求改善，都可能改变成本冲击的解释。",
        },
    ]


# ── 报警（复用 assets_analysis 的结构报警对）────────────────────────────────


def _alerts() -> list[dict]:
    try:
        from src.assets_analysis import overview as assets_overview

        return assets_overview().get("alerts") or []
    except Exception:  # 数据缺失不阻断今日研判
        return []


def _polymarket() -> dict | None:
    """预测市场锚点：衰退概率 + 地缘热点主题事件（结论层 chip 素材）。

    衰退事件取 data 分类里标题含 "recession" 的 24h 量最大者，概率取其
    24h 量最大市场（主市场；多档事件不会被任意序带错档）；地缘热点取
    geo 分类前 5。无快照返回 None（前端不渲染）。
    """
    from src.polymarket_analysis import display_text, events_matching, snapshot

    snap = snapshot()
    if snap is None:
        return None
    out: dict = {"as_of": snap.get("as_of")}
    rec = events_matching(snap, pattern=r"recession", categories=("data",))
    if rec:
        e = rec[0]
        main = max(
            e.get("markets") or [],
            key=lambda m: m.get("volume24hr") or 0,
            default=None,
        )
        out["recession"] = {
            "title": display_text(e.get("title_zh"), e.get("title")),
            "end_date": e.get("end_date"),
            "prob": main.get("prob_yes") if main else None,
        }
    out["geo_hot"] = [
        {
            "title": display_text(e.get("title_zh"), e.get("title")),
            "end_date": e.get("end_date"),
            "volume24hr": e.get("volume24hr"),
        }
        for e in events_matching(snap, categories=("geo",), exclude_sports=True)[:5]
    ]
    return out


# ── 头版导语（主线与锚点 + 三视角短评）────────────────────────────────────


def _consensus_facts() -> dict | None:
    """读取市场/宏观共识稳定事实（剔除 generated_at，避免穿透 LLM 内容寻址缓存）。"""
    try:
        from src.consensus import compute

        c = compute()
    except Exception:
        return None
    out: dict = {"ref_date": c.get("ref_date")}
    for axis in ("market", "macro"):
        grp = c.get(axis) or {}
        members = []
        for m in grp.get("members") or []:
            subs = [
                {"name": s.get("name"), "value": round(float(s["value"]), 2)}
                for s in (m.get("subs") or [])
                if s.get("value") is not None
            ]
            members.append(
                {
                    "name": m.get("name"),
                    "present": bool(m.get("present")),
                    "vote": m.get("vote"),
                    "subs": subs,
                }
            )
        out[axis] = {
            "state": grp.get("state"),
            "n_on": grp.get("n_on"),
            "n_off": grp.get("n_off"),
            "n_present": grp.get("n_present"),
            "n_members": grp.get("n_members"),
            "members": members,
        }
    return out


def _ai_cycle_facts() -> dict | None:
    """读取 AI 产业周期阶段、三层计数及具体已触发信号名。"""
    try:
        from src.ai_cycle_analysis import generate_ai_cycle_overview

        a = generate_ai_cycle_overview(ROOT)
    except Exception:
        return None
    layers = []
    triggered_names: list[str] = []
    for layer in a.get("layers") or []:
        hits = [
            str(s.get("name"))
            for s in (layer.get("signals") or [])
            if s.get("present") and s.get("triggered") and s.get("name")
        ]
        triggered_names.extend(hits)
        layers.append(
            {
                "name": layer.get("name"),
                "status": layer.get("status"),
                "triggered": layer.get("triggered"),
                "present": layer.get("present"),
                "triggered_signals": hits,
            }
        )
    return {
        "stage": (a.get("stage") or {}).get("label"),
        "triggered_signals": triggered_names,
        "layers": layers,
    }


def _move_latest() -> float | None:
    """读取最新 MOVE 债波指数读数。"""
    df = read_csv_or_empty(ROOT / "data/barchart/volatility_snapshot.csv")
    if df.empty or "MOVE" not in df.columns:
        return None
    s = df["MOVE"].dropna()
    return round(float(s.iloc[-1]), 2) if not s.empty else None


def _member_sub_value(grp: dict | None, sub_prefix: str) -> float | None:
    for m in (grp or {}).get("members") or []:
        for s in m.get("subs") or []:
            if str(s.get("name") or "").startswith(sub_prefix) and s.get("value") is not None:
                return float(s["value"])
    return None


def _alert_label(a: dict) -> str:
    """报警短名（标题「—」之前的类别名，如「债波压制股市」）。"""
    return str(a.get("title") or "").split(" — ")[0]


def _alert_clause(alerts: list[dict]) -> str:
    """报警写进正文的短语：单项点名标题与传导方向，多项点名标题并报项数。"""
    if len(alerts) == 1:
        parts = str(alerts[0].get("title") or "").split(" — ")
        head = f"「{parts[0]}」报警"
        note = parts[1].strip("。 ") if len(parts) > 1 else ""
        return f"{head}（{note}）" if note else head
    labels = "、".join(f"「{_alert_label(a)}」" for a in alerts)
    return f"{labels}{len(alerts)} 项报警"


# 情景失效条件参照的读数：情景键 → (读数名, 取数字段, 单位)
_REFUTE_REFS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "risk-on": (("HY OAS", "hy", "bp"), ("VIX", "vix", "")),
    "risk-off": (("HY OAS", "hy", "bp"), ("VIX", "vix", "")),
    "energy-cost": (("WTI", "wti", ""), ("10Y", "y10", "%")),
}


def _refute_sentence(
    scen: dict,
    *,
    hy: int | None,
    vix: int | None,
    y10: float | None,
    wti: float | None,
) -> str:
    """情景失效条件，附当日参照读数（读者据此判断条件是否已经触发）。"""
    vals = {"hy": hy, "vix": vix, "y10": y10, "wti": wti}
    refs = [
        (name, vals[key], unit)
        for name, key, unit in _REFUTE_REFS.get(str(scen.get("key") or ""), ())
        if vals.get(key) is not None
    ]
    body = str(scen.get("refute") or "").rstrip("。")
    if not refs:
        return f"{body}。"
    cur = "、".join(f"{name} {val:g}{unit}" for name, val, unit in refs)
    return f"{body}（当前 {cur}）。"


def _build_summary_inputs(
    series: dict[str, pd.Series],
    scenarios: list[dict],
    alerts: list[dict],
    polymarket: dict | None,
    cons: dict | None,
    ai_cycle: dict | None,
    move: float | None,
) -> tuple[list[dict], dict]:
    """规则引擎生成 4 段底稿 + 精炼事实集（供无 key 兜底与 LLM 受控改写共用）。"""
    mkt = (cons or {}).get("market") or {}
    mac = (cons or {}).get("macro") or {}
    mkt_state = mkt.get("state") or "数据不足"
    mac_state = mac.get("state") or "数据不足"

    matched = [s for s in scenarios if s.get("matched")]
    warn_alerts = [a for a in alerts if a.get("topics")]

    vix_raw = _member_sub_value(mkt, "VIX 水平")
    if vix_raw is None and "VIX" in series and not series["VIX"].empty:
        vix_raw = float(series["VIX"].iloc[-1])
    # 盘中连续浮点按整数取整，避免 0.01 级抖动每 15 分钟击穿 LLM 内容寻址缓存
    vix = round(vix_raw) if vix_raw is not None else None
    move_int = round(move) if move is not None else None
    hy = (
        round(float(series["HY_OAS"].iloc[-1]))
        if "HY_OAS" in series and not series["HY_OAS"].empty
        else None
    )
    y10 = (
        round(float(series["Y10"].iloc[-1]), 2)
        if "Y10" in series and not series["Y10"].empty
        else None
    )
    slope = _member_sub_value(mkt, "VIX 期限斜率")
    gex = _member_sub_value(mkt, "SPY net_gex")
    wti = (
        round(float(series["WTI"].iloc[-1]), 2)
        if "WTI" in series and not series["WTI"].empty
        else None
    )
    rec_prob = (
        round(float(polymarket["recession"]["prob"]) * 100)
        if polymarket and (polymarket.get("recession") or {}).get("prob") is not None
        else None
    )

    # 第 1 段：今日主线与锚点（情景命中 2 句，无主导情景 1 句）
    head_parts: list[str] = []
    if cons:
        head_parts.append(f"宏观处于「{mac_state}」，盘面共识停在「{mkt_state}」，")
    if matched:
        # 有主导情景时报警归短期交易段，头版只留主线与失效条件，避免两句里堆三件事
        titles = "、".join(s["title"] for s in matched)
        head_parts.append(f"市场围绕「{titles}」定价。")
        head_parts.append(_refute_sentence(matched[0], hy=hy, vix=vix, y10=y10, wti=wti))
    else:
        head_parts.append("近 5 观测暂无主导情景")
        if warn_alerts:
            head_parts[-1] += f"，并伴随{_alert_clause(warn_alerts)}。"
        else:
            head_parts[-1] += "，跨资产相关性保持常态。"
    headline = "".join(head_parts)

    # 第 2 段：中长线权益 / 配置（2 句、≤140 字，需容纳 AI 触发项名与确认门槛）
    long_bits: list[str] = [f"宏观维持「{mac_state}」"]
    if hy is not None:
        long_bits.append(f"HY OAS {hy:.0f}bp")
    if rec_prob is not None:
        long_bits.append(f"衰退定价 {rec_prob:g}%")
    if ai_cycle and ai_cycle.get("stage"):
        trig = ai_cycle.get("triggered_signals") or []
        if trig:
            hits = "、".join(trig[:2])
            long_bits.append(f"AI 处「{ai_cycle['stage']}」（已触发{hits}，未达确认门槛）")
        else:
            long_bits.append(f"AI 处「{ai_cycle['stage']}」")
    long_body = "，".join(long_bits) + "；底仓盯紧缩是否缓和与信用利差是否走扩。"

    # 第 3 段：短期交易 / 节奏（50-80 字）
    short_bits: list[str] = []
    if cons:
        n_all = mkt.get("n_present", 0)
        n_on, n_off = mkt.get("n_on", 0), mkt.get("n_off", 0)
        short_bits.append(f"市场共识「{mkt_state}」（{n_all} 项中 {n_on} 偏多、{n_off} 偏空）")
    if matched:
        short_bits.append(f"主导情景落「{matched[0]['title']}」")
    # 报警一条卡内只点名一次：无主导情景时已在第 1 段点名，这里不再复述
    if warn_alerts and matched:
        names = "、".join(f"「{_alert_label(a)}」" for a in warn_alerts)
        short_bits.append(f"{names}报警未解")
        tail = "；趋势与报警共振解除前控制追单频率。"
    elif warn_alerts:
        tail = "；上述报警解除前控制追单频率。"
    else:
        tail = "；趋势与情景确认前控制追单频率。"
    short_body = ("，".join(short_bits) + tail) if short_bits else tail.lstrip("；")

    # 第 4 段：期权收租 / 对冲（45-70 字）
    opt_bits: list[str] = []
    if vix is not None:
        opt_bits.append(f"VIX {vix}")
    if slope is not None:
        opt_bits.append("期限升水" if slope <= 0 else "期限倒挂")
    if gex is not None:
        opt_bits.append("负 Gamma" if gex < 0 else "正 Gamma")
    if move_int is not None:
        opt_bits.append(f"MOVE {move_int}")
    opt_prefix = "、".join(opt_bits) if opt_bits else "波动率结构待更新"
    opt_body = opt_prefix + "；升水尚在可挑位收租，负 Gamma 叠加债波走高时宜抬高保护权重。"

    sections = [
        {"title": "今日主线", "body": headline},
        {"title": "中长线权益 / 配置", "body": long_body},
        {"title": "短期交易 / 节奏", "body": short_body},
        {"title": "期权收租 / 对冲", "body": opt_body},
    ]

    # 精炼稳定事实集：剔除时间戳、成员连续子读数与相关系数小数，只在结构变化或整数跨档时重算
    stable_cons = (
        {
            axis: {
                "state": grp.get("state"),
                "n_on": grp.get("n_on"),
                "n_off": grp.get("n_off"),
                "n_present": grp.get("n_present"),
                "n_members": grp.get("n_members"),
                "members": [
                    {
                        "name": m.get("name"),
                        "present": bool(m.get("present")),
                        "vote": m.get("vote"),
                    }
                    for m in (grp.get("members") or [])
                ],
            }
            for axis in ("market", "macro")
            if isinstance((grp := cons.get(axis)), dict)
        }
        if cons
        else None
    )
    facts = {
        "latest": {
            "VIX": vix,
            "HY_OAS_bp": hy,
            "Y10_pct": y10,
            "MOVE": move_int,
            "recession_prob_pct": rec_prob,
            "vix_term": ("升水" if slope <= 0 else "倒挂") if slope is not None else None,
            "spy_gamma": ("负 Gamma" if gex < 0 else "正 Gamma") if gex is not None else None,
        },
        "consensus": stable_cons,
        "ai_cycle": ai_cycle,
        "scenarios": [
            {
                "title": s["title"],
                "matched": s["matched"],
                "evidence": s["evidence"],
                "refute": s["refute"],
            }
            for s in scenarios
        ],
        "alerts": [{"title": a.get("title"), "warn": bool(a.get("topics"))} for a in alerts],
    }
    return sections, facts


def _sections_to_summary(sections: list[dict]) -> dict:
    return {
        "headline": sections[0]["body"],
        "views": [{"title": s["title"], "body": s["body"]} for s in sections[1:]],
    }


# ── 统一入口 ────────────────────────────────────────────────────────────────


def generate_daily_brief() -> dict:
    series = _series()
    indicators = _indicators(series)
    scenarios = _scenarios(series)
    alerts = _alerts()
    polymarket = _polymarket()
    cons = _consensus_facts()
    ai_cycle = _ai_cycle_facts()
    move = _move_latest()

    rule_sections, facts = _build_summary_inputs(
        series, scenarios, alerts, polymarket, cons, ai_cycle, move
    )
    llm_out = _llm_generate(rule_sections, facts)
    if llm_out is not None:
        generator = "llm"
        summary = _sections_to_summary(llm_out["sections"])
    elif llm_enabled():
        generator = "rules-fallback"
        summary = _sections_to_summary(rule_sections)
    else:
        generator = "rules"
        summary = _sections_to_summary(rule_sections)

    return {
        "generator": generator,
        "indicators": indicators,
        "scenarios": scenarios,
        "alerts": alerts,
        "polymarket": polymarket,
        "summary": summary,
    }
