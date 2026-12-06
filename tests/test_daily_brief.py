"""daily_brief 规则引擎测试（时效分组 / 三情景规则匹配 / 变化方向）。"""

import pandas as pd

from src import daily_brief as db


def _mk_series(vals: list[float], start: str = "2026-01-05") -> pd.Series:
    idx = pd.date_range(start, periods=len(vals), freq="D")
    return pd.Series(vals, index=idx, dtype=float)


class TestIndicators:
    def test_indicators_missing_series(self):
        d = db._indicators({})
        assert d["as_of"] is None
        assert d["groups"] == {}

    def test_indicators_groups_and_as_of(self):
        s = {
            "SPX": _mk_series([100.0, 101.0], start="2026-01-05"),
            "Y10": _mk_series([4.0, 4.1], start="2026-01-07"),
        }
        d = db._indicators(s)
        assert d["as_of"] == "2026-01-08"
        assert d["groups"]["资产"] == "2026-01-06"
        assert d["groups"]["利率/利差"] == "2026-01-08"
        assert "流动性" not in d["groups"]


class TestScenarios:
    def _base(self) -> dict[str, pd.Series]:
        up = [100 + i for i in range(7)]  # 7 天上行
        down = [100 - i for i in range(7)]
        return {
            "SPX": _mk_series(up),
            "HY_OAS": _mk_series(down),
            "VIX": _mk_series(down),
            "WTI": _mk_series(up),
            "Y10": _mk_series(up),
        }

    def test_risk_on_hit(self):
        sc = {s["key"]: s for s in db._scenarios(self._base())}
        assert sc["risk-on"]["matched"] is True
        assert sc["risk-off"]["matched"] is False

    def test_risk_off_hit(self):
        series = self._base()
        series["SPX"] = _mk_series([100 - i for i in range(7)])  # 股跌
        series["HY_OAS"] = _mk_series([100 + i for i in range(7)])  # 利差走扩
        sc = {s["key"]: s for s in db._scenarios(series)}
        assert sc["risk-off"]["matched"] is True

    def test_energy_hit(self):
        series = self._base()
        series["SPX"] = _mk_series([100 - i for i in range(7)])
        sc = {s["key"]: s for s in db._scenarios(series)}  # 油涨 + 股跌 + 10Y 上行
        assert sc["energy-cost"]["matched"] is True

    def test_common_window(self):
        series = self._base()
        # SPX 起点更晚但与 HY 有共同覆盖 → 起点取最晚、终点取最早
        series["SPX"] = _mk_series([100.0] * 6, start="2026-01-09")
        w = db._window(series, ["SPX", "HY_OAS"])
        assert w == ("2026-01-09", "2026-01-11")

    def test_window_no_overlap(self):
        series = self._base()
        series["SPX"] = _mk_series([100.0] * 6, start="2026-01-20")  # 与 HY 不重叠
        assert db._window(series, ["SPX", "HY_OAS"]) is None

    def test_window_insufficient(self):
        assert db._window({"SPX": _mk_series([1.0])}, ["SPX"]) is None

    def test_dir_flat(self):
        assert db._dir(_mk_series([5.0] * 8)) == 0


