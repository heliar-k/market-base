// rates-common.js — rates 子站共享工具（主题 / 图表 / 请求 / 表格 / 格式化）
// 页面加载方式：<script src="/js/rates-common.js"></script> + <script> 内使用

const R = {
  isDark: () => document.body.classList.contains('dark'),

  // ── 格式化（各页共用，避免逐页重复定义）──
  fmtPct: (v) => (v === null || v === undefined ? '—' : `${Number(v).toFixed(2)}%`),
  fmtBp: (v) => (v === null || v === undefined ? '—' : `${Number(v) > 0 ? '+' : ''}${Number(v).toFixed(1)}`),
  fmtB: (v) => (v === null || v === undefined ? '—' : `$${Number(v).toFixed(0)}B`),
  // 千分位数值：取代各页自写的 fmt（bonds/etfs/crypto 默认 2 位、commodities/fx 要 4 位、
  // crypto-derivatives 透传 d）。判零用**四舍五入后**的值：-0.02 保留 1 位是 "-0"，
  // 用原值判会漏（-0.02 !== 0），读者看到「上一窗口 -0 点」。
  num: (v, d = 2) => {
    if (v == null) return '—';
    const r = Number(Number(v).toFixed(d));
    return (r === 0 ? 0 : r).toLocaleString(undefined, { maximumFractionDigits: d });
  },
  // 涨跌文本 span：▲ +x.xx% / ▼ x.xx%，颜色走文字档（亮色过 AA，图形档会跌到 3.6:1）。
  // 以前在 bonds/commodities/crypto 各拄一份，改语义色得同改三处。
  chgSpan: (v) =>
    v == null
      ? '—'
      : `<span style="color:${v >= 0 ? 'var(--up)' : 'var(--down)'}">${v >= 0 ? '▲ +' : '▼ '}${Number(v).toFixed(2)}%</span>`,
  // 生成器类型 → 界面文案（避免内部枚举 rules/llm 泄漏到页面，见审计 D2）。
  // rules-fallback = LLM 已启用但回落（徽章橙色提醒）；未知值落默认（未接入的页零改动）。
  genText: (g) =>
    g === 'llm' ? 'LLM' : g === 'rules-fallback' ? '规则引擎（LLM 暂不可用，已回落）' : '规则引擎（LLM 预留）',
  // 研判生成徽章三态单源（docs/llm-narrative-design.md §5）：样式复用页头 .re-tier 胶囊，
  // 挂点两处 —— 静态研判小节 slot="head"；JS 动态卡组上方一行 R.genNote() 注记。无研判段的页不调即不渲染。
  genBadge: (g) => {
    const def =
      {
        llm: {
          name: 'LLM',
          cls: 're-tier--gen-llm',
          tip: 'LLM 基于规则引擎事实改写叙事；数字经一致性校验，超限自动回落',
        },
        rules: { name: '规则引擎', cls: 're-tier--gen-rules', tip: '规则引擎确定性生成（该专题尚未接入 LLM）' },
        'rules-fallback': {
          name: '已回落规则引擎',
          cls: 're-tier--gen-fallback',
          tip: 'LLM 调用失败或校验未过，已自动回落；详见部署日志 LLM_FALLBACK',
        },
      }[g] || null;
    return def ? ` <span class="re-tier ${def.cls}" title="${def.tip}">${def.name}</span>` : '';
  },
  // 研判生成注记行（研判区上方一行，卡片无标题时的挂点）：自有类 re-gen-note（special.css），
  // 视觉对齐 .re-sec-note 的弱化字色但不借用其类名（单源守卫：产物类名不可手写）
  genNote: (g) => {
    const b = R.genBadge(g);
    return b ? `<div class="re-gen-note">研判生成${b}</div>` : '';
  },

  // ── 跨资产表数值格式化单源（unit 来自 /api/daily-brief 行；daily 页与仪表盘共用）──
  // bn 的单位是「百万」：≥1e6 M → T，≥1e3 M → B，否则 M。
  fmtLast(unit, v) {
    if (v == null) return '—';
    if (unit === 'bn')
      return v === 0
        ? '$0'
        : v >= 1e6
          ? '$' + (v / 1e6).toFixed(2) + 'T'
          : v >= 1e3
            ? '$' + Math.round((v / 1e3) * 10) / 10 + 'B'
            : '$' + Math.round(v).toLocaleString('en-US') + 'M';
    if (unit === 'pct_bp') return Number(v).toFixed(2) + '%';
    if (unit === 'bp') return Number(v).toFixed(1) + 'bp';
    if (unit === 'pt') return Number(v).toFixed(2);
    return Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 });
  },
  // 涨跌 chip：符号一律在最前（`$-2B` 读起来像「负美元」），且显示值四舍五入到 0 就不着色
  // （RRP Δ=-0.4M 曾渲染成红色的 "$0M"——有颜色没数值比没数值更误导）。
  fmtChg(unit, v) {
    if (v == null) return '<span style="color:var(--text-dim)">—</span>';
    const a = Math.abs(v);
    const body =
      unit === 'bp' || unit === 'pct_bp'
        ? a.toFixed(1) + 'bp'
        : unit === 'pt'
          ? a.toFixed(2) + 'pt'
          : unit === 'bn'
            ? a >= 1e6
              ? '$' + (a / 1e6).toFixed(2) + 'T'
              : a >= 1e3
                ? '$' + Math.round(a / 1e3) + 'B'
                : '$' + Math.round(a) + 'M'
            : a.toFixed(2) + '%';
    if (!/[1-9]/.test(body)) return `<span style="color:var(--text-dim)">${body}</span>`;
    return `<span class="${v > 0 ? 'up' : 'down'}">${v > 0 ? '+' : '-'}${body}</span>`;
  },

  // ── 研判文案 → .sig-block（全站研判段共用渲染：rates 四段 + 三段式页）──
  // 引擎侧契约：body 用 \n 分行（结论 / 依据 / 触发）。
  //   labels 给了→按行取标签（rates：结论/依据/触发，卡面自带 h2 标题）；
  //   没给→整段用 title 一个标题（现状/结构/展望 一类语义标题）。
  // 弱化规则：条件句才走 .note。labels 模式末行固定是「触发」→ 弱化；
  // 无标签模式两行 = 判断 + 读数（读数是事实，不能比判断还弱）→ 只有 ≥3 行
  // （判断/依据/触发）才弱化末行。单行 = 降级文案（不挂标签）。
  // 文本一律 R.esc 转义（页面不造平行 helper）。
  sigBlocks: (title, body, labels = null) => {
    const lines = String(body ?? '')
      .split('\n')
      .filter((s) => s.trim());
    if (!lines.length) return '';
    const dimTail = labels ? lines.length > 1 : lines.length >= 3;
    const note = (j) => (dimTail && j === lines.length - 1 ? ' class="note"' : '');
    if (labels) {
      if (lines.length === 1) return `<div class="sig-block"><p>${R.esc(lines[0])}</p></div>`;
      return lines
        .map(
          (t, j) =>
            `<div class="sig-block"><h3 class="sig-title">${R.esc(labels[j] || labels[labels.length - 1])}</h3>` +
            `<p${note(j)}>${R.esc(t)}</p></div>`
        )
        .join('');
    }
    return (
      `<div class="sig-block"><h3 class="sig-title">${R.esc(title)}</h3>` +
      lines.map((t, j) => `<p${note(j)}>${R.esc(t)}</p>`).join('') +
      '</div>'
    );
  },

  // ── 研判行契约标签（全站单源，页面不再各写一份 LINE_TITLES）──
  // 引擎两种契约：三段式「结论 / 依据 / 触发」(rates / liquidity / volatility / labor…)
  // 与两段式「判断 / 读数」(treasury / inflation / assets…)。行数为 1 时 R.sigBlocks
  // 自动不挂标题（降级文案不硬套标签）。
  LINES_CONCLUSION: ['结论', '依据', '触发'],
  LINES_JUDGE: ['判断', '读数'],

  // ── 研判段 → 一张 .re-section 外卡（段标题在左上 + 内嵌 .sig-row 横排格）──
  // 格不套内框（靠 2px accent 竖标分区），形状单源在 special.css 的 .sig-row；
  // 改形状只改那一处，页面与本文件不动。
  // 承载波动率页定下来的形状，全站研判（treasury/inflation/labor/credit/rates/…）统一走这里；
  // 页面不再手写 re-section + sigBlocks 拼装，改形状只改这一处。
  //   title   段标题（外卡 h2，左上）
  //   body    \n 分行的段文本
  //   labels 按行取的格标题；不给 = 整段一格、标题用 title
  judgeCard(title, body, labels = null) {
    // 单行段没有「行」可拆：不套格（sig-title 会与外卡 h2 重复），直接一张外卡一段文
    const lines = String(body ?? '')
      .split('\n')
      .filter((s) => s.trim());
    if (lines.length <= 1) {
      const one = lines[0] ?? '';
      return one ? `<div class="re-section"><h2>${R.esc(title)}</h2><p>${R.esc(one)}</p></div>` : '';
    }
    const blocks = R.sigBlocks(title, body, labels);
    if (!blocks) return ''; // 空文本不渲染空卡
    return `<div class="re-section"><h2>${R.esc(title)}</h2><div class="sig-row">${blocks}</div></div>`;
  },

  // ── 动态卡片壳单源：JS 生成的 .re-section 一律走这里，不散写 createElement ──
  secCard() {
    const el = document.createElement('div');
    el.className = 're-section';
    return el;
  },

  // 段内注脚（口径 / 读法说明）：一律沉到卡片底部，不作卡片首段正文。
  // 首段 <p> 与下面的数据只差 8px 间距、1px 字号，读起来像列表的第一项。
  // 返回节点（同 table / cards / kvRows）：它是往卡里追加的块，用 appendChild 而不是拼串。
  // opts.fold：口径定义 / 术语 / 方法是读者看一次就够的背景，收进折叠只留一行标签，
  //   首屏密度交给数据（同 crypto 页手写的 .re-fold）。
  //   **数据状态不折叠**：停更、缺数据、覆盖范围、当前读数（「本窗口 5 日变化 +1.2 点」）
  //   是每次读图都要看的，藏起来会被读成「没有这个问题」。
  secNote(text, { fold = false, title = '口径 · 读法' } = {}) {
    const el = document.createElement(fold ? 'details' : 'div');
    el.className = 're-sec-note';
    if (!fold) {
      el.textContent = text;
      return el;
    }
    const sm = document.createElement('summary');
    sm.textContent = title;
    const body = document.createElement('div');
    body.textContent = text;
    el.append(sm, body);
    return el;
  },

  // ── 键值行网格（R.kvRows）：「一项一个数」的段用它，不写 2-4 列键值表 ──
  // 表被拉到卡片全宽时，两列表的数值列甩到最右、中间一大片空白；改 R.cards 又会在
  // 窄屏炸（卡片 ≤768 强制单列，一张 ~117px，7 项 800px+）。这里宽屏 auto-fit 铺满、
  // 窄屏单列每行 ~28px。形状见 app.css .re-kv-grid。
  //   items: [{ label, value, note, color }] —— value/color 由调用方负责（要着色 markup），
  //   label/note 是自由文本，一律转义。
  //   note 只放**真口径**（「10Y 分位 28.5%」「剔除政策利率」「停更」）：名称的中文展开/
  //   翻译属于 label（写全），复述名称的 note 是噪声。
  //   note 挂在**名称后面**而不是数字后面：数字后面放长短不一的注（「股」vs
  //   「10Y 分位 28.5%」）会把右对齐的读数横向推开，一列里 5 个数落在 5 个位置，
  //   纵向扫读失效（credit 金融条件段实测即此）。数字永远贴行右端 = 一条纵线。
  kvRows(items) {
    const box = document.createElement('div');
    box.className = 're-kv-grid';
    box.innerHTML = (items || [])
      .map(
        (i) =>
          `<div class="diag-row"><span class="diag-label">${R.esc(i.label)}` +
          `${i.note ? ` <em>${R.esc(i.note)}</em>` : ''}</span>` +
          `<span class="kv-v"${i.color ? ` style="color:${i.color}"` : ''}>${i.value}</span></div>`
      )
      .join('');
    // 列间分隔线：grid 列数由 auto-fit 运行时决定，CSS 选不出「每列首行」，
    // 所以读一次计算出的轨道数，给非首列的行上类（窄屏 1 列 → 不上类，无线）。
    // 线用绝对定位伪元素画在 gap 正中，不占布局 → 不会改宽度反过来改变列数。
    const rows = [...box.children];
    let lastN = 0;
    const mark = () => {
      const n = getComputedStyle(box).gridTemplateColumns.split(' ').length;
      if (n === lastN) return;
      lastN = n;
      rows.forEach((r, i) => r.classList.toggle('kv-cont', n > 1 && i % n !== 0));
    };
    new ResizeObserver(mark).observe(box);
    return box;
  },

  // ── 研判段横排格行（一张外卡 + N 格）──
  // judgeCard 是「一段一卡」；语义标题各占一段、每段只有一句时（credit 三段式），
  // 三张全宽卡叠起来 358px，收成一行三格只要 179px。
  // 同形状的 volatility 页 parts 段仍是手拼 re-section + sig-row，但形状本身在 special.css，
  // 改 CSS 一处两边同变（2026-10 那一轮就是这么改的）；只有 DOM 结构要改时才需同改那处。
  judgeRow(items) {
    const blocks = (items || []).map(([title, body]) => R.sigBlocks(title, body)).join('');
    return blocks ? `<div class="re-section"><div class="sig-row">${blocks}</div></div>` : '';
  },

  // ── 小节标题单源：中文为主，英文只作弱化注解 ──
  // 形状：中文标题 + 右侧 12px 弱化英文（窄屏自动换行到标题下方），杜绝「CORRELATION 跨资产相关性」
  // 这类中英堆叠标题。en 与 note 都给时拼成「NOW · 8 个核心 KPI…」。
  // JS 生成的 .re-section 卡用这个；静态层走 <Section title=… sub=…>（sub 同一套 .re-sec-sub）。
  secTitle: (zh, en = '', note = '') => {
    const tail = [en, note].filter(Boolean).join(' · ');
    return `<h2>${R.esc(zh)}${tail ? ` <span class="re-sec-sub">${R.esc(tail)}</span>` : ''}</h2>`;
  },

  // ── 页脚「本页」行（<slot name="foot"> → #re-foot）文案单源 ──
  // 页脚只剩这一行来源说明（全站级枚举已删），所以不挂「本页」前缀。
  // 顺序固定：研判生成 → 数据源 → 口径；缺段自动丢弃，全空 → 整行不占位（special.css :empty）。
  // 术语只用「数据源」（旧的同义叫法已废弃，守卫见 test_page_level_source_term_is_data_source）。
  // 时间不写这里 —— 页头 #re-as-of 已由 R.asOf 给过，同页不重复。
  // gen 传 analysis 的 generator 字段（rules/llm）；无研判段就置空（不假称规则引擎）。
  footText: ({ gen = null, src = '', note = '' } = {}) =>
    [gen ? `研判生成：${R.genText(gen)}` : '', src ? `数据源：${src}` : '', note ? `口径：${note}` : '']
      .filter(Boolean)
      .join(' · '),

  // 组装 + 写入一步到位（页面不重复 #re-foot 这个 id）；容器不存在（404 页）静默返回。
  // src / note 只给内容，前缀「数据源：」「口径：」由本函数加 —— 术语不在页面各自重打一遍。
  foot(gen, opts = {}) {
    const el = document.getElementById('re-foot');
    if (!el) return;
    const { src = '', note = '' } = opts;
    el.textContent = R.footText({ gen, src, note });
  },

  // ── 时效标签（re-as-of）文案唯一组装处 ──
  // AGENTS 规范：前缀固定「数据截至」，多源用 ` · ` 分段，日期一律 ISO，月频区间写「月频 起–止」。
  //   R.asOf(date)                        → 「数据截至 2026-09-04」
  //   R.asOf([['TIC', d1], ['拍卖', d2]])   → 「数据截至 TIC d1 · 拍卖 d2」
  //   R.asOf([R.asMonth([a, b]), ['盈亏平衡', c]]) → 「数据截至 月频 a–b · 盈亏平衡 c」
  // 段值为空（null / '' / false / [label, null]）自动丢弃，全空返回 ''（页面不显示前缀）。
  asOf(src) {
    const list = typeof src === 'string' ? [src] : src || [];
    const segs = list.map((s) => (Array.isArray(s) ? (s[1] ? `${s[0]} ${s[1]}` : '') : s || '')).filter(Boolean);
    return segs.length ? `数据截至 ${segs.join(' · ')}` : '';
  },

  // ── 数据口径三层标注（BW Research 的 verified/estimated/proxy 纪律本地化）──
  //   披露 disc  — 官方/交易所/政府/发行方直接披露，本站只转载存储（含官方行情转载）
  //   估算 est   — 官方或可信输入，但展示值经模型/派生计算（第三方模型或本站派生）
  //   代理 proxy — 度量对象无直接披露，用其他口径近似（口径 ≠ 想测的东西）
  // 展示值本身是派生/聚合口径的组段取最低层（宁保守，如「流动性」含本站派生的净流动性）。
  TIER_DEF: {
    disc: { name: '披露', tip: '官方/交易所/发行方直接披露，本站只转载' },
    est: { name: '估算', tip: '官方输入 + 模型/派生计算（第三方模型或本站派生）' },
    proxy: { name: '代理', tip: '度量对象无直接披露，用其他口径近似' },
  },
  // 源标签 → 层级单源表：setAsOf 按此渲染徽章；页面新增标签必须在此登记（守卫测试查漏标）。
  TIERS: {
    // FRED / 官方宏观（披露）
    声明: 'disc',
    演讲: 'disc',
    初请: 'disc',
    盈亏平衡: 'disc',
    央行互换: 'disc',
    TIC: 'disc',
    拍卖: 'disc',
    COT: 'disc',
    'COT 报告': 'disc',
    '利率/利差': 'disc',
    资产: 'disc',
    FRED: 'disc',
    ENSO: 'disc',
    // 交易所 / 平台官方（披露）
    CBOE: 'disc',
    'CBOE P/C': 'disc',
    'CME 期货 OI': 'disc',
    'CME 期货仓位': 'disc',
    衍生品快照: 'disc',
    Polymarket: 'disc',
    预测市场: 'disc',
    ZQ: 'disc',
    期货价: 'disc',
    农产品价: 'disc',
    贵金属ETF: 'disc',
    'ETF 行情': 'disc',
    外汇行情: 'disc',
    公开市场操作: 'disc',
    // 财经媒体转载的市场报价（收益率本身是市场直报，来源经 CNBC）
    CNBC: 'disc',
    // 派生 / 模型口径（估算）
    'Bill 占比': 'est',
    净流动性: 'est',
    流动性: 'est',
    利率: 'est',
    传导: 'est',
    期权快照: 'est',
    '期权 OI': 'disc',
    基差: 'est',
    '相关/价格': 'est',
    实际收入消费: 'est',
    财报: 'est',
    SEC: 'disc',
    国家统计局: 'disc',
    'NY Fed 家庭债务': 'disc',
    Challenger: 'disc',
    A股: 'est',
    快照: 'est',
    // GPU 算力数据（AI 产业周期子页）
    Ornn: 'est',
    Kalshi: 'disc',
    Vast: 'proxy',
    GetDeploying: 'est',
    // 中国宏观与资产工作台
    中债登: 'disc',
    中国货币网: 'disc',
    中国人民银行: 'disc',
    海关总署: 'disc',
    中证指数: 'disc',
    国证指数: 'disc',
    腾讯行情: 'disc',
    'Yahoo Finance': 'disc',
    中国市场: 'est',
    中国宏观: 'disc',
    美国宏观: 'est',
    全球资产: 'disc',
  },

  // 页头时效标签唯一写入处（组装走 asOf，徽章按 TIERS 表挂）。
  // 纯文本注脚里拼时效仍用 asOf（textContent 场景），别把本函数的 HTML 拼进去。
  // 每段包一层 .re-as-of-seg（分隔点由 CSS ::before 画）：窄屏各段独占一行右对齐，
  // 宽屏同行 —— 否则多段串在窄屏按字符自动断行，日期会被劈成两半（用户实测）。
  //
  // 段可选第三项 = 该段对应的数据集路径（src/data_freshness.py 的 CHECKS 的 path，
  // 字符串或数组）：命中 /api/freshness 的 over 时该段转告警色并追「超预算 N 天」，
  // 全量细节进 title。时效超预算原本只在 CI 里报，页面看不出。
  _asOfSeq: 0,
  setAsOf(src) {
    const el = document.getElementById('re-as-of');
    if (!el) return;
    const seq = ++R._asOfSeq;
    const list = typeof src === 'string' ? [src] : src || [];
    const render = (over) => {
      const segs = list.map((s) => R._asOfSeg(s, over)).filter((x) => x.html);
      if (!segs.length) {
        el.innerHTML = '';
        return;
      }
      segs[0].html = `数据截至 ${segs[0].html}`;
      el.innerHTML = segs
        .map((x) => {
          const cls = x.stale ? 're-as-of-seg re-as-of-seg--stale' : 're-as-of-seg';
          const tip = x.title ? ` title="${x.title}"` : '';
          return `<span class="${cls}"${tip}>${x.html}</span>`;
        })
        .join('');
    };
    render({});
    // 未声明数据集的页（其余专题页）不发请求，行为与加这个参数之前逐字节一致
    if (!list.some((s) => Array.isArray(s) && s[2])) return;
    R._fresh().then((over) => {
      if (seq !== R._asOfSeq) return; // 已有更新的 Tab/视图写入页头，丢弃过期回调
      if (Object.keys(over).length) render(over); // 无超预算项 → 保留首次渲染的 DOM
    });
  },
  // /api/freshness 只取一次（缓存 promise）；任何失败（404 / 网络 / 解析）当空表，页头不动
  _fresh() {
    if (!R._freshP) {
      R._freshP = fetch('/api/freshness')
        .then((resp) => (resp.ok ? resp.json() : null))
        .then((j) => (j && j.over) || {})
        .catch(() => ({}));
    }
    return R._freshP;
  },
  _freshP: null,
  // 单个时效段 → {html, stale, title}；stale/title 只在命中超预算数据集时给出
  _asOfSeg(s, over) {
    if (!Array.isArray(s)) return { html: s ? R.esc(String(s)) : '' };
    if (!s[1]) return { html: '' };
    const tier = R.TIERS[s[0]];
    const chip = tier
      ? ` <span class="re-tier re-tier--${tier}" title="${R.TIER_DEF[tier].tip}">${R.TIER_DEF[tier].name}</span>`
      : '';
    const paths = s[2] ? (Array.isArray(s[2]) ? s[2] : [s[2]]) : [];
    // 多个数据集命中时只报超出最多的那条（同 options_structure 有两条预算不同的检查）
    let hit = null;
    paths.forEach((p) => {
      const o = over[p];
      if (o && (!hit || o.age - o.budget > hit.age - hit.budget)) hit = o;
    });
    const mark = hit ? ` · 超预算 ${hit.age - hit.budget} 天` : '';
    return {
      html: `${R.esc(String(s[0]))} ${R.esc(String(s[1]))}${chip}${mark}`,
      stale: Boolean(hit),
      title: hit ? R.esc(`${hit.note}：落后 ${hit.age} 天 / 预算 ${hit.budget} 天`) : '',
    };
  },
  // 月频发布滞后：取一组观测日的最早–最晚，拼成「月频 起–止」时效段（配合 asOf 用）
  asMonth: (dates) => {
    const d = (dates || []).filter(Boolean).sort();
    return d.length ? `月频 ${d[0]}–${d[d.length - 1]}` : '';
  },
  ts: (arr) => (arr || []).map((p) => p.date),
  vs: (arr) => (arr || []).map((p) => p.value),

  // 四线曲线快照（当前 / 1周前 / 1月前 / 3月前，rates 入口页 + 收益率曲线页共用）
  curveCompare(id, tenors) {
    return R.mkChart(id, (colors) =>
      R.lineOption(
        {
          legend: { data: ['当前', '1周前', '1月前', '3月前'] },
          tooltip: { trigger: 'axis', valueFormatter: (v) => `${Number(v).toFixed(2)}%` },
          xAxis: {
            type: 'category',
            data: tenors.map((t) => t.tenor),
            axisLabel: { color: colors.muted, fontSize: 10 },
            axisLine: { lineStyle: { color: colors.border } },
          },
          yAxis: {
            type: 'value',
            scale: true,
            axisLabel: { color: colors.muted, formatter: '{value}%' },
            splitLine: { lineStyle: { color: colors.grid } },
          },
          series: [
            {
              name: '当前',
              type: 'line',
              data: tenors.map((t) => t.current),
              symbol: 'circle',
              symbolSize: 6,
              lineStyle: { color: colors.blue, width: 2 },
              itemStyle: { color: colors.blue },
              connectNulls: true,
            },
            {
              name: '1周前',
              type: 'line',
              data: tenors.map((t) => t.prev_1w),
              symbol: 'none',
              lineStyle: { color: colors.gray, type: 'dashed', width: 1.5 },
              connectNulls: true,
            },
            {
              name: '1月前',
              type: 'line',
              data: tenors.map((t) => t.prev_1m),
              symbol: 'none',
              lineStyle: { color: colors.orange, type: 'dashed', width: 1.5 },
              connectNulls: true,
            },
            {
              name: '3月前',
              type: 'line',
              data: tenors.map((t) => t.prev_3m),
              symbol: 'none',
              lineStyle: { color: colors.red, type: 'dashed', width: 1.5 },
              connectNulls: true,
            },
          ],
        },
        colors
      )
    );
  },

  // ── 历史坐标图：把当前读数放回历史分布（BW Research 周报 THE CONTEXT 样式）──
  // data = [[date, value], …]（升序）；opts.window = 滚动窗口观测数（默认 5），opts.unit = 变化量单位。
  // 画的是「近 N 个观测变化量」的分布：山形 = 直方图密度，深色带 = 中间 50%（IQR），
  // 实心点 = 本窗口，空心圈 = 上一窗口，金色虚线 = 零轴。返回 { option, cur, prev, pct }
  // （pct = 本窗口变化量的历史分位）；样本不足（<20 个窗口）返回 null，
  // 调用方给空 option 让 mkChart 走空态。canvas 不认 var()/color-mix，
  // 颜色一律用 R.colors() 解析值，透明度用 hex 后缀。
  histContext(data, colors, opts = {}) {
    const c = colors || R.colors();
    const win = opts.window || 5;
    const vals = (data || []).map((p) => Number(p && p[1])).filter(Number.isFinite);
    const chg = [];
    for (let i = win; i < vals.length; i++) chg.push(vals[i] - vals[i - win]);
    if (chg.length < 20) return null;
    const sorted = [...chg].sort((a, b) => a - b);
    const q = (t) => sorted[Math.floor(t * (sorted.length - 1))];
    const q25 = q(0.25),
      q75 = q(0.75);
    const cur = chg[chg.length - 1],
      prev = chg[chg.length - 2];
    const pct = Math.round((chg.filter((v) => v <= cur).length / chg.length) * 100);
    const NB = opts.bins || 26;
    const lo = sorted[0],
      hi = sorted[sorted.length - 1];
    const w = (hi - lo) / NB || 1;
    const bins = new Array(NB).fill(0);
    chg.forEach((v) => {
      bins[Math.min(NB - 1, Math.max(0, Math.floor((v - lo) / w)))]++;
    });
    const centers = bins.map((_, i) => lo + w * (i + 0.5));
    const fmt = (v) => (v > 0 ? '+' : '') + Number(v).toFixed(1) + (opts.unit || '');
    const option = {
      tooltip: {
        trigger: 'item',
        formatter: (p) =>
          p.seriesName === '分布'
            ? `${fmt(p.value[0] - w / 2)} ~ ${fmt(p.value[0] + w / 2)} · ${p.value[1]} 个窗口`
            : `${p.seriesName}：${fmt(p.value[0])}`,
      },
      // 与同一排的普通折线图共用一套绘图区：上下 30 / 右 20 取主题值，左 28 补上
      // 「对面那张图有 y 轴刻度」让出的宽度 —— 密度图 y 轴全隐，containLabel 不会自己留出这 28px，
      // 不显式给则两张图的绘图区差一截（VIX 期限结构 / 历史坐标实测 182 vs 224 高、28 vs 8 左）。
      // keepLeft：窄画布上不让 _clampGrid 把这 28px 压成 8（压了与并排卡又错开 20px）。
      grid: { left: 28, right: 20, top: 30, bottom: 30, containLabel: true, keepLeft: true },
      xAxis: {
        type: 'value',
        // 单位不进每档标签：七格里重复七个「点」把标签撑宽，轴下一行更挤；单位已在 tooltip 与卡内注脚
        axisLabel: { formatter: (v) => (v > 0 ? '+' : '') + Number(v).toFixed(1) },
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { show: false },
      },
      // 密度无单位：y 轴全隐（语义选择，非主题覆盖）；min:0 保证散点落在基线上
      yAxis: {
        type: 'value',
        min: 0,
        axisLabel: { show: false },
        axisLine: { show: false },
        splitLine: { show: false },
      },
      series: [
        {
          name: '分布',
          type: 'line',
          data: centers.map((x, i) => [x, bins[i]]),
          smooth: 0.6,
          symbol: 'none',
          lineStyle: { color: c.gray, width: 1 },
          areaStyle: { color: c.gray + '33' },
          z: 1,
          markArea: { silent: true, itemStyle: { color: c.gray + '4d' }, data: [[{ xAxis: q25 }, { xAxis: q75 }]] },
          markLine: {
            silent: true,
            symbol: 'none',
            label: { show: false },
            lineStyle: { color: c.orange, type: 'dashed', width: 1 },
            data: [{ xAxis: 0 }],
          },
        },
        {
          name: '上一窗口',
          type: 'scatter',
          data: [[prev, 0]],
          symbolSize: 7,
          z: 3,
          itemStyle: { color: 'transparent', borderColor: c.gray, borderWidth: 1.5 },
        },
        { name: '本窗口', type: 'scatter', data: [[cur, 0]], symbolSize: 9, z: 4, itemStyle: { color: c.blue } },
      ],
    };
    return { option, cur, prev, pct, win };
  },

  // 请求失败时向多个容器注入错误提示（线上为静态导出，本地为 server）
  // 段级失败占位。hint 缺省时只给「不指名命令」的通用建议 —— 写死 ./bin/fetch_fred
  // 对非 FRED 页是错的（美债页会被告知去跑一个与本页无关的脚本）。
  fail(ids, e, hint = '线上请确认对应数据源已更新后重新部署') {
    ids.forEach((id) => {
      const el = document.getElementById(id);
      // 与 setSection 同法：报错占位也不该把小节标题一并清掉
      if (el) {
        el.querySelectorAll(':scope > :not(header)').forEach((n) => n.remove());
        el.insertAdjacentHTML(
          'beforeend',
          `<div class="re-error">加载失败：${e.message}<br>本地请确认 uv run python -m src.server 已启动；${hint}</div>`
        );
      }
    });
  },

  // ECharts 配色：全部回读 tokens.css / app.css 的 CSS 变量（单一来源，禁止字面色值）。
  // 键名保持不变，各页 optionFn 调用点不动；主题切换时重新调用即拿到新主题值。
  colors() {
    const v = (n) => getComputedStyle(document.body).getPropertyValue(n).trim();
    return {
      text: v('--text-secondary'),
      muted: v('--text-dim'),
      border: v('--border'),
      grid: v('--border-light'),
      bg: v('--surface'),
      blue: v('--color-brand'),
      orange: v('--color-warn'),
      green: v('--color-up'),
      red: v('--color-down'),
      gray: v('--color-neutral'),
      purple: v('--chart-purple'),
      cyan: v('--chart-cyan'),
      // 文字档（ECharts label / axisLabel / markLine 标注等**图上写字**用这三个）：
      // green/red/orange 是图形档，亮色主题下做文字只有 3.6:1 不达 AA（tokens.css 已注明
      // 「-text 档只给 color: 用」）；对比度回归测试扫不到 JS 对象键，故单源在这里给齐。
      greenText: v('--color-up-text'),
      redText: v('--color-down-text'),
      orangeText: v('--color-warn-text'),
      // brand 的文字档是 --accent-ink（AGENTS §8：亮 #155ecb 5.69:1、暗 #a5d3ff），
      // 蓝色标注字一律用它，不要拿图形档 blue 写字
      blueText: v('--accent-ink'),
    };
  },

  // 用户本地今天（ISO YYYY-MM-DD，可传偏移天数）：展示给用户的时间节点基准
  // （倒计时/窗口过滤）。不用数据 as_of（可能滞后），也不用 toISOString()（UTC 在西区时区差一天）
  todayISO: (offsetDays = 0) => {
    const t = new Date(Date.now() + offsetDays * 864e5);
    return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;
  },

  // 下一场未结束会议（end_day >= 今天）：静态 JSON 冻结了构建期日历，按打开时间从
  // meetings 重选；旧 JSON 无 meetings 时回退 next。注意 end_day 是日号（int），
  // 必须先拼成完整 ISO 串再与 todayISO 比较（int 对日期串是 NaN 比较恒 false）
  nextMeeting: (fomc) => {
    const list = fomc?.meetings || (fomc?.next ? [fomc.next] : []);
    const today = R.todayISO();
    const isoEnd = (m) => `${m.year}-${String(m.month).padStart(2, '0')}-${String(m.end_day).padStart(2, '0')}`;
    return list.find((m) => m && isoEnd(m) >= today) || null;
  },

  // 时间轴标签简写 M/D（各页 time 轴 axisLabel.formatter 共用，免逐页重写）
  // 纯日期串按本地午夜解析（new Date("YYYY-MM-DD") 是 UTC 午夜，西区时区会错位一天）
  md: (v) => {
    const t = new Date(typeof v === 'string' && v.length === 10 ? v + 'T00:00:00' : v);
    return `${t.getMonth() + 1}/${t.getDate()}`;
  },

  // HTML 转义（Polymarket / SEC 等外部原文入 innerHTML 前必过）
  esc: (s) =>
    String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;'),

  // 迷你走势缩略图（状态卡里的均值线缩略，SVG polyline，不建 ECharts 实例）
  // pts: [{date, value}, …]；少于 2 点返回 ''（无走势可言）
  spark(pts, w = 96, h = 30) {
    if (!pts || pts.length < 2) return '';
    const vs = pts.map((p) => p.value);
    const min = Math.min(...vs),
      max = Math.max(...vs),
      span = max - min || 1e-9;
    const xy = (i, v) =>
      `${((i / (pts.length - 1)) * w).toFixed(1)},${(h - 3 - ((v - min) / span) * (h - 6)).toFixed(1)}`;
    const [lx, ly] = xy(vs.length - 1, vs[vs.length - 1]).split(',');
    return `<svg class="pm-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <polyline points="${vs.map((v, i) => xy(i, v)).join(' ')}" fill="none" stroke="var(--accent)" stroke-width="1.5" opacity=".85"/>
      <circle cx="${lx}" cy="${ly}" r="2" fill="var(--accent)"/></svg>`;
  },

  // 价位格式化：$80K / $2.6K / $2.89（价位阶梯用，避免 5 位数挤爆窄列）
  usd: (v) =>
    v == null
      ? ''
      : v >= 1e6
        ? `$${(v / 1e6).toFixed(2)}M`
        : v >= 1e3
          ? `$${(v / 1e3).toFixed(v >= 1e5 ? 0 : 1)}K`
          : `$${v.toFixed(2)}`,
  // 距锚点（现价）偏离：+13.5% / -8.2%；无锚点或无价位返回 ''
  dist: (v, anchor) =>
    v == null || !anchor ? '' : `${v / anchor - 1 >= 0 ? '+' : ''}${((v / anchor - 1) * 100).toFixed(1)}%`,

  // 归类 chips（预测市场面板共用：中文名 + 均概率 + 7 日变动 + 合约数 + 中位触及档）
  pmChip(c) {
    const pct = (v) => (v == null ? '—' : `${(v * 100).toFixed(1)}%`);
    const chg = c.chg7d == null ? '' : `${c.chg7d > 0 ? '+' : ''}${c.chg7d.toFixed(1)}pp`;
    const pv = c.pivot
      ? `<span class="pv" title="归类内概率最接近 50% 的档位（市场对赌的价位）${c.pivot.dist ? ` · 距现价 ${c.pivot.dist}` : ''}">${R.usd(c.pivot.strike)}</span>`
      : '';
    return (
      `<span class="pm-chip${c.miss ? ' miss' : ''}"${c.miss ? ' title="未命中归类规则，请补归类关键词"' : ''}>${R.esc(c.name)} <b>${pct(c.prob)}</b>` +
      `<span class="chg ${c.chg7d > 0 ? 'up' : c.chg7d < 0 ? 'down' : ''}">${chg}</span>` +
      pv +
      `<span class="n">${c.count} 档</span></span>`
    );
  },

  // 归类均值概率多线图（预测市场面板共用）：日期轴取并集，每归类一条线，y 轴 0–100%。
  // 用法：R.mkChart(id, c => R.probLines(clusters, c))（clusters 需带 series）
  probLines(clusters, colors) {
    const c = colors || R.colors();
    const dates = [...new Set(clusters.flatMap((x) => x.series.map((p) => p.date)))].sort();
    return R.lineOption(
      {
        legend: { data: clusters.map((x) => x.name), type: 'scroll', textStyle: { color: c.text, fontSize: 11 } },
        tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '—' : `${(v * 100).toFixed(1)}%`) },
        grid: { left: 8, right: 12, top: 36, bottom: 24 },
        xAxis: {
          type: 'category',
          data: dates,
          axisLabel: { color: c.muted, fontSize: 10, formatter: (v) => R.md(v) },
          axisLine: { lineStyle: { color: c.border } },
        },
        yAxis: {
          type: 'value',
          max: 1,
          axisLabel: { color: c.muted, fontSize: 10, formatter: (v) => `${(v * 100).toFixed(0)}%` },
          splitLine: { lineStyle: { color: c.grid } },
        },
        series: clusters.map((x) => {
          const m = Object.fromEntries(x.series.map((p) => [p.date, p.value]));
          return {
            name: x.name,
            type: 'line',
            showSymbol: false,
            smooth: true,
            lineStyle: { width: 2 },
            data: dates.map((dt) => m[dt] ?? null),
          };
        }),
      },
      c
    );
  },

  // 图表默认项骨架（顶层浅合并；legend/grid 深一层）：统一 legend 样板与 grid 边距，
  // 页面只传差异部分：R.mkChart(id, (colors) => R.lineOption({ legend: { data: [...] }, series: [...] }, colors))
  // 图例色标（形状 + 取色）由 echarts-theme.js 的 reSyncLegend 统一推导，尺寸走主题默认 18×6。
  lineOption(over, colors) {
    const c = colors || R.colors();
    const base = {
      legend: { top: 4, right: 8, icon: 'rect', textStyle: { color: c.text, fontSize: 11 } },
      // 边距只给「绘区外留白」：echarts-theme.js 的主题 grid 已设 containLabel: true
      // （实测会合并进这里出的每张图），轴标签/轴名的宽度由它自己算。
      // 原来写 left: 48 = 与 containLabel 重复留白：窄屏（390px 下画布只 220px）
      // 绘图区被挤到 110px 左右，曲线/柱子糊成一团；改后轴标签宽 20–44px 的图
      // 各拿回 30–40px。页面确实需要额外留白（线尾 endLabel、双轴）时自己传 left/right。
      grid: { top: 36, left: 8, right: 16, bottom: 24 },
    };
    const out = Object.assign({}, base, over);
    if (over && over.legend) out.legend = Object.assign({}, base.legend, over.legend);
    if (over && over.grid) out.grid = Object.assign({}, base.grid, over.grid);
    reSyncLegend(out);
    return out;
  },

  // 建图 + 注册主题联动（Cmd+T 时自动重渲染）：按主题名 init（未显式配色的 series
  // 走主题 color 数组兜底，不再漏出 ECharts 默认紫）；切换时重注册 + dispose 重建
  // （ECharts 主题只在 init 生效，同实例 setOption 换不掉主题默认值）。
  // 重建后页面持有的旧引用会失效，故按 id 登记当前实例，页面用 R.getChart(id) 取最新。
  //
  // 空数据统一兜底（AGENTS.md「README 式空状态」）：所有 series 都无有效点时不画空坐标系，
  // 给原因 + 修复命令。单点守在这里，51 个 mkChart 调用页不必各自判空。
  // 口径：无 dataset/非数组 series/纯 graphic 图（已 grep 确认），故只看 series[].data；
  // 数组点（candlestick/OHLC）算有值，对象点看 value。
  _hasPoint(s) {
    return (
      Array.isArray(s?.data) &&
      s.data.some((v) => v != null && v !== '' && (Array.isArray(v) || typeof v !== 'object' || v.value != null))
    );
  },
  isEmptyOption(opt) {
    const ser = opt && opt.series ? [].concat(opt.series) : [];
    return !ser.some((s) => R._hasPoint(s));
  },
  // 图表读屏描述单源（配合 echarts-theme.js 的 aria.enabled）。
  // 必须给 description：ECharts 自动生成的文案会把「前 10 项原始数据」念出来
  // （实测 vix_long_chart：「其中，前10项是——1731945600000，16.35，1732032000000，17.16…」），
  // description 是整段替换，不是追加。
  // 材料：所在小节的 h2 标题（Section 单源）+ series 名称与类型，不逐图手写文案。
  _ariaText(opt, dom) {
    if (opt && opt.aria && opt.aria.description) return opt.aria.description;
    // 标题取最近的小节：静态 Section 是 .re-sec，JS 生成的卡是 .re-section。
    // 不能只写 .re-section —— Section 的内层 .re-panel（pricing 的 rp-triple-panel）
    // 会成为最近命中，而 h2 在外层 .re-sec 上，标题就取丢了。
    const sec = dom.closest(
      '.re-sec, .re-section, .tech-ov-card, .corr-matrix-pane, .corr-drill-panel, .corr-insight-card'
    );
    const h = sec ? sec.querySelector('h2, .tech-ov-hist-title, .corr-pane-title, .corr-insight-head b') : null;
    const title = h ? h.textContent.trim() : '';
    const ser = opt && opt.series ? [].concat(opt.series) : [];
    const TYPES = {
      line: '折线图',
      bar: '柱状图',
      scatter: '散点图',
      candlestick: 'K 线图',
      heatmap: '热力图',
      pie: '饼图',
      radar: '雷达图',
      effectScatter: '散点图',
      custom: '区间带',
    };
    const types = [...new Set(ser.map((s) => TYPES[s.type] || s.type).filter(Boolean))].join('与');
    const names = [...new Set(ser.map((s) => s.name).filter(Boolean))];
    const tail = names.length ? `，${ser.length} 个系列：${names.join('、')}` : '';
    return `${title || '图表'}${types ? `（${types}）` : ''}${tail}。具体数值见本页表格与读数。`;
  },
  // 窄屏压缩「左侧栅格外边距」（全站图表唯一出口）。
  // 背景：echarts-theme.js 的主题 grid 带 containLabel: true，轴标签宽度由 ECharts
  // 自己算；但 38 处页面声明又传了桌面尺度的数字 left（48–110px），两者相加 =
  // 轴标签的位留了两遍。390px 屏下画布只 218–262px，left:48 就是白吃 20%+ 绘图区
  // （最差的 /liquidity/operations/ 柱图只剩 50px）。实测仅压 left 就回收 ~1900px。
  // 只在画布 <480px 生效（桌面一行像素不动），且跳过 containLabel:false 的图
  // （那类 left 就是轴标签本身的位子，如 rates/yield-curve 的 yc_change）。
  // 另一个例外：网格声明了 keepLeft: true 的（left 不是给轴标签让位，而是要与并排卡另一张图
  // 的绘图区同宽，如 VIX 历史坐标的密度图：y 轴全隐，containLabel 不会自己留出那 28px），
  // 压了它两张图就错开 20px。标记键不论画布宽窄都从 option 里摘掉，不进 setOption。
  // right 不动：它可能是双轴右轴名 / 柱末数值标注（vol-cross-chart）/ 线尾 endLabel
  // 的位子，containLabel 不保护这些，压了会把标注裁出画布。
  _clampGrid(opt, w) {
    if (!opt || !opt.grid) return opt;
    const grids = Array.isArray(opt.grid) ? opt.grid : [opt.grid];
    const kept = grids.filter((g) => g && g.keepLeft);
    kept.forEach((g) => delete g.keepLeft);
    if (!w || w >= 480) return opt;
    grids.forEach((g) => {
      if (!g || g.containLabel === false || kept.includes(g)) return;
      if (typeof g.left === 'number') g.left = Math.min(g.left, 8);
    });
    return opt;
  },
  // 窄屏线宽：画布 < 480 时统一乘 0.7（下限 1）。按比例缩而不是压到一个定值，
  // 主次线宽关系（如价格 2.2 / 对比 1.4）才保得住；多序列图上 2px 线会互相盖掉
  _clampStroke(opt, w) {
    if (!opt || !opt.series || !w || w >= 480) return opt;
    (Array.isArray(opt.series) ? opt.series : [opt.series]).forEach((s) => {
      const width = s && s.lineStyle && s.lineStyle.width;
      if (typeof width === 'number') {
        // 乘 7 再除 10：写 0.7*10 会因浮点误差把 1.5 算成 1.0（实测 10.4999…），次线与参考线就并成一档
        s.lineStyle.width = Math.max(1, Math.round(width * 7) / 10);
      }
    });
    return opt;
  },
  // 渲染后校准：图例换行后压进绘图区、横轴日期标签相贴 —— 两件事都只有布局完才知道，
  // 只能渲染后量一次再改。单源在这里，页面不各写一套边距。
  // 图例：R.lineOption 的基础 grid.top 36 只挡住单行图例（盒底 24.9）；画布窄到图例换行
  // 时盒底变 ~45.9，第二行就落进绘图区，曲线摸到顶边即穿字（实测 390 宽下 metals /
  // liquidity / treasury / yield-curve 各图，页子里填的 top 12/20/40/44 都挡不住）。
  // 轴标签：hideOverlap 只挡真正重叠，间距 0.3–1.6px 的相邻标签照画，渲染出来连成
  // 「9/2910/1」；降一档 splitNumber 即拉开到 20px 以上（实测 9 个标签 → 5 个）。
  // 只做几轮：pass 封顶 3；改完必须等下一帧再量 —— setOption 会同步换模型，但标签/图例
  // 的几何要等到 flush 之后，同一 tick 里量到的是旧位子（纵轴降档那一步就永远不触发）。
  // 顶边记在 chart.__fitTop0，图例收回单行时会退回去；放不下（320px 画布上三四排图例）
  // 不硬挤绘图区，改成单行分页图例。两者在下次主题重建 / 跨 480px 重建时都从页面 option 重算。
  _fitAfterRender(chart, host, pass = 0) {
    try {
      if (!chart || !host || (chart.isDisposed && chart.isDisposed()) || host.clientWidth < 80 || pass > 3) return;
      const zr = chart.getZr();
      if (!zr || !zr.storage) return;
      // 多 grid 小倍图（treasury 的 2×2）：grid 与图例不是一对一，跳过。getComponent 只回
      // 第一个 grid，得看 option 里的个数才算得准。
      const gopt = chart.getOption().grid;
      if (gopt && gopt.length > 1) return;
      const gs = chart.getModel().getComponent('grid');
      const grid = Array.isArray(gs) ? (gs.length === 1 ? gs[0] : null) : gs;
      const rect = grid && grid.coordinateSystem ? grid.coordinateSystem.getRect() : null;
      if (!rect) return;

      // ① 顶部图例画进了绘图区 → 把绘图区顶边顶到图例下方 6px；图例收回单行后
      //    （canvas 变宽）再放回原位，避免顶上去就回不来。__fitTop0 记首帧的顶边，
      //    render() 重建会换新实例，自然重置。底部图例（盒心在绘图区下半）、左侧竖排
      //    图例（与绘图区无横向重叠）由下面两个条件排除。
      if (chart.__fitTop0 == null) chart.__fitTop0 = rect.y;
      const lm = chart.getModel().getComponent('legend');
      if (lm && lm.get('show') !== false && lm.get('type') !== 'scroll') {
        const view = chart.getViewOfComponentModel(lm);
        if (view && view.group) {
          const bb = view.group.getBoundingRect();
          const lx = view.group.x + bb.x;
          const ly = view.group.y + bb.y;
          const hOverlap = Math.min(lx + bb.width, rect.x + rect.width) - Math.max(lx, rect.x);
          if (hOverlap > 0 && ly < rect.y + rect.height * 0.5) {
            const need = Math.ceil(ly + bb.height + 6);
            // 绘图区留够 ~70px：320px 视口上 6–8 条序列的图例能排三四排，顶下去只会把
            // 绘图区压成一条缝。底部轴区（轴标签 + dataZoom 滑块）实测 42–70px，从当前矩形反推。
            const bottomReserve = host.clientHeight - (rect.y + rect.height);
            const room = Math.max(chart.__fitTop0, host.clientHeight - bottomReserve - 70);
            if (need > room) {
              chart.setOption({ legend: { type: 'scroll' } });
              R._fitLater(chart, host, pass + 1);
              return;
            }
            const target = Math.max(chart.__fitTop0, Math.min(need, room));
            if (Math.abs(target - rect.y) > 0.5) {
              chart.setOption({ grid: { top: target } });
              R._fitLater(chart, host, pass + 1);
              return;
            }
          }
        }
      }

      // ② 轴标签同排相贴 → 降一档 splitNumber 重排
      //   hideOverlap 只挡真正重叠，间距 0.3–1.6px 照画，渲染出来连成「9/2910/1」；
      //   纵轴也会：图例换行后绘图区变矮，原本宽裕的刻度挤成 1.3px（yield-curve 第四张）。
      //   category 轴不认 splitNumber，写了 interval 的轴也不听，都跳过。
      const opt = chart.getOption();
      const pick = (list) => (list && list.length === 1 ? list[0] : null);
      const splittable = (a) =>
        a &&
        (a.type === 'time' || a.type === 'value' || a.type === 'log') &&
        a.interval == null &&
        !(a.axisLabel && a.axisLabel.rotate);
      const lower = (axisKey, a) => {
        const sp = a.splitNumber || 5;
        if (sp <= 2) return false;
        chart.setOption({ [axisKey]: { splitNumber: Math.max(2, sp - 1) } });
        R._fitLater(chart, host, pass + 1);
        return true;
      };
      const xa = pick(opt.xAxis);
      const ya = pick(opt.yAxis);
      if (!splittable(xa) && !splittable(ya)) return;
      // 轴标签盒子：按 band 把 tspan 分到横轴/纵轴两组（旋转/斜切标签的轴对齐包围盒不代表墨迹，跳过）
      const xBoxes = [];
      const yBoxes = [];
      zr.storage.getDisplayList().forEach((el) => {
        if (!el || el.type !== 'tspan' || !el.style || !el.style.text) return;
        const m = el.getComputedTransform ? el.getComputedTransform() : null;
        if (m && (Math.abs(m[1]) > 0.01 || Math.abs(m[2]) > 0.01)) return;
        if (Math.abs(el.rotation || 0) > 0.01) return;
        const r = el.getBoundingRect().clone();
        if (m) r.applyTransform(m);
        const cx = r.x + r.width / 2;
        if (
          r.y >= rect.y + rect.height - 1 &&
          r.y <= rect.y + rect.height + 30 &&
          cx > rect.x - 6 &&
          cx < rect.x + rect.width + 6
        )
          xBoxes.push({ x: r.x, y: r.y, w: r.width, h: r.height });
        if (r.x + r.width <= rect.x + 2 && r.y >= rect.y - 2 && r.y + r.height <= rect.y + rect.height + 2)
          yBoxes.push({ x: r.x, y: r.y, w: r.width, h: r.height });
      });
      // 横轴：time 轴双层标签（年/月 与 日）各占一行，跨行比间距全是假阳性，先按 y 分行；
      // 纵轴单列，直接按 y 排。两边都只看同一条轴线上的相邻标签。
      const xGap = (() => {
        if (xBoxes.length < 2) return Infinity;
        const rows = [];
        xBoxes
          .sort((a, b) => a.y - b.y)
          .forEach((b) => {
            const row = rows.find((g) => Math.abs(g[0].y - b.y) <= 3);
            if (row) row.push(b);
            else rows.push([b]);
          });
        let min = Infinity;
        rows.forEach((row) => {
          row.sort((a, b) => a.x - b.x);
          for (let i = 1; i < row.length; i++) min = Math.min(min, row[i].x - (row[i - 1].x + row[i - 1].w));
        });
        return min;
      })();
      const yGap = (() => {
        if (yBoxes.length < 2) return Infinity;
        const col = yBoxes.slice().sort((a, b) => a.y - b.y);
        let min = Infinity;
        for (let i = 1; i < col.length; i++) min = Math.min(min, col[i].y - (col[i - 1].y + col[i - 1].h));
        return min;
      })();
      if (xa && splittable(xa) && xGap < 2 && lower('xAxis', xa)) return;
      if (ya && splittable(ya) && yGap < 2) lower('yAxis', ya);
    } catch (e) {
      /* 显示微调：算不出来就保持原样，不能让图渲染不出来 */
    }
  },
  // 下一帧再量（setOption 后的几何要等 flush）
  _fitLater(chart, host, pass) {
    if (window.requestAnimationFrame) requestAnimationFrame(() => R._fitAfterRender(chart, host, pass));
  },
  mkChart(id, option, opts) {
    const dom = typeof id === 'string' ? document.getElementById(id) : id;
    if (!dom) return null;
    dom.classList.add('skeleton'); // 骨架屏占位（app.css .skeleton）：首次 setOption 后摘除，主题重建不重复挂
    // echarts 是 defer 脚本（不阻塞 HTML 解析），页面在数据 fetch 回来后可能早于它执行完。
    // 先登记，DOMContentLoaded 时由 _flushCharts 补画（见文件末尾）。option 是页面传入的
    // 渲染回调，数据已被它捕获，重放时按当时的宽度与主题重算。
    if (!window.echarts) {
      // DCL 已触发还缺 echarts = defer 脚本加载失败，不会再有第二次补画机会，就地报错。
      // 不能用 readyState 判：它解析完就变 interactive，而 defer 脚本在那之后才执行。
      if (R._dclFired) {
        if (typeof id === 'string') R._failChart(id);
        throw new Error('echarts 未就绪：/vendor/echarts.min.js 未能加载');
      }
      if (typeof id === 'string') R._pendingCharts.set(id, option);
      return null;
    }
    // 同一容器重绘前先释放旧实例、主题监听器与 ResizeObserver（SPA 切标/重渲染不泄漏）
    R.disposeChart(dom);
    // 独立当卡面的 .re-chart（11 个 Section 页）：自身有边框但 padding 为 0，画布直接贴边，
    // y 轴标签离卡边只剩 grid.left；垫一层卡面同款内距（special.css .re-section 的 16px 20px），
    // 与 .re-section 卡里的图（equities 等）对齐。嵌在卡内的 .re-chart（fx/treasury）不垫（避免卡中卡）。
    const NESTED = dom.closest('.re-section, .re-panel');
    if (dom.classList.contains('re-chart') && !NESTED && !dom.querySelector(':scope > .re-chart-pad')) {
      const pad = document.createElement('div');
      pad.className = 're-chart-pad';
      dom.appendChild(pad);
    }
    const host = dom.querySelector(':scope > .re-chart-pad') || dom;
    const render = () => {
      if (window.registerMacroTheme) registerMacroTheme();
      // optionFn 第二参传画布宽：需要按宽度换布局的图用（如 treasury 2x2 小倍图宽屏 2×2 / 窄屏 1×4）。
      // 重建时机与 _clampGrid 同步（ResizeObserver 跨 480px 分界才重建），宽度换挡时布局跟着换。
      const opt = R._clampStroke(
        R._clampGrid(option(R.colors(), host.clientWidth), host.clientWidth),
        host.clientWidth
      );
      opt.aria = Object.assign({}, opt.aria, { description: R._ariaText(opt, dom) });
      if (R.isEmptyOption(opt)) {
        // 空态：不 init、不注册主题/resize（无实例可重绘）；只铺一次文案，避免主题循环重复写
        dom.classList.remove('skeleton');
        if (!dom.querySelector('.re-empty')) {
          dom.innerHTML =
            '<div class="re-empty">该指标暂无可用数据（未发布、超出回溯窗口或拉取失败）<br>' +
            '确认数据源后重新部署：对应 ./bin/fetch_* → gh workflow run deploy-pages.yml</div>';
        }
        return null;
      }
      dom.querySelector('.re-empty')?.remove(); // 空态文案先让位再 init（ECharts 要求容器为空，否则告警）
      const chart = echarts.init(host, R.isDark() ? 'macroDark' : 'macro');
      chart.setOption(opt);
      R._fitLater(chart, host, 0);
      dom.classList.remove('skeleton');
      if (typeof id === 'string') R._charts.set(id, chart);
      if (opts && typeof opts.onRender === 'function') opts.onRender(chart);
      return chart;
    };
    let chart = render();
    if (!chart) return null;
    let dirtyTheme = false;
    const entry = { chart, ro: null, onTheme: null, id: typeof id === 'string' ? id : null };
    entry.onTheme = () => {
      if (host.clientWidth === 0) {
        // 隐藏 Tab 下不向 0×0 容器重建，待恢复可见时由 ResizeObserver 统一重建
        dirtyTheme = true;
        return;
      }
      dirtyTheme = false;
      try {
        chart.dispose();
      } catch (e) {
        /* 已被外部 dispose */
      }
      chart = render();
      entry.chart = chart;
    };
    window.addEventListener('theme-changed', entry.onTheme);
    // 栅格边距在 render 时按当时宽度算（_clampGrid），所以跨过窄屏/宽屏分界得重建；
    // 只在布尔翻转时重建（一个图最多重建几次），resize 中间帧仍只走 chart.resize()
    let narrow = dom.clientWidth < 480;
    entry.ro = new ResizeObserver(() => {
      if (host.clientWidth === 0) return;
      const n = host.clientWidth < 480;
      if (!dirtyTheme && n === narrow) {
        chart.resize();
        R._fitLater(chart, host, 0);
        return;
      }
      dirtyTheme = false;
      narrow = n;
      try {
        chart.dispose();
      } catch (e) {
        /* 已被外部 dispose */
      }
      chart = render();
      entry.chart = chart;
    });
    entry.ro.observe(dom);
    R._chartCleanups.set(dom, entry);
    return chart;
  },

  // id → 当前实例（主题重建后仍有效）；外部 dispose 过的返回 null
  _charts: new Map(),
  _chartCleanups: new Map(),
  disposeChart(id) {
    const dom = typeof id === 'string' ? document.getElementById(id) : id;
    if (!dom) return;
    const prev = R._chartCleanups.get(dom);
    if (prev) {
      R._chartCleanups.delete(dom);
      try {
        prev.ro.disconnect();
      } catch (e) {}
      if (typeof window !== 'undefined' && window.removeEventListener && prev.onTheme) {
        window.removeEventListener('theme-changed', prev.onTheme);
      }
      try {
        if (prev.chart && !prev.chart.isDisposed()) prev.chart.dispose();
      } catch (e) {}
      if (prev.id) R._charts.delete(prev.id);
    }
    if (typeof id === 'string') R._charts.delete(id);
  },
  getChart(id) {
    const c = R._charts.get(id);
    return c && !c.isDisposed() ? c : null;
  },

  // 等 echarts 就绪的图（见 mkChart）。defer 的 echarts 在 DOMContentLoaded 之前执行完，
  // 所以那个时机 flush 一定能拿到实例；拿不到说明 /vendor/echarts.min.js 没加载成。
  // 这时图区不会自己好起来：先把骨架屏换成错误说明（骨架屏的语义是「正在加载」），
  // 再抛给控制台。
  _pendingCharts: new Map(),
  _dclFired: false,
  _CHART_LOAD_FAIL:
    '图表加载失败：/vendor/echarts.min.js 未能取到<br>刷新页面重试；本地请确认 npm run build 产出的 vendor/ 完整',
  _failChart(id) {
    const dom = document.getElementById(id);
    if (!dom) return;
    dom.classList.remove('skeleton');
    dom.innerHTML = `<div class="re-error">${R._CHART_LOAD_FAIL}</div>`;
  },
  _flushCharts() {
    if (!R._pendingCharts.size) return; // 无图页（chart={false}）从不加载 echarts，也就从不入队
    const pending = [...R._pendingCharts];
    R._pendingCharts.clear();
    if (!window.echarts) {
      pending.forEach(([id]) => R._failChart(id));
      throw new Error('echarts 未就绪：/vendor/echarts.min.js 未能加载');
    }
    pending.forEach(([id, option]) => R.mkChart(id, option));
  },

  // 覆盖小节内容但保留构建期渲染的小节标题。
  // 页面以前直接 `getElementById(id).innerHTML = ...` 填一个带 title 的 <Section>，
  // 会把 Section 自己的 <header>（标题 + accent 竖条）一起清掉 —— 实测 7 个页的
  // 「研判」段因此变成裸卡，page-toc 跳过去也没有视觉锚点。逐页手改会漏，收在这里。
  setSection(id, html) {
    const el = document.getElementById(id);
    if (!el) return;
    el.querySelectorAll(':scope > :not(header)').forEach((n) => n.remove());
    el.insertAdjacentHTML('beforeend', html);
  },

  // 请求 + 错误处理
  async get(url) {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return resp.json();
  },

  // 可选端点：任何失败（404 / 网络 / JSON 解析）返回 null 而不抛。
  // 静态导出端 src/export_pages.py 的 _safe() 会跳过当日缺数据的端点，
  // 对应 JSON 可以合法不存在 —— 用 R.get 进 Promise.all 会让整个 await reject，
  // 一个源挂 = 整页空白。缺源段自己渲染空态（R.fail），其余段照常。
  async getOpt(url) {
    try {
      const resp = await fetch(url);
      if (!resp.ok) return null;
      return await resp.json();
    } catch {
      return null;
    }
  },

  // 数据表格（复用 expectations 页的 re-table 样式）
  // keys: 可选，显式指定每列对应的行键；缺省按 Object.keys(row) 顺序取列
  // （行键顺序与列头不一致时会错列，显式 keys 可避免——审计 P1-③）
  // html: true 时单元格用 innerHTML（允许 formatter 返回带 <span> 的着色文本）
  table(headers, rows, formatters = {}, keys = null, html = false) {
    const wrap = document.createElement('div');
    wrap.className = 're-table-wrap';
    const table = document.createElement('table');
    table.className = 're-table';
    const thead = document.createElement('thead');
    const tr = document.createElement('tr');
    // scope="col"：屏幕阅读器才能把单元格读成「列头 + 值」（全站 re-table 单源，改这一处即覆盖各页大表）
    headers.forEach((h) => {
      const th = document.createElement('th');
      th.scope = 'col';
      th.textContent = h;
      tr.appendChild(th);
    });
    thead.appendChild(tr);
    table.appendChild(thead);
    const tbody = document.createElement('tbody');
    const numCol = new Array(headers.length).fill(false); // 含真实数值的列，整列右对齐（含 — 占位）
    const pending = []; // [td, col, isNum] 先收集后统一应用，避免 — 与数值混排时锯齿
    rows.forEach((row) => {
      const r = document.createElement('tr');
      headers.forEach((h, j) => {
        const td = document.createElement('td');
        const key = (keys && keys[j]) || Object.keys(row)[j];
        // 默认格式化器：html 模式下必须转义 —— 未写 formatter 的列往往是名称/代码这类
        // 自由文本（来自 yfinance / Nasdaq / Wikipedia），它们会直接进 innerHTML。
        // 显式 formatter 仍自己负责（它们要返回着色 <span> 等 markup）。
        // textContent 模式不能转义：不解析 HTML，`&` 会被字面量显示成 `&amp;`。
        const asText = (v) => (html ? R.esc(String(v)) : String(v));
        const fmt = formatters[key] || ((v) => (v === null || v === undefined || v === '' ? '—' : asText(v)));
        const cell = fmt(row[key], row);
        if (html) td.innerHTML = cell;
        else td.textContent = cell;
        // 数值列右对齐（纯数字/百分号/负号/单位符号开头），小数位纵向对齐；首列名称保持左对齐。
        // html 模式下先剥标签再测（如 <span>-0.15</span>）；单位前允许空格（如 "+0.5 pct"）
        const plain = html
          ? String(cell)
              .replace(/<[^>]+>/g, '')
              .trim()
          : String(cell).trim();
        const isNum = j > 0 && /^[-+—]?[$€¥]?[\d.,]+\s?(%|x|bp|pct|pp|k|m|b|t)?$/i.test(plain) && plain !== '—';
        pending.push([td, j, isNum]);
        if (isNum) numCol[j] = true;
        r.appendChild(td);
      });
      tbody.appendChild(r);
    });
    table.appendChild(tbody);
    // 统一应用：数值列的所有单元格（含 — 占位）与表头都右对齐，保证列内成线；
    // num 类另挂等宽字体（special.css .re-table td.num，timsun 数字排版纪律）
    pending.forEach(([td, j, isNum]) => {
      if (isNum || numCol[j]) {
        td.style.textAlign = 'right';
        td.classList.add('num');
      }
    });
    numCol.forEach((isNum, j) => {
      if (isNum) thead.rows[0].cells[j].style.textAlign = 'right';
    });
    wrap.appendChild(table);
    return wrap;
  },

  // 数值卡片行（全站 KPI 卡单源）：items = [{label, value, sub, accent, cls, vcolor}]
  //   cls    附加到卡片（如 're-card-wrap' 长文本换行）；vcolor 只给 value 上色（var(--token) 引用）
  //   第二参 rowCls 附加到栅格行（如 're-cards-wide'）；页面不再写内联 grid-template-columns
  cards(items, rowCls) {
    const row = document.createElement('div');
    row.className = 're-cards' + (rowCls ? ' ' + rowCls : '');
    // 双列窄档卡宽骤减（163px），sub 统一换行不截断——调用方不用逐项标 wrap
    const wrapAll = rowCls === 're-cards-2col';
    items.forEach(({ label, value, sub, accent, cls, vcolor }) => {
      const d = document.createElement('div');
      d.className =
        're-card' +
        (accent ? ' re-card-accent' : '') +
        (cls ? ' ' + cls : '') +
        (wrapAll && !(cls || '').includes('re-card-wrap') ? ' re-card-wrap' : '');
      d.innerHTML = `<div class="re-corridor-label">${label}</div>
        <div class="re-corridor-value"${vcolor ? ` style="color:${vcolor}"` : ''}>${value}</div>
        <div class="re-card-sub">${sub || ''}</div>`;
      // 长值（如“3.50% – 3.75%”、“2026-09-16”）按卡片宽度自动缩字号，压成单行；
      // 仅当卡片宽度真正变化时重算（守卫 lastW，避免改字号→高度变→循环触发）
      const v = d.querySelector('.re-corridor-value');
      const wrapCard = d.classList.contains('re-card-wrap');
      let lastW = 0;
      const fit = () => {
        const w = d.clientWidth;
        if (w === lastW) return;
        lastW = w;
        v.style.fontSize = '';
        // 单行宽度必须按 nowrap + Range 量文本自身：.re-card-wrap 的值默认换行（换过行后
        // Range 宽度就是盒子宽，永远判不出溢出），区块盒的 scrollWidth 也恒等于盒子宽
        v.style.whiteSpace = 'nowrap';
        const cur = parseFloat(getComputedStyle(v).fontSize);
        const range = document.createRange();
        range.selectNodeContents(v);
        const textW = range.getBoundingClientRect().width;
        v.style.whiteSpace = '';
        // 留 1px 余量：只差 0.3px 也会折行，缩到刚好相等仍会换行
        if (!textW || textW < v.clientWidth - 0.5) return;
        const need = (cur * (v.clientWidth - 1)) / textW;
        // 低于下限：长文本卡回到换行（不丢字），纯数字卡保持 ellipsis
        if (need < 11 && wrapCard) return;
        v.style.fontSize = Math.max(11, Math.floor(need * 10) / 10) + 'px';
      };
      row.appendChild(d);
      new ResizeObserver(fit).observe(d);
    });
    return row;
  },

  /**
   * 滚动时把悬浮件隐去、停手 idleMs 后再浮出（伴读浮钮 / 「返回顶部」共用）。
   * 为什么单源在这里：两个按钮的创建者不同（浮钮由 ai-chat.js 这个 ESM 建、返回顶部由
   * TopicLayout 的内联脚本建），而 rates-common 是唯一「全站加载、经典脚本、先于两者」的位置。
   * 用 class 而不是内联样式：返回顶部本来就靠 .show 控制显隐，交给 CSS 组合优先级，
   * JS 只负责说「现在在滚」。
   * 拖拽中的浮钮会被跳过（.fab-dragging），不然一边拖一边淡出。
   */
  watchScrollHide: function (selector, idleMs) {
    var sel = selector || '[data-scroll-hide]';
    var idle = typeof idleMs === 'number' ? idleMs : 220;
    var timer = 0;
    var ticking = false;
    var apply = function (hidden) {
      var els = document.querySelectorAll(sel);
      for (var i = 0; i < els.length; i += 1) {
        if (els[i].classList.contains('fab-dragging')) continue;
        els[i].classList.toggle('scroll-away', hidden);
      }
    };
    var onScroll = function () {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(function () {
        ticking = false;
        apply(true);
        clearTimeout(timer);
        timer = setTimeout(function () {
          apply(false);
        }, idle);
      });
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return {
      hide: function () {
        apply(true);
      },
      show: function () {
        apply(false);
      },
    };
  },
};

