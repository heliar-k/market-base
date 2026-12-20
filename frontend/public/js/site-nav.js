// site-nav.js — 全站导航唯一数据源（ESM 单文件：export const + 兼容挂 window）。
//
// 消费方（一份数据，统一 import）：
//   1. src/layouts/TopicLayout.astro → 专题页左侧专题树（构建期渲染）
//   2. js/macro-view.js             → SPA 左侧专题树（运行时渲染）
//
// 结构：sections 按「全球与跨市场 / 美国宏观 / 中国宏观」三段平行组织；
// groups 由 sections 派生平铺，供只遍历一级组的消费方（如 404 页、守卫测试）继续直接读取。
// 约束：每条 label 必须是对应落地页 h1 的连续子串（最佳=相等）。

const SECTIONS = [
  {
    key: 'global',
    caption: '全球与跨市场',
    groups: [
      {
        key: 'assets',
        label: '大类资产',
        page: '/assets/',
        items: [
          { key: 'assets/equities', label: '美股', page: '/assets/equities.html' },
          { key: 'assets/etfs', label: 'ETF', page: '/assets/etfs.html', sub: true },
          { key: 'equities/options', label: '期权市场结构', page: '/assets/equities/options.html', sub: true },
          {
            key: 'equities/positioning',
            label: '持仓追踪（CFTC COT）',
            page: '/assets/equities/positioning.html',
            sub: true,
          },
          { key: 'assets/bonds', label: '债券', page: '/assets/bonds.html' },
          { key: 'assets/commodities', label: '大宗商品', page: '/assets/commodities.html' },
          { key: 'assets/agriculture', label: '农产品和气候', page: '/assets/agriculture.html', sub: true },
          { key: 'assets/metals', label: '贵金属', page: '/assets/metals.html', sub: true },
          { key: 'assets/fx', label: '外汇', page: '/assets/fx.html' },
          { key: 'assets/crypto', label: '加密货币', page: '/assets/crypto.html' },
          {
            key: 'assets/crypto-derivatives',
            label: '加密衍生品 · 资金与杠杆',
            page: '/assets/crypto-derivatives.html',
            sub: true,
          },
          {
            key: 'assets/crypto-options',
            label: '加密期权 · 预测市场',
            page: '/assets/crypto-options.html',
            sub: true,
          },
        ],
      },
      {
        key: 'ai-cycle',
        label: 'AI 产业周期',
        page: '/ai-cycle/',
        items: [{ key: 'ai-cycle/compute', label: 'GPU 算力价格与远期预期', page: '/ai-cycle/compute.html' }],
      },
      { key: 'geo', label: '地缘与政治风险', page: '/geo/' },
    ],
  },
  {
    key: 'us',
    caption: '美国宏观',
    groups: [
      {
        key: 'rates',
        label: '利率',
        page: '/rates/',
        items: [
          { key: 'rates/fed-funds', label: '联邦基金利率', page: '/rates/fed-funds.html' },
          { key: 'rates/yield-curve', label: '收益率曲线', page: '/rates/yield-curve.html' },
          { key: 'rates/pricing', label: '利率定价', page: '/rates/pricing.html' },
        ],
      },
      { key: 'inflation', label: '通胀', page: '/inflation/' },
      { key: 'labor', label: '就业', page: '/labor/' },
      { key: 'treasury', label: '美债', page: '/treasury/' },
      {
        key: 'liquidity',
        label: '流动性',
        page: '/liquidity/',
        items: [
          { key: 'liquidity/transmission-chain', label: '压力指数', page: '/liquidity/transmission-chain.html' },
          { key: 'liquidity/fed-balance-sheet', label: '美联储资产负债表', page: '/liquidity/fed-balance-sheet.html' },
          { key: 'liquidity/operations', label: '公开市场操作', page: '/liquidity/operations.html' },
          { key: 'liquidity/rrp-tga', label: '逆回购与财政部账户', page: '/liquidity/rrp-tga.html' },
          { key: 'liquidity/reserves', label: '银行准备金', page: '/liquidity/reserves.html' },
          { key: 'liquidity/global-dollar', label: '全球美元', page: '/liquidity/global-dollar.html' },
          { key: 'liquidity/subsurface', label: '次表层资金流', page: '/liquidity/subsurface.html' },
        ],
      },
      { key: 'credit', label: '信用', page: '/credit/' },
      { key: 'fed', label: '美联储', page: '/fed/' },
      {
        key: 'vol',
        label: '波动率',
        page: '/volatility/',
        items: [{ key: 'volatility/vix', label: 'VIX', page: '/volatility/vix.html' }],
      },
    ],
  },
  {
    key: 'china',
    caption: '中国宏观',
    groups: [
      {
        key: 'cn-equities',
        label: '中国权益',
        page: '/china/equities/',
        items: [
          { key: 'china/a-shares', label: 'A股宽基与龙头', page: '/china/a-shares.html' },
          { key: 'china/hk-adr', label: '港股与中概股', page: '/china/hk-adr.html' },
        ],
      },
      { key: 'cn-rates', label: '中债与利差', page: '/china/rates/' },
      { key: 'cn-liquidity', label: '央行与流动性', page: '/china/liquidity/' },
      { key: 'cn-credit', label: '社融与信用', page: '/china/credit/' },
      { key: 'cn-inflation', label: '中国通胀与内需', page: '/china/inflation/' },
      { key: 'cn-growth', label: '景气与外贸', page: '/china/growth/' },
    ],
  },
];

export const SITE_NAV = {
  home: { key: 'daily', label: '今日研判', page: '/daily/' },
  spaViews: [
    { view: 'tech', label: '技术分析' },
    { view: 'correlation', label: '关联分析' },
  ],
  sections: SECTIONS,
  groups: SECTIONS.flatMap((s) => s.groups),
};

// 过渡期兼容：仍读 window.SITE_NAV 的模块消费方兜底（经典 <script src> 加载本文件会报错，勿用）
if (typeof window !== 'undefined') window.SITE_NAV = SITE_NAV;
