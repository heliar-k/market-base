"""前端约定防漂移测试（ADR-0003 迁移收尾后存续部分）。

机器退役、约定存活（工单 #18）：sync_pages_head 模板机器随 32 页全迁 .astro
删除，head 样板由 TopicLayout.astro 构建期渲染。本文件只保校验「约定」的用例：
- public/ 只剩 SPA 壳、专题页以 .astro 存续 → test_public_is_spa_shell_only
- SITE_NAV 里的每个 page 都要有对应页面 → test_site_nav_pages_exist
- 每个 '/….html' 链接都要有 _redirects 重写行 → test_html_links_have_redirects
- 导航消费方不得自带页路径清单 → test_nav_consumers_read_site_nav
- 「数据截至」文案只能由 R.asOf 组装 → test_as_of_*
- 页头时效标签段数上限（只放 Section 级数据源）→ test_as_of_segments_capped
- echarts-theme.js 先于 rates-common.js 加载 → test_echarts_theme_before_rates_common
- echarts 改 defer 后必须有登记与 DCL 补画，DCL 后缺 echarts 要在就地报错
  → test_echarts_loaded_defer_with_queue / test_mkchart_queue_and_fail_paths
- 脚本语法（is:inline 不打包）→ test_all_js_files_parse / test_inline_scripts_parse
- 静态小节一律 Section 组件 → test_static_sections_use_section_component
- 页脚「本页」行只走 slot + R.foot，来源术语只用「数据源」
  → test_pages_own_one_foot_slot / test_foot_text_only_via_r_foot
  / test_page_level_source_term_is_data_source
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
STATIC = FRONTEND / "public"
# ADR-0005：SPA 壳从 public/index.html 挪到 public/app/index.html（/ 整页重定向到 /daily/）
SPA_ENTRY = STATIC / "app" / "index.html"
# 32 个专题页 .astro 源（build 产同路径 HTML）；head/顶栏样板唯一来源 = TopicLayout
ASTRO_PAGES = FRONTEND / "src" / "pages"
TOPIC_LAYOUT = FRONTEND / "src" / "layouts" / "TopicLayout.astro"


def test_public_is_spa_shell_only() -> None:
    """收缩完成态（工单 #18）：public/ 仅 SPA 壳与共享资源，专题页 HTML 零残留。"""
    html = {p for p in STATIC.rglob("*.html")}
    assert html == {SPA_ENTRY}, f"public/ 混入专题页 HTML 残留：{sorted(html - {SPA_ENTRY})}"
    astro = list(ASTRO_PAGES.rglob("*.astro"))
    assert len(astro) >= 30, f"专题页 .astro 源异常偏少：{len(astro)}"