// 主题由 TopicLayout（专题页）/ SPA 壳统一管理（localStorage 'ticker-toolkit-dark'，无偏好时跟随系统）；
// 本文件只需监听 theme-changed 重绘图表（见上方监听器）

// 自动接管：页面上所有 [data-scroll-hide]（伴读浮钮、返回顶部）滚动时淡出、停手浮现
// 注意是 R. 不是 window.R：本文件用 `const R = {...}` 声明，const 只进全局词法作用域，
// 不挂到 window 上（挂 window 会拿到 undefined，监听静默不生效）。
try {
  R.watchScrollHide('[data-scroll-hide]', 220);
} catch (e) {
  /* 老浏览器没有 classList.toggle 双参时静默跳过：按钮照常常显 */
}

// echarts 是 defer 脚本（见 TopicLayout）：本文件执行时它还不在，DCL 之前才执行完。
// 页面在那一刻前就要图时已由 mkChart 登记，这里补画。
// _dclFired 是判「补画机会是否已经用尽」的唯一依据，mkChart 靠它决定入队还是直接报错。
// typeof window：守卫测试把本文件拼成脚本交给 node 跑，那里没有 window。
if (typeof window !== 'undefined') {
  window.addEventListener('DOMContentLoaded', () => {
    R._dclFired = true;
    R._flushCharts();
  });
}