class TestEntry:
    def test_generate_runs_on_real_data(self, monkeypatch):
        # 锁定无 key 时的规则引擎路径，不受本机 .env 的 LLM_API_KEY 影响
        monkeypatch.delenv("LLM_API_KEY", raising=False)
        out = db.generate_daily_brief()
        assert out["generator"] == "rules"
        assert "groups" in out["indicators"]
        assert len(out["scenarios"]) == 3
        assert all("matched" in s for s in out["scenarios"])
        assert out["summary"]["headline"]
        assert [v["title"] for v in out["summary"]["views"]] == [
            "中长线权益 / 配置",
            "短期交易 / 节奏",
            "期权收租 / 对冲",
        ]

    def test_generate_uses_llm_when_enabled(self, monkeypatch):
        monkeypatch.setenv("LLM_API_KEY", "sk-test")

        def _fake_llm(rule_sections, facts):
            return {
                "sections": [
                    {"title": s["title"], "body": f"LLM:{s['body']}"} for s in rule_sections
                ]
            }

        monkeypatch.setattr(db, "_llm_generate", _fake_llm)
        out = db.generate_daily_brief()
        assert out["generator"] == "llm"
        assert out["summary"]["headline"].startswith("LLM:")
        assert len(out["summary"]["views"]) == 3
        assert all(v["body"].startswith("LLM:") for v in out["summary"]["views"])

    def test_generate_marks_rules_fallback_when_llm_fails(self, monkeypatch):
        monkeypatch.setenv("LLM_API_KEY", "sk-test")
        monkeypatch.setattr(db, "_llm_generate", lambda *_a, **_k: None)
        out = db.generate_daily_brief()
        assert out["generator"] == "rules-fallback"
        assert out["summary"]["headline"]
        assert len(out["summary"]["views"]) == 3

    def test_summary_inputs_ignore_minor_intraday_jitter(self):
        """盘中微小浮点波动（不跨整数档且不翻票）不应改变规则底稿与事实哈希。"""
        s_base = {
            "HY_OAS": _mk_series([348.1, 348.2]),
            "Y10": _mk_series([4.25, 4.25]),
            "VIX": _mk_series([21.6, 21.7]),
        }
        scens = [
            {"title": "能源成本压力", "matched": True, "evidence": ["x"], "refute": "若油价回落"}
        ]
        cons1 = {
            "market": {
                "state": "分歧",
                "n_on": 2,
                "n_off": 3,
                "n_present": 6,
                "n_members": 6,
                "members": [
                    {
                        "name": "波动率",
                        "present": True,
                        "vote": "on",
                        "subs": [
                            {"name": "VIX 水平", "value": 21.62},
                            {"name": "VIX 期限斜率", "value": -0.82},
                        ],
                    },
                    {
                        "name": "期权结构",
                        "present": True,
                        "vote": "off",
                        "subs": [{"name": "SPY net_gex", "value": -1.1}],
                    },
                ],
            },
            "macro": {
                "state": "确认紧缩",
                "n_on": 0,
                "n_off": 3,
                "n_present": 6,
                "n_members": 6,
                "members": [],
            },
        }
        cons2 = {
            **cons1,
            "market": {
                **cons1["market"],
                "members": [
                    {
                        "name": "波动率",
                        "present": True,
                        "vote": "on",
                        "subs": [
                            {"name": "VIX 水平", "value": 22.38},
                            {"name": "VIX 期限斜率", "value": -0.65},
                        ],
                    },
                    {
                        "name": "期权结构",
                        "present": True,
                        "vote": "off",
                        "subs": [{"name": "SPY net_gex", "value": -1.4}],
                    },
                ],
            },
        }
        a1 = [{"title": "原油-美股强负相关", "text": "相关性 = -0.27", "topics": ["assets"]}]
        a2 = [{"title": "原油-美股强负相关", "text": "相关性 = -0.29", "topics": ["assets"]}]
        pm1 = {"recession": {"prob": 0.421}}
        pm2 = {"recession": {"prob": 0.424}}
        sec1, f1 = db._build_summary_inputs(s_base, scens, a1, pm1, cons1, None, 90.12)
        sec2, f2 = db._build_summary_inputs(s_base, scens, a2, pm2, cons2, None, 90.44)
        assert sec1 == sec2
        assert f1 == f2
        assert f1["latest"]["VIX"] == 22
        assert f1["latest"]["MOVE"] == 90
        assert "subs" not in f1["consensus"]["market"]["members"][0]


class TestHeadline:
    """第 1 段：无主导情景只写 1 句、报警点名、情景命中的证伪条件带读数。"""

    _CONS = {
        "market": {
            "state": "分歧",
            "n_on": 2,
            "n_off": 3,
            "n_present": 6,
            "n_members": 6,
            "members": [],
        },
        "macro": {
            "state": "确认紧缩",
            "n_on": 0,
            "n_off": 3,
            "n_present": 6,
            "n_members": 6,
            "members": [],
        },
    }

    def _series(self) -> dict[str, pd.Series]:
        return {
            "HY_OAS": _mk_series([360.0, 350.0, 348.0]),
            "Y10": _mk_series([5.0, 5.05, 5.08]),
            "VIX": _mk_series([28.0, 25.0, 22.0]),
            "WTI": _mk_series([60.0, 61.0, 62.0]),
        }

    def test_no_match_drops_refute_and_names_alert(self):
        alerts = [{"title": "债波压制股市 — 利率波动向权益传染", "topics": ["vol"]}]
        secs, _ = db._build_summary_inputs(self._series(), [], alerts, None, self._CONS, None, 90.0)
        head = secs[0]["body"]
        assert "「债波压制股市」报警（利率波动向权益传染）" in head
        assert "若" not in head
        assert "1 项" not in head

    def test_matched_scenario_appends_reading_refs(self):
        scen = {
            "key": "risk-off",
            "title": "风险压力扩散",
            "matched": True,
            "evidence": ["x"],
            "refute": "若信用保持稳定、波动率回落，调整可能仍是局部估值或仓位变化。",
        }
        secs, _ = db._build_summary_inputs(self._series(), [scen], [], None, self._CONS, None, 90.0)
        head = secs[0]["body"]
        assert "市场围绕「风险压力扩散」定价" in head
        assert "（当前 HY OAS 348bp、VIX 22）" in head
        assert "报警" not in head

    def test_short_section_does_not_repeat_alert_when_no_match(self):
        alerts = [{"title": "债波压制股市 — 利率波动向权益传染", "topics": ["vol"]}]
        secs, _ = db._build_summary_inputs(self._series(), [], alerts, None, self._CONS, None, 90.0)
        # 报警已在第 1 段点名，短期段只回指，不复述名称
        assert "债波压制股市" in secs[0]["body"]
        assert "债波压制股市" not in secs[2]["body"]
        assert "上述报警解除前" in secs[2]["body"]

    def test_short_section_names_alert_when_scenario_matched(self):
        alerts = [{"title": "债波压制股市 — 利率波动向权益传染", "topics": ["vol"]}]
        scen = {
            "key": "risk-off",
            "title": "风险压力扩散",
            "matched": True,
            "evidence": ["x"],
            "refute": "若信用保持稳定、波动率回落，调整可能仍是局部估值或仓位变化。",
        }
        secs, _ = db._build_summary_inputs(
            self._series(), [scen], alerts, None, self._CONS, None, 90.0
        )
        assert "债波压制股市" not in secs[0]["body"]
        assert "「债波压制股市」报警未解" in secs[2]["body"]