def test_pages_headers_declares_json_for_extensionless_api() -> None:
    """无扩展名 API 默认 octet-stream，Pages 不压缩；_headers 必须声明 JSON 才能 gzip。"""
    lines = [
        ln.strip()
        for ln in (STATIC / "_headers").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    assert lines[0] == "/api/*"
    assert "Content-Type: application/json" in lines


@pytest.mark.parametrize("src", [TOPIC_LAYOUT, SPA_ENTRY], ids=["TopicLayout.astro", "index.html"])
def test_echarts_theme_before_rates_common(src: Path) -> None:
    """echarts-theme.js 先于 rates-common.js（同步加载、顺序敏感）。
    .astro 页的 head 由 TopicLayout 统一渲染 → 校验 Layout 源一次覆盖
    32 页；SPA 壳另算。"""
    text = src.read_text(encoding="utf-8")
    theme = text.find('src="/js/echarts-theme.js"')
    common = text.find('src="/js/rates-common.js"')
    assert theme != -1, f"{src.relative_to(ROOT)} 缺 echarts-theme.js"
    if common != -1:
        assert theme < common, f"{src.relative_to(ROOT)} 加载顺序颠倒"


def test_echarts_loaded_defer_with_queue() -> None:
    """echarts（1 MB 解压）在 head 同步加载会阻塞 HTML 解析：实测 150ms RTT 下
    FCP 924ms → 628ms。改 defer 后页面可能在它执行前就调 mkChart，
    rates-common 必须入队、并在 DOMContentLoaded 补画，否则图静默不画。"""
    layout = TOPIC_LAYOUT.read_text(encoding="utf-8")
    assert '<script is:inline defer src="/vendor/echarts.min.js">' in layout, (
        "TopicLayout 的 echarts 退回同步加载"
    )
    rc = (STATIC / "js" / "rates-common.js").read_text(encoding="utf-8")
    assert "R._pendingCharts.set(id, option)" in rc, "mkChart 不再登记待画的图"
    assert "window.addEventListener('DOMContentLoaded'" in rc, "补画没有挂在 DOMContentLoaded 上"
    assert "R._dclFired = true;" in rc, "DCL 标志未置位，mkChart 分不出「等补画」与「加载失败」"
    assert "R._flushCharts()" in rc, "_flushCharts 从未被调用"


MKCHART_PROBE = """
globalThis.window = { addEventListener() {} };
globalThis.document = {
  getElementById: () => ({ classList: { add() {}, remove() {} }, innerHTML: '' }),
};
__COMMON__
const draw = () => R.mkChart('chart-x', () => ({ series: [] }));
if (process.argv[2] === 'before-dcl') {
  if (draw() !== null) throw new Error('DCL 之前调 mkChart 应返回 null');
  if (R._pendingCharts.size !== 1) throw new Error('未登记到 _pendingCharts');
} else {
  R._dclFired = true;
  let threw = false;
  try { draw(); } catch (e) { threw = true; }
  if (!threw) throw new Error('DCL 之后缺 echarts 必须就地报错');
  if (R._pendingCharts.size !== 0) throw new Error('加载失败不该当成待画的图入队');
}
"""


@pytest.mark.parametrize("state", ["before-dcl", "after-dcl"], ids=["DCL 之前入队", "DCL 之后报错"])
def test_mkchart_queue_and_fail_paths(state: str, tmp_path: Path) -> None:
    """mkChart 在 echarts 未就绪时的两条路：DCL 之前登记、由 _flushCharts 补画；
    DCL 之后仍缺 echarts 说明 defer 脚本加载失败，不会再有第二次补画机会，
    必须就地抛错 —— 否则骨架屏永久停在「正在加载」、控制台无声。
    不能用 document.readyState 判：它解析完就变 interactive，defer 脚本在其后才执行。"""
    if shutil.which("node") is None:
        pytest.skip("无 node，跳过 mkChart 行为检查")
    src = MKCHART_PROBE.replace(
        "__COMMON__", (STATIC / "js" / "rates-common.js").read_text(encoding="utf-8")
    )
    script = tmp_path / "probe.js"
    script.write_text(src, encoding="utf-8")
    r = subprocess.run(
        ["node", str(script), state], capture_output=True, text=True, encoding="utf-8"
    )
    assert r.returncode == 0, r.stderr[:400]


@pytest.mark.parametrize("src", [TOPIC_LAYOUT, SPA_ENTRY], ids=["TopicLayout.astro", "index.html"])
def test_ai_context_before_ai_chat(src: Path) -> None:
    """ai-context.js 是经典同步脚本，页面 inline 脚本与 ai-chat.js 的 module 都依赖它：
    排在 ai-chat.js 之后 → declare 时 window.AICtx 不存在，页面静默不声明
    （模型又回到“读不到”的状态，且控制台一声不响）。"""
    text = src.read_text(encoding="utf-8")
    ctx = text.find('src="/js/ai-context.js"')
    chat = text.find('src="/js/ai-chat.js"')
    assert ctx != -1, f"{src.relative_to(ROOT)} 缺 ai-context.js"
    assert chat != -1, f"{src.relative_to(ROOT)} 缺 ai-chat.js"
    assert ctx < chat, f"{src.relative_to(ROOT)} 里 ai-context.js 必须排在 ai-chat.js 之前"


def _site_nav_js() -> str:
    return (STATIC / "js" / "site-nav.js").read_text(encoding="utf-8")


def _nav_pages() -> list[str]:
    return re.findall(r"page: '(/[^']+)'", _site_nav_js())


def test_site_nav_pages_exist() -> None:
    """SITE_NAV 里的每个 page 都要有对应页面（public HTML 或已迁移的 .astro 源）。"""
    assert _nav_pages(), "site-nav.js 里没解析到任何 page"
    for page in _nav_pages():
        rel = page.strip("/")
        target = STATIC / rel if Path(rel).suffix else STATIC / rel / "index.html"
        astro = ASTRO_PAGES / (
            rel[:-5] + ".astro" if rel.endswith(".html") else rel + "/index.astro"
        )
        assert target.exists() or astro.exists(), f"SITE_NAV 指向不存在的页面：{page}"


def _html_links_in_frontend() -> set[str]:
    """前端源码里所有字面量形式的 '/….html' 链接（SITE_NAV 条目与页内跳转）。"""
    found: set[str] = set()
    sources = [
        *sorted(ASTRO_PAGES.rglob("*.astro")),
        *sorted((STATIC / "js").glob("*.js")),
        SPA_ENTRY,
    ]
    for src in sources:
        found |= set(
            re.findall(r"""['"](/[A-Za-z0-9/_-]*\.html)['"]""", src.read_text(encoding="utf-8"))
        )
    # public/ 下真实存在的同名文件不需要重写（如 SPA 壳 /index.html）
    return {p for p in found if not (STATIC / p.lstrip("/")).is_file()}


def _redirect_sources() -> set[str]:
    """_redirects 里的源路径（跳过注释与空行）。"""
    lines = (STATIC / "_redirects").read_text(encoding="utf-8").splitlines()
    return {parts[0] for ln in lines if (parts := ln.split()) and not ln.lstrip().startswith("#")}


def test_html_links_have_redirects() -> None:
    """每个 '/….html' 链接都要有 _redirects 重写行（#26）。

    产物是 directory 路由（Astro `format: 'directory'`），而 SITE_NAV 与页内跳转都带
    `.html` 后缀（共享 JS 硬闸不可改），两者靠 `frontend/public/_redirects` 里手写的
    `.html → 目录页 200` 对上。新子页漏一行即静默 404，而
    `test_site_nav_pages_exist` 只看页面文件存在、看不见重写表。

    反向验法：手工删掉 `_redirects` 任意一行 → 本测试红并指名失去重写的链接。
    不查孤儿（重写行 ⊃ 链接集之外的）：重写也可能服务外部入站链接（冻结备份站、
    书签），孤儿不是错误。"""
    links, redirects = _html_links_in_frontend(), _redirect_sources()
    assert links, "前端源码里没解析到任何 '.html' 链接（改写法了？）"
    missing = sorted(links - redirects)
    assert not missing, f"以下 '.html' 链接缺 _redirects 重写行，线上会静默 404：{missing}"


def test_nav_consumers_read_site_nav() -> None:
    """SPA 宏观视图不得自带页路径清单（SITE_NAV 唯一数据源）。
    专题页顶栏 Tab 已由 TopicLayout 构建期渲染，nav.js 随工单 #18 退役。"""
    pages = _nav_pages()
    assert pages
    text = (STATIC / "js" / "macro-view.js").read_text(encoding="utf-8")
    assert "import { SITE_NAV" in text, "macro-view.js 未 import SITE_NAV"
    hardcoded = [p for p in pages if f"'{p}'" in text]
    assert not hardcoded, f"macro-view.js 里仍有硬编码专题路径：{hardcoded}"


def test_as_of_text_only_via_r_asof() -> None:
    """「数据截至」文案只能由 R.asOf 组装（rates-common.js 是唯一出处）。

    管辖 SPA 壳、全部 .astro 页（island 脚本同样不得手写）与 **共享 JS**
    —— 旧版只扫 index.html + .astro，cross-correlation.js 里
    手写 `textContent = '数据截至 …'` 全漏（2026-10 补）。逐行匹，不把隔行的
    `textContent =` 与注释里的「数据截至」误拼成一条。
    """
    offenders = []
    sources = [
        SPA_ENTRY,
        *sorted(ASTRO_PAGES.rglob("*.astro")),
        *sorted((STATIC / "js").glob("*.js")),
    ]
    for page in sources:
        for ln in page.read_text(encoding="utf-8").splitlines():
            if re.search(r"textContent\s*=\s*[^;]*数据截至", ln):
                offenders.append(f"{page.relative_to(ROOT)}:{ln.strip()[:60]}")
                break
    assert not offenders, f"手写时效标签文案，请改 R.asOf(...)：{offenders}"


def test_as_of_formatter_present() -> None:
    """R.asOf / R.setAsOf / R.asMonth 存在，每页确有调用（防 formatter 被删空）。"""
    js = (STATIC / "js" / "rates-common.js").read_text(encoding="utf-8")
    assert "asOf(src)" in js and "setAsOf(src)" in js and "asMonth" in js
    # 404 页套 TopicLayout（共用主题/顶栏）但无数据源，页头时效槽恒空 → 不计入
    astro_pages = sorted(p for p in ASTRO_PAGES.rglob("*.astro") if p.name != "404.astro")
    used = sum(
        1 for p in astro_pages if re.search(r"R\.(?:set)?AsOf\(", p.read_text(encoding="utf-8"))
    )
    assert used == len(astro_pages), (
        f"仅 {used}/{len(astro_pages)} 个专题页用 R.setAsOf/R.asOf 组装时效标签"
    )


# 页头 `re-as-of` 是「整页第一数据源」的坐标，不是条目级时效的清单。
# 2026-10 crypto 页堆到 6 段（其中「资金费率/PCR」与「衍生品快照」同源同文件、
# 「Polymarket/BTCD/ETF 流量」只是交叉验证层四张卡的日期），一行压成三行且
# 自相矛盾（PM 卡面写「缺失」页头却报有数据）。条目级日期写在各卡 sub 里。
# 只数写字面量数组的调用（`Object.entries(g)` / `segs` 这类动态入参不在射程）。
def _asof_args(text: str) -> list[str]:
    """抽出每处 R.setAsOf(...) / R.asOf(...) 的入参源码（括号配对，含换行）。"""
    out: list[str] = []
    for m in re.finditer(r"R\.(?:set)?AsOf\(", text):
        i, depth, start = m.end(), 1, m.end()
        while i < len(text) and depth:
            depth += (text[i] in "([{") - (text[i] in ")]}")
            i += 1
        out.append(text[start : i - 1])
    return out


def _asof_segments(arg: str) -> int | None:
    """字面量数组入参的顶层段数；非数组入参（单值 / 变量）返回 None 不计。"""
    if not arg.lstrip().startswith("["):
        return None
    depth, n = 0, 1
    for ch in arg:
        depth += (ch in "([{") - (ch in ")]}")
        if ch == "," and depth == 1:
            n += 1
    return n


AS_OF_MAX_SEGS = 4  # 页头最多 4 段（≈一行可读）：主数据源 + 各 Section 第一源


def test_as_of_segments_capped() -> None:
    """页头时效标签不得堆条目级日期（R.asOf 字面量入参 ≤ AS_OF_MAX_SEGS 段）。"""
    bad = []
    for page in sorted([SPA_ENTRY, *ASTRO_PAGES.rglob("*.astro"), *(STATIC / "js").glob("*.js")]):
        for arg in _asof_args(page.read_text(encoding="utf-8")):
            n = _asof_segments(arg)
            if n and n > AS_OF_MAX_SEGS:
                bad.append(f"{page.relative_to(ROOT)}（{n} 段）")
    assert not bad, (
        f"页头只放 Section 级数据源，条目级日期写进对应卡片 sub（≤{AS_OF_MAX_SEGS} 段）：{bad}"
    )


def _tiers_keys() -> set[str]:
    """从 rates-common.js 的 TIERS 单源表抽出全部标签键（带引号/裸键都收）。"""
    js = (STATIC / "js" / "rates-common.js").read_text(encoding="utf-8")
    m = re.search(r"TIERS:\s*\{(.*?)\n  \},", js, re.S)
    assert m, "rates-common.js 里找不到 TIERS 表"
    body = re.sub(r"//.*", "", m.group(1))
    keys = set()
    tier_pat = r"(?:'([^']+)'|([^\s:',][^:',]*?))\s*:\s*'(?:disc|est|proxy)'"
    for pair in re.finditer(tier_pat, body):
        keys.add(pair.group(1) or pair.group(2))
    assert keys, "TIERS 表解析为空"
    return keys


def test_as_of_labels_registered() -> None:
    """页头时效段里的源标签必须在 TIERS 分层表登记（漏登 = 徽章静默不渲染）。

    只查 R.setAsOf / R.asOf 字面量数组入参里的 `['标签', …]` 段；动态入参
    （daily 页 Object.entries）与卡片 sub 里的自造文案不在射程。
    """
    tiers = _tiers_keys()
    unregistered = []
    for page in sorted([SPA_ENTRY, *ASTRO_PAGES.rglob("*.astro"), *(STATIC / "js").glob("*.js")]):
        text = page.read_text(encoding="utf-8")
        for arg in _asof_args(text):
            for seg in re.finditer(r"\['([^']+)',", arg):
                if seg.group(1) not in tiers:
                    unregistered.append(f"{page.relative_to(ROOT)}: {seg.group(1)!r}")
    assert not unregistered, f"以下源标签未在 rates-common.js TIERS 表登记口径层级：{unregistered}"


def test_as_of_header_written_via_setasof() -> None:
    """#re-as-of 只能由 R.setAsOf 写入（textContent 直写 = 徽章静默丢失）。

    口径注脚里拼时效文本仍可用 R.asOf（如 metals 页 secNote），不受本条管辖。
    """
    offenders = []
    for page in sorted([SPA_ENTRY, *ASTRO_PAGES.rglob("*.astro"), *(STATIC / "js").glob("*.js")]):
        for ln in page.read_text(encoding="utf-8").splitlines():
            if re.search(r"getElementById\(['\"]re-as-of['\"]\)\.textContent", ln):
                offenders.append(f"{page.relative_to(ROOT)}: {ln.strip()[:60]}")
                break
    assert not offenders, f"页头时效标签请改 R.setAsOf(...)（自动挂口径徽章）：{offenders}"


# ── 多端点页的容错纪律（审计 R3）──


def test_multi_endpoint_pages_treat_secondary_as_optional() -> None:
    """拉 ≥2 个 /api/ 端点的页面，至少有一个要走 `R.getOpt`。

    静态导出端 `src/export_pages.py` 的 `_safe()` 会跳过当日缺数据的端点 → 对应 JSON
    可以合法 404。全用 `R.get` 时一个次要端点缺失就让整个 `await` reject，页级
    `load().catch` 把 `.re-error` 写进**所有**段 —— 本来正常的段跟着一起报废。
    规则只查「有没有把任一端点当可选」，不查具体结构，以免和页面写法绑死。
    """
    offenders = []
    for page in sorted(ASTRO_PAGES.rglob("*.astro")):
        text = page.read_text(encoding="utf-8")
        endpoints = set(re.findall(r"""['"`]/api/[A-Za-z0-9_\-./]+""", text))
        if len(endpoints) >= 2 and "R.getOpt(" not in text:
            offenders.append(f"{page.relative_to(ROOT)}（{len(endpoints)} 端点）")
    assert not offenders, (
        f"次要端点应走 R.getOpt（失败返回 null）+ 段级空态，不得全部用 R.get：{offenders}"
    )


def test_r_fail_targets_exist_on_page() -> None:
    """`R.fail([ids], e)` 里的 id 必须能在同一页找到 `id="…"`。

    `rates-common.js` 的 `R.fail` 对每个 id 先 `getElementById` 再 `if (el)` 写错误态
    —— id 拼错或段被改名后，错误态**静默不显示**（不报错、不留痕迹），正好死在
    「数据缺失要给原因」的约定上。人跟 grep 看不出来，进测试。
    """
    offenders = []
    for page in sorted(ASTRO_PAGES.rglob("*.astro")):
        text = page.read_text(encoding="utf-8")
        have = set(re.findall(r'id="([a-zA-Z0-9_-]+)"', text))
        used: set[str] = set()
        for arg in re.findall(r"R\.fail\(\[([^\]]*)\]", text):
            used |= set(re.findall(r"'([a-zA-Z0-9_-]+)'", arg))
        if miss := sorted(used - have):
            offenders.append(f"{page.relative_to(ROOT)} → {miss}")
    assert not offenders, "R.fail 目标 id 在页面上不存在（错误态会静默失效）：" + "; ".join(
        offenders
    )


def test_escaping_only_via_r_esc() -> None:
    """HTML 转义只能走 `R.esc`（rates-common.js 是唯一出处），页面只允许别名。

    背景：macro-view.js 自写过一份 esc，少了 `"` 转义（属性位注入面）还没做 null
    守卫；geo / cross-correlation.js 都是 `const esc = R.esc` 别名，合法。
    只拦「自己重实现一遍正则」的写法。
    """
    offenders = []
    srcs = [
        SPA_ENTRY,
        TOPIC_LAYOUT,
        *sorted(ASTRO_PAGES.rglob("*.astro")),
        *sorted((STATIC / "js").glob("*.js")),
    ]
    for page in srcs:
        if page.name == "rates-common.js":
            continue
        text = page.read_text(encoding="utf-8")
        for m in re.finditer(r"(?:const|let|function)\s+esc\b", text):
            line = text[m.start() :].split("\n", 1)[0]
            if "R.esc" not in line:
                offenders.append(f"{page.relative_to(ROOT)}: {line.strip()[:60]}")
    assert not offenders, "自写转义实现，请改 R.esc（或 const esc = R.esc 别名）：" + "; ".join(
        offenders
    )


# ── 脚本语法（is:inline 不走打包管线，改完必须能直接被浏览器/Node 解析）──


def _check_js(code: str, name: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(code)
        tmp = f.name
    try:
        r = subprocess.run(["node", "--check", tmp], capture_output=True, text=True)
    finally:
        Path(tmp).unlink(missing_ok=True)
    if r.returncode == 0:
        return
    if shutil.which("node") is None:
        pytest.skip("无 node，跳过语法检查")
    pytest.fail(f"{name} 语法错误：{r.stderr.strip()[:300]}")


def test_all_js_files_parse() -> None:
    for js in sorted((STATIC / "js").glob("*.js")):
        _check_js(js.read_text(encoding="utf-8"), f"js/{js.name}")


def test_inline_scripts_parse() -> None:
    """内联 <script> 逐个过 node --check：SPA 壳 + TopicLayout 运行时
    + 每页 is:inline island。"""
    inline = re.compile(r"(?s)<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>")
    for page in [SPA_ENTRY, TOPIC_LAYOUT, *sorted(ASTRO_PAGES.rglob("*.astro"))]:
        code = page.read_text(encoding="utf-8")
        for n, m in enumerate(inline.finditer(code), 1):
            if m.group(1).strip():
                _check_js(m.group(1), f"{page.relative_to(ROOT)} 内联#{n}")


# ── #28：逐页图表内联高度（硬禁）──────────────────────────────────────────
# 内联 style 优先级高于任何类，CSS 层覆盖不了 → 只能逐页删。18 处存量已在 #28 一轮清空，
# 本测试从此硬禁：新页面要非基线高度，走档位家族
# .chart.chart-{sm,lg,md,hero}（260/280/340/520）或 .re-chart + .re-chart-sm。
# 反向验法：给任一 .astro 加一行 style="height:320px" → 本测试红并指名。
_INLINE_HEIGHT = re.compile(r'style="[^"]*\bheight:(\d+)px')

# 卡行单源（2026-10）：.re-cards 是 flex，卡宽由 CSS 一处定（≤275px = 4 列档）。
# 页面写内联 grid-template-columns、给 .re-corridor-value 手写 font-size，
# 就是在造平行卡规格 —— /assets/crypto/ 一度同页 6 种卡宽（最高 562px）。
# 宽卡 .re-cards-wide，长文本 .re-card-wrap，密卡 .re-card-dense，都在 special.css。
_CARD_ROW_OVERRIDE = re.compile(r'class="re-cards[^"]*" style="[^"]*grid-template-columns')
_CARD_VALUE_FONT = re.compile(r'class="re-corridor-value"[^>]*style="[^"]*font-size')


def test_card_rows_use_single_source_grid() -> None:
    """卡行不写内联列宽，卡值字号不逐页覆盖（走 -wide / -wrap / -dense）。"""
    hits = {
        str(page.relative_to(ASTRO_PAGES)): [
            m.group(0)[:60]
            for rx in (_CARD_ROW_OVERRIDE, _CARD_VALUE_FONT)
            for m in rx.finditer(page.read_text("utf-8"))
        ]
        for page in sorted(ASTRO_PAGES.rglob("*.astro"))
    }
    bad = {k: v for k, v in hits.items() if v}
    assert not bad, f"以下页绕过了卡行单源规格：{bad}"


def test_no_hardcoded_chart_heights() -> None:
    """专题页不得写死图表高度（#28）：≥100px 的 height 内联一律红。"""
    hits = {
        str(page.relative_to(ASTRO_PAGES)): [
            m.group(0)
            for m in _INLINE_HEIGHT.finditer(page.read_text("utf-8"))
            if int(m.group(1)) >= 100
        ]
        for page in sorted(ASTRO_PAGES.rglob("*.astro"))
    }
    bad = {k: v for k, v in hits.items() if v}
    assert not bad, f"以下页写死了图表高度，改走档位类（.chart.chart-sm~hero）：{bad}"


# 窄屏横向溢出守卫（#27 同族）：auto-fit 轨道的 min 不会低于自身，
# 轨道宽 ≥260px 在 375（内容宽 245）下必把文档顶宽 → 必须写
# minmax(min(100%, Npx), 1fr)（/assets/index/ 先例）。
# 240px 及以下不查：375 仍装得下（存量 .vol-basic-grid / .re-col3 即此档）。
_WIDE_TRACK = re.compile(r"minmax\((\d{3})px,\s*1fr\)")


def test_wide_grid_tracks_have_narrow_fallback() -> None:
    """≥260px 的 auto-fit 轨道必须带 min(100%, …) 窄屏兜底。"""
    srcs = [
        *ASTRO_PAGES.rglob("*.astro"),
        *(STATIC / "js").rglob("*.js"),
        *(STATIC / "css").rglob("*.css"),
        SPA_ENTRY,
    ]
    bad = []
    for src in srcs:
        text = src.read_text("utf-8")
        for m in _WIDE_TRACK.finditer(text):
            if (
                int(m.group(1)) >= 260
                and "min(100%" not in text[max(0, m.start() - 12) : m.start()]
            ):
                bad.append(f"{src.name}:{m.group(0)}")
    assert not bad, f"宽轨道缺窄屏兜底（写 minmax(min(100%, Npx), 1fr)）：{bad}"


# R.table 第 5 参 html=true 时，没写 formatter 的列走默认格式化器 = R.esc 转义（防名称类
# 自由文本注入 HTML）。所以「markup 拼进行值 + 传空 formatter 表」会让 <span> 以字面文本
# 显示出来（2026-10 波动率页 Top8 / 全量 30 指数表踩过）。着色 markup 一律放 formatter。
# `true,?\s*\)`：末参写成 `true,\n)` 与 `true)` 同等看待——旧正则只认后者，
# 尾逗号写法可以绕过守卫（2026-10 agri 拆分被 code review 抓出）。
_TABLE_NO_FMT = re.compile(r"R\.table\([^;]*?\{\},\s*[^;]*?,\s*true\s*,?\s*\)", re.S)


def test_html_tables_never_pass_empty_formatters() -> None:
    """R.table(..., html=true) 不得传空 formatter 表（markup 会被转义成字面文本）。"""
    srcs = [*ASTRO_PAGES.rglob("*.astro"), *(STATIC / "js").rglob("*.js")]
    bad = [str(p.relative_to(ROOT)) for p in srcs if _TABLE_NO_FMT.search(p.read_text("utf-8"))]
    assert not bad, f"以下页给 html=true 的 R.table 传了空 formatter，着色列要写进 formatter：{bad}"


# 专题页小节标题单源 = components/Section.astro（.re-sec-title 带 accent 竖条）。
# 裸 <div class="re-section"><h2> 在静态层 = 卡中卡双层框 + 标题形式与全站不一致
# （2026-10 波动率两页踩过，当时以「内容依赖卡片容器」为由躲过 Section 组件化批 1）。
# 只查 HTML 结构层（首个 <script is:inline> 之前）：JS 生成的卡片集（七段叙事 /
# 地缘事件 / 压力测试等）用 .re-section 是正当用法，不在射程内。
_STATIC_RE_SECTION = re.compile(r'class="[^"]*\bre-section\b[^"]*"')


def test_static_sections_use_section_component() -> None:
    """专题页静态层不得写 class="re-section"（静态小节一律包 Section 组件）。"""
    bad: dict[str, list[str]] = {}
    for page in sorted(ASTRO_PAGES.rglob("*.astro")):
        html = re.split(r"<script is:inline", page.read_text("utf-8"), maxsplit=1)[0]
        hits = [
            f"{i + 1}:{m.group(0)}"
            for i, line in enumerate(html.split("\n"))
            if (m := _STATIC_RE_SECTION.search(line))
        ]
        if hits:
            bad[str(page.relative_to(ASTRO_PAGES))] = hits
    assert not bad, (
        f"静态小节要改用 <Section title=... sub=...>，.re-section 只留给 JS 卡片集：{bad}"
    )


# 页脚两行（本页口径 / 免责）单源 = TopicLayout：各页只往 <slot name="foot">
# 交一个空容器（.re-foot-page #re-foot），文案由 rates-common.js 的 R.foot 组装。
# 2026-09 之前各页自写 .re-gen（右对齐小字），措辞裂成 6 种、4 页干脆没有，
# 且与页脚那句全站来源撞成两套说法 —— 本测试锁住收口结果（全站枚举已删，只留本页行）。
_FOOT_DIV = re.compile(r'<div class="re-foot-page" slot="foot" id="re-foot"></div>')


def test_pages_own_one_foot_slot() -> None:
    """每个专题页（除 404）恰好一个页脚「本页」容器，且由 R.foot 填。"""
    bad: list[str] = []
    for page in sorted(ASTRO_PAGES.rglob("*.astro")):
        if page.name == "404.astro":
            continue
        text = page.read_text("utf-8")
        if len(_FOOT_DIV.findall(text)) != 1:
            bad.append(f"{page.relative_to(ASTRO_PAGES)} 页脚容器 ≠1 个")
        elif "R.foot(" not in text:
            bad.append(f"{page.relative_to(ASTRO_PAGES)} 容器未被 R.foot 填充")
    assert not bad, f"页脚「本页」行未走 slot + R.foot：{bad}"


def test_foot_text_only_via_r_foot() -> None:
    """「研判生成：」「数据源：」的页脚文案只走 R.foot（措辞模板单源）。"""
    offenders = []
    for src in [
        *sorted(ASTRO_PAGES.rglob("*.astro")),
        *sorted((STATIC / "js").glob("*.js")),
        SPA_ENTRY,
    ]:
        for ln in src.read_text("utf-8").splitlines():
            if re.search(r"getElementById\('re-foot'\)\s*\.textContent", ln):
                offenders.append(f"{src.relative_to(ROOT)}:{ln.strip()[:60]}")
                break
    assert not offenders, f"页脚文案绕过 R.foot 手写，请改 R.foot(gen, {{src, note}})：{offenders}"


def test_page_level_source_term_is_data_source() -> None:
    """「数据来源」这个说法已废弃；页脚来源行统一用「数据源」。"""
    offenders = []
    for src in [
        *sorted(ASTRO_PAGES.rglob("*.astro")),
        *sorted((STATIC / "js").glob("*.js")),
        SPA_ENTRY,
    ]:
        for ln in src.read_text("utf-8").splitlines():
            if "数据来源" in ln:
                offenders.append(f"{src.relative_to(ROOT)}:{ln.strip()[:60]}")
    assert not offenders, f"用了废弃的「数据来源」，本页级请写「数据源」：{offenders}"


# ── 键值行 / 段底注脚单源（credit 页 UI 收口一轮定下的形状）────────────────
# 「一项一个数」的段写 2-4 列键值表，表被拉到卡片全宽时数值列甩到最右、中间一大片
# 空白；改 .re-cards 又会在窄屏炸（卡片 ≤768 强制单列，一张 ~117px）。两者都不对，
# 答案是 .re-kv-grid 键值行网格，只能由 R.kvRows 产出。
_KV_CLASS = re.compile(r'class="re-kv-grid')
# 口径/读法说明一律沉到卡片底部（.re-sec-note），不作卡片首段正文：首段 <p> 与下面的
# 数据只差 8px 间距、1px 字号，读起来像列表的第一项（credit 五段先犯的即此）。
_NOTE_CLASS = re.compile(r'class="re-sec-note')
# 研判横排小卡行只能由 R.judgeRow 产出（sig-row 只有它一个生产者）
_SIGROW_INLINE = re.compile(r'class="sig-row"')


def _kv_note_sig_pages() -> list[tuple[Path, str]]:
    return [
        (page, page.read_text("utf-8"))
        for page in sorted(ASTRO_PAGES.rglob("*.astro"))
        if page.name != "404.astro"
    ]


def test_kv_grid_and_sec_note_only_via_r_helpers() -> None:
    """.re-kv-grid / .re-sec-note 只在 rates-common.js 里出现，页面不手抄形状。"""
    offenders = []
    for src, text in [
        *_kv_note_sig_pages(),
        *[(p, p.read_text("utf-8")) for p in sorted((STATIC / "js").glob("*.js"))],
    ]:
        for rx, helper in ((_KV_CLASS, "R.kvRows"), (_NOTE_CLASS, "R.secNote")):
            if rx.search(text) and src != FRONTEND / "public" / "css" / "app.css":
                offenders.append(f"{src.relative_to(ROOT)} 手写了 {helper} 的产物类名")
    assert not offenders, f"键值行/段底注脚未走单源 helper：{offenders}"


def test_judge_row_only_via_r_judge_row() -> None:
    """研判横排小卡行（.sig-row）只由 R.judgeRow 产出，页面不再拼 re-section + sig-row。

    例外两个（本轮未迁，形状与 judgeRow 不同构，迁移时删掉例外）：
    - volatility：7 段叙事的 parts 段卡数由数据决定，同一张卡里还要混 <h2> 与图；
    - geo：分主题明细把整组结论塞进一个 <ul>，不是「一段一格」。
    """
    exempt = ("volatility/index.astro", "geo/index.astro")
    offenders = [
        str(page.relative_to(ASTRO_PAGES))
        for page, text in _kv_note_sig_pages()
        if str(page.relative_to(ASTRO_PAGES)) not in exempt and _SIGROW_INLINE.search(text)
    ]
    assert not offenders, f"以下页手拼 .sig-row，请改 R.judgeRow(items)：{offenders}"


def test_credit_no_orphan_framework_note() -> None:
    """credit 研判不再挂「框架：What changed / …」note —— 三格标题即该框架，同页说两遍。

    只查渲染语句（模板串里的 `框架：`），注释里提这件事是允许的。
    """
    text = (ASTRO_PAGES / "credit" / "index.astro").read_text("utf-8")
    rendered = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("//"))
    assert "框架：" not in rendered, (
        "研判段又出现独立的框架 note；生成方式由页脚 R.foot 的 R.genText 说明"
    )


# ── 有子页的组入口页：子页导航小节统一叫「专题子页」 ─────────────────────────
# assets/rates/liquidity 三页此前各叫「板块子页 / 子页入口 / 子页面」，用户跨组跳转
# 时同一个东西三个名字。统一叫法，守住 Section 标题与 page-toc 胶囊两处（daily 的
# 「沿着问题，进入专题」是跨专题导航、volatility 的 link-grid 无标题，均不适用）。
_SUB_PAGE_SECTION = re.compile(r'<Section[^>]*title="(子页入口|子页面|板块子页|板块入口)"')


def test_group_index_sub_page_section_named_consistently() -> None:
    """组入口页的子页导航小节标题只用「专题子页」，page-toc 条目同步。"""
    for page in sorted(ASTRO_PAGES.rglob("*.astro")):
        html = re.split(r"<script is:inline", page.read_text("utf-8"), maxsplit=1)[0]
        hits = [ln.strip() for ln in html.split("\n") if _SUB_PAGE_SECTION.search(ln)]
        assert not hits, (
            f"{page.relative_to(ASTRO_PAGES)}：子页导航小节改叫「专题子页」"
            f"（title 与 page-toc 条目同步），统一叫法防漂移：{hits}"
        )


# ── id 命名空间守卫（2026-10）：多页共用的 id 不挂 #id 选择器 ──
# special.css 全站共享：pricing 曾用 #sec-table 挂 16 条私有规则，而 fed-balance-sheet /
# global-dollar 也用 id="sec-table" → ≤900px 隐藏表格的媒体查询漏进那两页，窄屏下表格
# 整段消失（用户实测发现；pricing 已改语义化 sec-dist）。
# 规则：id 出现在 ≥2 个页面时，CSS 不得写 #id 选择器 —— 除非是刻意的共享钩子，登记白名单。
# 存量两项均为有意共享：#re-cards（七个 KPI 页同一卡行档位）、#recent（六页「近期数据」
# 表同一首列宽）。新共享钩子要么改成页内唯一 id，要么有意识地进白名单。
_SHARED_ID_CSS_OK = {"re-cards", "recent"}


def test_multi_page_ids_have_no_css_selectors() -> None:
    """多页共用 id 不挂 #id 选择器：共享 CSS 文件里的私有规则会漏进同 id 的其他页。"""
    id_pages: dict[str, set[str]] = {}
    for page in sorted(ASTRO_PAGES.rglob("*.astro")):
        for m in re.finditer(r'\bid="([^"]+)"', page.read_text("utf-8")):
            id_pages.setdefault(m.group(1), set()).add(str(page.relative_to(ASTRO_PAGES)))
    css = "\n".join(
        p.read_text("utf-8") for p in sorted((FRONTEND / "public" / "css").glob("*.css"))
    )
    hits = {
        i: sorted(ps)
        for i, ps in sorted(id_pages.items())
        if len(ps) >= 2
        and i not in _SHARED_ID_CSS_OK
        and re.search(r"(?<![-\w])#" + re.escape(i) + r"(?![\w-])", css)
    }
    assert not hits, (
        f"以下 id 被多页共用，CSS 却挂了 #id 选择器（私有规则会漏进同 id 的页）：{hits}"
    )


# ── 徽章与胶囊两档制守卫：只读状态标签一律 4px 方胶囊，999px 仅限交互胶囊与页头时效 ──
_PILL_RADIUS_ALLOWED_CSS = {
    ".re-as-of",
    ".re-tier",
    ".page-toc a",
    "a.re-badge",
    ".cons-intraday",
    ".cons-vote",
    # 伴读浮钮是右下角 40px 圆 FAB（可点击控件，全宽度同一档）
    ".ai-float",
    # 返回顶部是交互控件（28px 圆钮），与只读状态徽章的方胶囊不同
    ".back-top",
}


def test_readonly_badges_use_square_capsule() -> None:
    """只读状态徽章一律用 border-radius: 4px 方胶囊（与旁侧文字等高）；
    border-radius: 999px 仅允许用于可点击导航/筛选胶囊与页头时效区，页面内联 style 禁止写 999px。
    """
    css_bad = []
    for path in sorted((FRONTEND / "public" / "css").glob("*.css")):
        text = re.sub(r"/\*.*?\*/", "", path.read_text("utf-8"), flags=re.S)
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
            sel, body = " ".join(m.group(1).split()), m.group(2)
            if "border-radius: 999px" in body or "border-radius:999px" in body:
                if sel not in _PILL_RADIUS_ALLOWED_CSS:
                    css_bad.append(f"{path.name}: {sel}")
    assert not css_bad, f"只读徽章请改 border-radius: 4px 方胶囊（999px 仅限交互控件）：{css_bad}"

    inline_bad = []
    for page in sorted(ASTRO_PAGES.rglob("*.astro")):
        for i, ln in enumerate(page.read_text("utf-8").splitlines(), 1):
            if "border-radius:999px" in ln or "border-radius: 999px" in ln:
                inline_bad.append(f"{page.relative_to(ASTRO_PAGES)}:{i}")
    assert not inline_bad, (
        f"页面内联 style 禁止写 border-radius: 999px（只读标签用 4px）：{inline_bad}"
    )


# ── 伴读抽屉（ai-chat.js）与已删的手动主题开关 ─────────────────────────────
# 主题改为恒跟随系统后，右上角 8/8 的悬浮位归伴读浮钮 .ai-float。主题脚本的
# 手动覆盖（T.manual）一并删了：会话级覆盖会让「亮色用户存过 1 就再也回不去」。
_THEME_UI = re.compile(r"theme-float|theme-toggle")
_AI_CSS = re.compile(r"\.ai-[a-z-]+\b")


def test_ai_chat_loaded_after_rates_common_and_theme_toggle_gone() -> None:
    """ai-chat.js 在 rates-common.js 之后以 module 加载；主题开关已清零。

    ai-chat.js 依赖 rates-common.js 的全局 R.esc（经典同步脚本，module 是 deferred，
    执行时 R 一定已就绪），且自身是 module 以 import ./ai-prompt.js；缺 R 时 IIFE 里
    `typeof R === 'undefined'` 直接 return，抽屉静默不出现（无报错）。
    """
    assert (STATIC / "js" / "ai-chat.js").is_file(), "frontend/public/js/ai-chat.js 文件缺失"
    assert (STATIC / "js" / "ai-prompt.js").is_file(), "frontend/public/js/ai-prompt.js 文件缺失"
    for src in (TOPIC_LAYOUT, SPA_ENTRY):
        text = src.read_text(encoding="utf-8")
        common = text.find('src="/js/rates-common.js"')
        chat = text.find('src="/js/ai-chat.js"')
        assert chat != -1, f"{src.relative_to(ROOT)} 没加载 ai-chat.js（伴读抽屉整页缺失）"
        assert common != -1 and common < chat, (
            f"{src.relative_to(ROOT)} ai-chat.js 必须排在 rates-common.js 之后"
        )
        tag_start = text.rfind("<script", 0, chat)
        assert 'type="module"' in text[tag_start:chat], (
            f"{src.relative_to(ROOT)} ai-chat.js 必须以 module 加载（import ./ai-prompt.js）"
        )

    sources = [
        TOPIC_LAYOUT,
        SPA_ENTRY,
        *sorted(ASTRO_PAGES.rglob("*.astro")),
        *sorted((STATIC / "js").glob("*.js")),
        *sorted((STATIC / "css").glob("*.css")),
        *sorted((ROOT / "scripts_dev").glob("*playwright*.py")),
    ]
    bad = [str(p.relative_to(ROOT)) for p in sources if _THEME_UI.search(p.read_text("utf-8"))]
    assert not bad, f"手动主题开关已删（主题恒跟随系统），别再挂 .theme-float/theme-toggle：{bad}"

    # .ai-* 样式单源在 app.css：SPA 壳不加载 special.css，写那边专题页有、SPA 没有
    app_css = re.sub(
        r"/\*.*?\*/", "", (STATIC / "css" / "app.css").read_text(encoding="utf-8"), flags=re.S
    )
    special_css = re.sub(
        r"/\*.*?\*/", "", (STATIC / "css" / "special.css").read_text(encoding="utf-8"), flags=re.S
    )
    assert _AI_CSS.search(app_css), "app.css 缺 .ai-* 样式"
    assert not _AI_CSS.search(special_css), "伴读抽屉样式写进 special.css 了（SPA 壳不加载它）"


def test_ai_prompt_text_single_sourced() -> None:
    """提示词正文只在 ai-prompt.js，ai-chat.js 只能 import（改提示词只动一个文件）。

    反向验法：把 SYSTEM_PROMPT 那段中文丢回 ai-chat.js → 本测试红。
    """
    chat = (STATIC / "js" / "ai-chat.js").read_text(encoding="utf-8")
    prompt = (STATIC / "js" / "ai-prompt.js").read_text(encoding="utf-8")
    assert "from './ai-prompt.js'" in chat, "ai-chat.js 未从 ./ai-prompt.js 导入提示词"
    assert "export const AI_SYSTEM_PROMPT" in prompt, "ai-prompt.js 缺 AI_SYSTEM_PROMPT"
    for line in (
        "你是观澜台（中美宏观与跨市场研究工作台）的伴读分析助手。",
        "页面没给出的数字不要编造",
    ):
        assert line in prompt, f"提示词正文不在 ai-prompt.js：{line[:12]}"
        assert line not in chat, f"ai-chat.js 里又写了一份提示词正文（应只 import）：{line[:12]}"


def test_drilldown_keeps_matrix_chart_alive() -> None:
    """相关性矩阵必须活过 drill-down 弹层的开关。

    症状：点矩阵格子看滚动相关曲线，关掉弹层后矩阵整块空白（只剩标题和图例）。
    根因：openDrilldown() 里调了 disposeMatrixCharts()，把热力图实例 + ResizeObserver
    一起销毁，关闭路径没有任何重建。修复后：打开时只释放上一次弹层的图，
    矩阵实例长住；弹层图在 close() 里显式 dispose。守卫锁住这两条。
    """
    js = (STATIC / "js" / "cross-correlation.js").read_text(encoding="utf-8")
    calls = re.findall(r"disposeMatrixCharts\(\);", js)
    assert len(calls) == 1, (
        f"disposeMatrixCharts() 只该在模式切换（资产 ↔ 宏观）时调用一次，现 {len(calls)} 处；"
        "弹层开关若调用它，关掉弹层后矩阵不会再绘制"
    )
    assert "function disposeDrillCharts" in js, "缺少弹层图的独立释放函数"
    assert re.search(r"function close\(\)\s*\{.{0,400}?disposeDrillCharts\(\)", js, re.S), (
        "close() 未释放弹层图实例（每次点格子会留一份 canvas）"
    )


def test_correlation_drilldown_rolling_series_aligned_by_date() -> None:
    """drill-down 滚动相关必须按日期落点，不能按数组索引铺。

    症状：关联面板点矩阵格子（USD/JPY × MOVE），30 日滚动相关只画到 09-23，
    而数据已到 10-23 —— 末端整整缺一个月，价格图却是完整的。
    根因：滚动相关从 rows[30] 起算（前 30 天没有窗口），series 却从 category 轴
    索引 0 开始铺，整条曲线左移 30 个交易日（10-23 往前数 30 行正好 09-23）。
    修复后：点对 [date, value] + time 轴（AGENTS.md「日期轴统一写法」），
    两图末端与价格图一致。
    """
    js = (STATIC / "js" / "cross-correlation.js").read_text(encoding="utf-8")
    body = js[js.index("function renderDrillCharts") :]
    body = body[: body.index("\nfunction ", 1)]  # 只取本函数，别被宏观滚动的同款变量骗过
    assert "corrSeries.push([dates[k]" in body, "滚动相关序列未按日期落点（会整体左移一个窗口）"
    assert body.count("xAxis: { type: 'time' }") == 2, (
        "弹层两图（滚动相关 / 归一化价格）x 轴都要 time，且写法一致"
    )
    assert "type: 'category'" not in body, "弹层又用 category 轴铺 ISO 日期（日期轴单源已禁）"


def test_line_widths_use_three_tier_scale() -> None:
    """折线线宽只允许 2 / 1.5 / 1 三档（AGENTS §8「折线线宽三档制」）。

    2026-11 普查：同一角色在不同页散着 1.2 / 1.4 / 1.6 / 2.2 / 2.5 / 3 六个值，
    两张图并排就能看出一个粗一个细。这里只校验字面量，表达式形式
    （如 `k === 'DXY' ? 2 : 1.5`）由最近的档位人工选值。
    """
    allowed = {1.0, 1.5, 2.0}
    lit = re.compile(r"width:\s*(?:\[([^\]]*)\]|([0-9.]+))")
    # 页面内共享常量（如 CONV_LINE_W）不写在 lineStyle 块里，单独收一遍
    const_lit = re.compile(r"const\s+\w*LINE_W\w*\s*=\s*([0-9.]+)")
    bad = []
    sources = [*sorted(ASTRO_PAGES.rglob("*.astro")), *sorted((STATIC / "js").glob("*.js"))]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for block in re.finditer(r"lineStyle:\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", text):
            line_no = text[: block.start()].count("\n") + 1
            for m in lit.finditer(block.group(1)):
                nums = m.group(1) or m.group(2)
                for num in re.findall(r"[0-9.]+", nums):
                    if float(num) not in allowed:
                        bad.append(f"{path.relative_to(ROOT)}:{line_no} width={num}")
        for m in const_lit.finditer(text):
            if float(m.group(1)) not in allowed:
                line_no = text[: m.start()].count("\n") + 1
                bad.append(f"{path.relative_to(ROOT)}:{line_no} 常量 width={m.group(1)}")
    assert not bad, "线宽不在 2 / 1.5 / 1 三档内：\n" + "\n".join(bad)
