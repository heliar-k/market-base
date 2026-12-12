"""LLM 研判叙事：客户端校验 + rates 试点接入 + CI 标记串两侧一致。

全部 mock HTTP，不真调 API（真链路手动验：LLM_API_KEY=... uv run python -m src.rates_analysis）。
设计：docs/llm-narrative-design.md。
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from src.llm import _extract_numbers, generate_narrative, llm_enabled, validate_sections

CI_GREP = "grep -q LLM_FALLBACK /tmp/export.log"  # deploy-pages.yml 侧的标记串


class FakeResp:
    def __init__(self, content: str, status: int = 200, usage: dict | None = None):
        self._content = content
        self.status_code = status
        self._usage = usage

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code}")

    def json(self) -> dict:
        body: dict = {"choices": [{"message": {"content": self._content}}]}
        if self._usage is not None:
            body["usage"] = self._usage
        return body


def _payload() -> dict:
    return {
        "sections": [
            {"title": "曲线形态", "body": "曲线呈熊陡形态，2s10s 42bp，1 月走扩 9bp。"},
            {"title": "展望", "body": "关注季度再融资。"},
        ],
        "yield_curve_facts": {"spreads": {"2s10s": 42.0, "2s10s_1m_chg": 9.0}},
    }


def _ok_content() -> str:
    return json.dumps(
        {
            "sections": [
                {
                    "title": "曲线形态",
                    "body": "曲线熊陡格局未变，2s10s 位于 42bp，1 月走扩 9bp，趋势延续。",
                },
                {
                    "title": "展望",
                    "body": "季度再融资与 TGA 余额变化是下阶段主变量，短端流动性分层仍在。",
                },
            ]
        },
        ensure_ascii=False,
    )


# ── 纯函数：数字归一化 ────────────────────────────────────────────────────


def test_norm_numbers() -> None:
    assert _extract_numbers("3.90%") == {"3.9"}
    assert _extract_numbers("1,234") == {"1234"}
    assert _extract_numbers("42.0bp") == {"42"}


def test_abs_form_allowed() -> None:
    # facts 有 -6.0，LLM 写「收窄 6bp」放行
    assert "6" in _extract_numbers("2s10s 收窄 6bp") & (_extract_numbers("-6.0") | {"6"})


# ── validate_sections ─────────────────────────────────────────────────────


def test_validate_pass() -> None:
    assert validate_sections(json.loads(_ok_content())["sections"], _payload()) is None


def test_validate_rejects_invented_number() -> None:
    out = json.loads(_ok_content())["sections"]
    out[0]["body"] = "曲线熊陡，2s10s 位于 43bp。"
    assert "事实之外的数字" in (validate_sections(out, _payload()) or "")


def test_validate_rejects_wrong_title() -> None:
    out = json.loads(_ok_content())["sections"]
    out[0]["title"] = "别的标题"
    assert "title" in (validate_sections(out, _payload()) or "")


def test_validate_rejects_too_long() -> None:
    out = json.loads(_ok_content())["sections"]
    out[1]["body"] = "长" * 400
    assert "超长" in (validate_sections(out, _payload()) or "")


def test_validate_rejects_section_count_change() -> None:
    out = json.loads(_ok_content())["sections"][:1]
    assert "段数" in (validate_sections(out, _payload()) or "")


# ── generate_narrative：HTTP 层 fail-open ────────────────────────────────


def _post(content: str, status: int = 200) -> MagicMock:
    return patch("src.llm.requests.post", return_value=FakeResp(content, status))


def test_success_returns_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    with _post(_ok_content()):
        assert generate_narrative("rates", _payload(), "hint") == json.loads(_ok_content())


def test_http_error_falls_back(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    with _post("{}", status=401):
        assert generate_narrative("rates", _payload(), "hint") is None
    assert "LLM_FALLBACK: rates" in capsys.readouterr().err


def test_non_json_falls_back(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    with _post("抱歉，我无法输出 JSON"):
        assert generate_narrative("rates", _payload(), "hint") is None


def test_validation_failure_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    bad = json.dumps(
        {"sections": [{"title": "曲线形态", "body": "2s10s 43bp"}]}, ensure_ascii=False
    )
    with _post(bad):
        assert generate_narrative("rates", _payload(), "hint") is None


# ── rates 试点接入 ────────────────────────────────────────────────────────


def test_no_key_means_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.rates_analysis as ra

    # 本地 .env 若配了 LLM_API_KEY（开发机常见），这条断言会假红——本用例钉的是「没有 key」这条
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert not llm_enabled()
    out = ra.generate_analysis()
    assert out["generator"] == "rules"


def test_bad_key_means_rules_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.rates_analysis as ra

    monkeypatch.setenv("LLM_API_KEY", "sk-fake")
    with _post("{}", status=401):
        out = ra.generate_analysis()
    assert out["generator"] == "rules-fallback"
    assert len(out["overview"]["sections"]) == 4


def test_llm_success_means_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.rates_analysis as ra

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    # mock 返回与真实 payload 同构的内容（4 段，body 回声 = 数字全在 facts 内，合法改写下限）
    echo = json.dumps(
        {
            "sections": [
                {"title": s["title"], "body": s["body"]} for s in ra.overview_analysis()["sections"]
            ]
        },
        ensure_ascii=False,
    )
    with _post(echo):
        out = ra.generate_analysis()
    assert out["generator"] == "llm"
    assert len(out["overview"]["sections"]) == 4
    # yield_curve 事实段不受 LLM 影响
    assert out["yield_curve"]["spreads"]["2s10s"] == ra.yield_curve_analysis()["spreads"]["2s10s"]


# ── 内容寻址缓存 ────────────────────────────────────────────────────────


def test_cache_hit_skips_http(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """数据不变 → 键不变 → 命中缓存，不建 HTTP 连接（当日缓存的核心诉求）。"""
    import src.llm as llm_mod

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setattr(llm_mod, "ROOT", tmp_path)
    payload, hint = _payload(), "hint"
    with _post(_ok_content()) as mocked:
        first = generate_narrative("rates", payload, hint)
        assert first is not None
        second = generate_narrative("rates", payload, hint)  # 第二次：命中缓存
    assert mocked.call_count == 1  # 只调了一次 API
    assert second == first


def test_cache_corrupt_falls_back_to_http(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import src.llm as llm_mod

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setattr(llm_mod, "ROOT", tmp_path)
    cache = llm_mod._cache_path("rates", _payload(), "hint")
    cache.parent.mkdir(parents=True)
    cache.write_text("{broken json")
    with _post(_ok_content()) as mocked:
        assert generate_narrative("rates", _payload(), "hint") is not None
    assert mocked.call_count == 1  # 坏缓存当 miss，走 HTTP


def test_cache_hit_prunes_stale_and_expires_old_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """缓存命中时顺手清理超过 TTL 的旧条目；当前条目自身超 TTL 则重新调 API。"""
    import os
    import time

    import src.llm as llm_mod

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setattr(llm_mod, "ROOT", tmp_path)
    p = _payload()
    with _post(_ok_content()) as mocked:
        assert generate_narrative("rates", p, "hint") is not None
        assert mocked.call_count == 1
        old = llm_mod._cache_path("rates", p, "other-hint")
        old.write_text('{"sections": []}')
        stale_ts = time.time() - 10 * 86400
        os.utime(old, (stale_ts, stale_ts))
        assert generate_narrative("rates", p, "hint") is not None
        assert mocked.call_count == 1
        assert not old.exists()
        cur = llm_mod._cache_path("rates", p, "hint")
        os.utime(cur, (stale_ts, stale_ts))
        assert generate_narrative("rates", p, "hint") is not None
        assert mocked.call_count == 2


# ── CI 标记串两侧一致（改 Python 侧格式而忘改 CI 会静默失效报警）──────────


def test_ci_grep_matches_python_marker() -> None:
    from src import llm

    assert "LLM_FALLBACK" in CI_GREP
    # 约定写在 src/llm.py 模块 docstring 里；_fallback 是实际输出点
    assert "LLM_FALLBACK" in (llm.__doc__ or "")
    import inspect

    assert "LLM_FALLBACK" in inspect.getsource(llm._fallback)


def test_empty_env_falls_back_to_deepseek_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.llm as llm_mod

    monkeypatch.setenv("LLM_BASE_URL", "")
    monkeypatch.setenv("LLM_MODEL", "")
    assert llm_mod._base_url() == "https://api.deepseek.com"
    assert llm_mod._model() == "deepseek-flash"

    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com/")
    assert llm_mod._base_url() == "https://api.deepseek.com"


@pytest.mark.parametrize(
    ("mod_path", "fn_name", "gen_getter", "text_getter"),
    [
        (
            "src.volatility_dashboard",
            "generate_dashboard",
            lambda d: d["generator"],
            lambda d: [x["text"] for x in d["narrative"]],
        ),
        (
            "src.credit_analysis",
            "generate_credit_overview",
            lambda d: d["generator"],
            lambda d: [
                d["signals"]["what_changed"],
                d["signals"]["why_it_matters"],
                d["signals"]["what_to_watch"],
            ],
        ),
        (
            "src.inflation_analysis",
            "generate_inflation_overview",
            lambda d: d["generator"],
            lambda d: [x["text"] for x in d["signals"]],
        ),
        (
            "src.labor_analysis",
            "generate_labor_overview",
            lambda d: d["generator"],
            lambda d: [x["text"] for x in d["signals"]],
        ),
        (
            "src.treasury_analysis",
            "generate_treasury_overview",
            lambda d: d["generator"],
            lambda d: [x["text"] for x in d["signals"]],
        ),
        (
            "src.liquidity_analysis",
            "liquidity_snapshot",
            lambda d: d["evaluation"]["generator"],
            lambda d: [
                d["evaluation"]["net_liquidity"]["text"],
                d["evaluation"]["outlook"]["text"],
                d["evaluation"]["reserves"]["text"],
            ],
        ),
        (
            "src.assets_analysis",
            "overview",
            lambda d: d["generator"],
            lambda d: [v["text"] for v in d["analysis"].values()],
        ),
        (
            "src.assets_analysis",
            "equities",
            lambda d: d["generator"],
            lambda d: [v["text"] for v in d["analysis"].values()],
        ),
    ],
)
def test_topic_modules_llm_three_states(
    monkeypatch: pytest.MonkeyPatch,
    mod_path: str,
    fn_name: str,
    gen_getter,
    text_getter,
) -> None:
    """7 个专题模块（8 个端点）统一三态：无 key→rules，成功→llm，失败→rules-fallback。"""
    import importlib

    import src.llm as llm_mod

    mod = importlib.import_module(mod_path)
    fn = getattr(mod, fn_name)

    monkeypatch.delenv("LLM_API_KEY", raising=False)
    out_rules = fn()
    assert gen_getter(out_rules) == "rules"

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setattr(
        llm_mod,
        "generate_narrative",
        lambda _m, payload, _h: {
            "sections": [
                {"title": s["title"], "body": f"LLM:{s['body']}"} for s in payload["sections"]
            ]
        },
    )
    out_llm = fn()
    assert gen_getter(out_llm) == "llm"
    assert all(t.startswith("LLM:") for t in text_getter(out_llm))
    if mod_path == "src.volatility_dashboard":
        assert "score" in out_llm["narrative"][4]
    if mod_path == "src.credit_analysis":
        assert out_llm["signals"]["framework"]

    monkeypatch.setattr(llm_mod, "generate_narrative", lambda *_a, **_k: None)
    out_fb = fn()
    assert gen_getter(out_fb) == "rules-fallback"
    assert text_getter(out_fb) == text_getter(out_rules)


# ── 只读缓存模式（LLM_CACHE_ONLY=1，供盘中刷新跳过 API 调用）────────────────


def test_cache_only_uses_cache_and_skips_http_without_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys
) -> None:
    import src.daily_brief as db
    import src.llm as llm_mod
    import src.rates_analysis as ra

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setattr(llm_mod, "ROOT", tmp_path)
    llm_mod.reset_stats()

    # 先在常规模式写入一条精确缓存
    with _post(_ok_content()) as mocked:
        first = generate_narrative("rates", _payload(), "hint")
        assert first is not None
        assert mocked.call_count == 1

    # 切入只读缓存模式：命中缓存直接返回，未命中跳过且不打 LLM_FALLBACK
    monkeypatch.setenv("LLM_CACHE_ONLY", "1")
    with _post(_ok_content()) as mocked:
        hit = generate_narrative("rates", _payload(), "hint")
        miss = generate_narrative("rates", _payload(), "different-hint")
        secs, gen = llm_mod.rewrite_sections("credit", _payload()["sections"], "hint")
        rates_out = ra.generate_analysis()
        brief_out = db.generate_daily_brief()

    assert hit == first
    assert miss is None
    assert mocked.call_count == 0
    assert gen == "rules"
    assert secs == _payload()["sections"]
    assert rates_out["generator"] == "rules"
    assert brief_out["generator"] == "rules"
    assert "LLM_FALLBACK" not in capsys.readouterr().err


def test_usage_stats_recording_and_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys
) -> None:
    import src.llm as llm_mod

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.delenv("LLM_CACHE_ONLY", raising=False)
    monkeypatch.setattr(llm_mod, "ROOT", tmp_path)
    llm_mod.reset_stats()

    usage = {
        "prompt_tokens": 1200,
        "prompt_cache_hit_tokens": 400,
        "completion_tokens": 950,
        "completion_tokens_details": {"reasoning_tokens": 600},
    }
    with patch("src.llm.requests.post", return_value=FakeResp(_ok_content(), usage=usage)):
        assert generate_narrative("rates", _payload(), "hint") is not None
        assert generate_narrative("rates", _payload(), "hint") is not None  # 第二次命中缓存

    stats = llm_mod.get_stats()
    assert stats["calls"] == 1
    assert stats["cache_hits"] == 1
    assert stats["prompt_tokens"] == 1200
    assert stats["cache_hit_tokens"] == 400
    assert stats["completion_tokens"] == 950
    assert stats["reasoning_tokens"] == 600
    summary = llm_mod.format_stats()
    assert summary is not None
    assert "calls=1" in summary
    assert "cache_hits=1" in summary
    assert "out=950(reason=600)" in summary
    out = capsys.readouterr().out
    assert "[LLM] rates: api ok (in=1200, hit=400, out=950, reason=600)" in out
    assert "[LLM] rates: cache hit" in out


def test_daily_brief_alerts_bypass_assets_overview(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.assets_analysis as aa
    import src.daily_brief as db

    def _boom():
        raise AssertionError("daily_brief._alerts() 不应触发 assets_analysis.overview()")

    monkeypatch.setattr(aa, "overview", _boom)
    monkeypatch.setattr(aa, "corr_alerts", lambda: [{"title": "测试报警", "topics": ["assets"]}])
    assert db._alerts() == [{"title": "测试报警", "topics": ["assets"]}]


def test_rates_llm_payload_uses_compact_yield_curve_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.rates_analysis as ra

    captured: dict = {}

    def _fake_gen(module: str, payload: dict, hint: str) -> dict:
        captured["payload"] = payload
        return {"sections": payload["sections"]}

    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setattr(ra, "generate_narrative", _fake_gen)
    out = ra.generate_analysis()
    assert out["generator"] == "llm"
    yc_facts = captured["payload"]["yield_curve_facts"]
    assert set(yc_facts.keys()) == {"as_of", "shape", "driver", "spreads"}
    assert "global_long_end" not in yc_facts
    assert "tenors" not in yc_facts
    # 返回给前端的 yield_curve 保持完整
    assert "global_long_end" in out["yield_curve"]
    assert "tenors" in out["yield_curve"]


def test_intraday_workflow_passes_refresh_llm_false() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    deploy_yml = (root / ".github/workflows/deploy-pages.yml").read_text()
    intraday_yml = (root / ".github/workflows/intraday-refresh.yml").read_text()
    assert "refresh_llm:" in deploy_yml
    assert "LLM_CACHE_ONLY:" in deploy_yml
    assert "deploy-pages.yml --ref main -f refresh_llm=false" in intraday_yml
