from pathlib import Path

import pandas as pd
import pytest

from src import consensus
from src.analysis_utils import month_change
from src.china_analysis import generate_cn_growth, generate_cn_inflation
from src.cn_credit_analysis import generate_cn_credit
from src.cn_equity_analysis import generate_cn_equities
from src.cn_liquidity_analysis import generate_cn_liquidity
from src.cn_rates_analysis import generate_cn_rates
from src.fetchers.cgb_fetcher import parse_chinabond_history_html
from src.fetchers.cn_equity_fetcher import parse_csindex_daily, parse_gtimg_kline
from src.fetchers.cn_macro_fetcher import (
    parse_industrial_release,
    parse_pmi_release,
    parse_trade_from_economy_release,
)
from src.fetchers.cn_money_fetcher import (
    compute_omo_net,
    parse_frr_records,
    parse_pbc_omo_html,
    parse_shibor_records,
)
from src.fetchers.pbc_credit_fetcher import (
    _period_yoy,
    parse_credit_funds_htm,
    parse_money_supply_htm,
    parse_report_yoy_html,
    parse_tsf_flow_htm,
    parse_tsf_stock_htm,
)


def test_parse_chinabond_history_html() -> None:
    html = """
    <table>
      <tr><td>中债国债收益率曲线</td><td>2026-12-18</td><td>1.02</td><td>1.03</td><td>1.04</td>
          <td>1.09</td><td>1.25</td><td>1.33</td><td>1.51</td><td>1.97</td></tr>
      <tr><td>中债商业银行普通债收益率曲线(AAA)</td><td>2026-12-18</td><td>1.37</td><td>1.42</td>
          <td>1.43</td><td>1.51</td><td>1.60</td><td>1.76</td><td>1.77</td><td>2.19</td></tr>
      <tr><td>中债中短期票据收益率曲线(AAA)</td><td>2026-12-18</td><td>1.43</td><td>1.45</td>
          <td>1.49</td><td>1.67</td><td>1.77</td><td>1.86</td><td>1.95</td><td></td></tr>
    </table>
    """
    df = parse_chinabond_history_html(html)
    assert df.index.tolist() == ["2026-12-18"]
    assert df.loc["2026-12-18", "cgb_10y"] == pytest.approx(1.51)
    assert df.loc["2026-12-18", "aaa_cp_3y"] == pytest.approx(1.67)
    assert df.loc["2026-12-18", "aaa_bank_5y"] == pytest.approx(1.60)


def test_parse_cn_money_and_omo() -> None:
    frr = parse_frr_records(
        [
            {
                "lfiProducDate": "2026-12-18",
                "frValueMap": {
                    "date": "2026-12-18",
                    "FDR007": "1.33",
                    "FR007": "1.34",
                    "FDR001": "1.32",
                },
            }
        ]
    )
    assert frr.loc["2026-12-18", "fdr007"] == pytest.approx(1.33)
    shib = parse_shibor_records(
        [{"showDateCN": "2026-12-18", "ON": "1.31", "1W": "1.33", "3M": "1.38"}]
    )
    assert shib.loc["2026-12-18", "shibor_3m"] == pytest.approx(1.38)

    omo_html = """
    <div id="zoom">
    2026年12月18日中国人民银行以固定利率、数量招标方式开展了950亿元7天期逆回购操作。
    期限 操作利率 投标量 中标量 7天 1.40% 950亿元 950亿元
    </div>
    """
    rec = parse_pbc_omo_html(omo_html)
    assert rec is not None
    assert rec["date"] == "2026-12-18"
    assert rec["omo_7d_rate"] == pytest.approx(1.40)
    assert rec["omo_7d_100m_cny"] == pytest.approx(950.0)

    df = pd.DataFrame(
        [
            {
                "omo_7d_rate": 1.4,
                "omo_7d_100m_cny": 1000.0,
                "omo_on_rate": None,
                "omo_on_100m_cny": 0.0,
                "omo_14d_100m_cny": 0.0,
                "omo_other_100m_cny": 0.0,
                "omo_total_100m_cny": 1000.0,
            },
            {
                "omo_7d_rate": 1.4,
                "omo_7d_100m_cny": 600.0,
                "omo_on_rate": None,
                "omo_on_100m_cny": 0.0,
                "omo_14d_100m_cny": 0.0,
                "omo_other_100m_cny": 0.0,
                "omo_total_100m_cny": 600.0,
            },
        ],
        index=["2026-12-10", "2026-12-17"],
    )
    net = compute_omo_net(df)
    # 首日不足 7 个自然日，不伪造 0 到期；第 7 天起精确计到期与净投放
    assert pd.isna(net.loc["2026-12-10", "omo_maturity_100m_cny"])
    assert net.loc["2026-12-17", "omo_maturity_100m_cny"] == pytest.approx(1000.0)
    assert net.loc["2026-12-17", "omo_net_100m_cny"] == pytest.approx(-400.0)


def test_parse_pbc_credit_tables_and_m1_revision() -> None:
    stock_html = """
    <table>
      <tr><td></td><td>2026.1</td><td>2026.2</td><td>2026.3</td></tr>
      <tr><td></td><td>社会融资规模存量 AFRE(stock)</td>
          <td>449.11</td><td>8.2</td><td>451.40</td><td>8.2</td><td>456.46</td><td>7.9</td></tr>
    </table>
    """
    st = parse_tsf_stock_htm(stock_html)
    assert st.loc["2026-03-31", "tsf_stock_yoy_pct"] == pytest.approx(7.9)

    flow_html = """
    <table>
      <tr><td>2026.01</td><td>72185</td><td>49016</td><td>468</td><td>-192</td>
          <td>-4</td><td>6293</td><td>5033</td><td>9764</td><td>291</td></tr>
    </table>
    """
    fl = parse_tsf_flow_htm(flow_html)
    assert fl.loc["2026-01-31", "tsf_flow_100m_cny"] == pytest.approx(72185.0)
    assert fl.loc["2026-01-31", "gov_bond_flow_100m_cny"] == pytest.approx(9764.0)
    assert fl.loc["2026-01-31", "shadow_credit_flow_100m_cny"] == pytest.approx(6097.0)

    ms_html = """
    <table>
      <tr><td>项目</td><td>2026.01</td><td>2026.02</td><td>2026.03</td></tr>
      <tr><td>货币和准货币（M2）</td><td>3471860</td><td>3492159</td><td>3538636</td></tr>
      <tr><td>货币（M1）</td><td>1179680</td><td>1159258</td><td>1193202</td></tr>
    </table>
    """
    ms = parse_money_supply_htm(ms_html)
    assert ms.loc["2026-03-31", "m2_100m_cny"] == pytest.approx(3538636.0)

    cf_html = """
    <table>
      <tr><td>项目</td><td>2026.01</td><td>2026.02</td><td>2026.03</td></tr>
      <tr><td>1.住户贷款</td><td>837279</td><td>830772</td><td>835681</td></tr>
      <tr><td>（2）中长期贷款</td><td>632218</td><td>630404</td><td>633357</td></tr>
      <tr><td>2.企（事）业单位贷款</td><td>1896104</td><td>1911060</td><td>1937668</td></tr>
      <tr><td>（2）中长期贷款</td><td>1212479</td><td>1221437</td><td>1234939</td></tr>
    </table>
    """
    cf = parse_credit_funds_htm(cf_html)
    assert cf.loc["2026-02-28", "household_mlt_loan_stock_100m_cny"] == pytest.approx(630404.0)
    assert cf.loc["2026-03-31", "corp_mlt_loan_stock_100m_cny"] == pytest.approx(1234939.0)

    # 覆盖月度、季末（前三季度）与全年统计报告标题
    rep_q3 = parse_report_yoy_html(
        "<h2>2026年前三季度金融统计数据报告</h2>社会融资规模存量为468.17万亿元，同比增长7.1%。"
        "广义货币(M2)余额359.63万亿元，同比增长7.2%。狭义货币(M1)余额116.76万亿元，同比增长3.2%。"
    )
    assert rep_q3 is not None and rep_q3["date"] == "2026-09-30"
    rep_yr = parse_report_yoy_html(
        "<h2>2025年金融统计数据报告</h2>社会融资规模存量为441.9万亿元，同比增长8.3%。"
        "广义货币(M2)余额340.0万亿元，同比增长8.5%。狭义货币(M1)余额115.0万亿元，同比增长3.8%。"
    )
    assert rep_yr is not None and rep_yr["date"] == "2025-12-31"

    # 闰年 2 月精确自然月末对齐 + 跳过 2025 M1 新旧口径对比
    s_leap = pd.Series([100.0, 110.0, 180.0], index=["2024-02-29", "2025-02-28", "2026-02-28"])
    assert _period_yoy(s_leap).loc["2025-02-28"] == pytest.approx(10.0)
    assert pd.isna(_period_yoy(s_leap, skip_year=2025).loc["2025-02-28"])

    # month_change 严格按 3 个自然月对齐，不把 4 个月当 3 个月
    idx_gap = pd.to_datetime(["2026-07-31", "2026-10-31", "2026-11-30"])
    s_gap = pd.Series([7.4, 7.2, 7.0], index=idx_gap)
    assert month_change(s_gap, months=3) is None


def test_parse_cn_macro_releases() -> None:
    pmi_html = """
    <p>In November, the purchasing managers’ index (PMI) of China’s manufacturing
    industry was 49.4%. The production index was 50.5%. The new order index was 49.4%.
    II. Non-manufacturing Purchasing Managers’ Index
    The non-manufacturing business activity index was 49.7%.
    Composite PMI Output Index was 50.0%.</p>
    """
    p = parse_pmi_release("Purchasing Managers’ Index for November 2026", pmi_html)
    assert (
        p is not None
        and p["mfg_pmi"] == pytest.approx(49.4)
        and p["non_mfg_pmi"] == pytest.approx(49.7)
    )

    ind_html = """
    <table>
      <tr><td>Value Added of Industrial Enterprises Above the Designated Size</td>
          <td>...</td><td>5.2</td><td>...</td><td>5.3</td></tr>
      <tr><td>Of which: High-technology Manufacturing</td>
          <td>...</td><td>16.7</td><td>...</td><td>14.2</td></tr>
    </table>
    """
    ind = parse_industrial_release("Industrial Production Operation in August 2026", ind_html)
    assert ind is not None and ind["industrial_va_yoy_pct"] == pytest.approx(5.2)

    trade_html = """
    <p>15 December, 2026</p>
    <p>6. Imports and Exports of Goods Grew Fast. In November, the total value of imports
    and exports of goods was 4,990.5 billion yuan, an increase of 27.8 percent year on year.
    Specifically, the total value of exports was 2,890.8 billion yuan, up by 23.4 percent;
    the total value of imports was 2,099.8 billion yuan, up by 34.3 percent. 7. Employment</p>
    """
    tr = parse_trade_from_economy_release("National Economy in November", trade_html)
    assert (
        tr is not None
        and tr["date"] == pd.Timestamp("2026-11-30")
        and tr["exports_yoy_pct"] == pytest.approx(23.4)
    )


def test_parse_csindex_and_gtimg() -> None:
    csi = parse_csindex_daily(
        {
            "code": "200",
            "data": [
                {
                    "tradeDate": "20261218",
                    "open": None,
                    "high": None,
                    "low": None,
                    "close": 1343.9,
                    "tradingVol": 1000,
                    "tradingValue": 852.98,
                    "peg": 33.8,
                }
            ],
        }
    )
    assert csi.iloc[0]["open"] == pytest.approx(1343.9)
    assert csi.iloc[0]["pe"] == pytest.approx(33.8)

    gt = parse_gtimg_kline(
        {
            "data": {
                "hkHSTECH": {
                    "day": [["2026-12-18", "3586.6", "3552.7", "3618.8", "3527.4", "100000"]]
                }
            }
        },
        "hkHSTECH",
    )
    assert gt.iloc[0]["close"] == pytest.approx(3552.7)


def test_cn_engines_and_four_card_consensus_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 使用 tmp_path 构造独立夹具验证分析层与共识留痕，不耦合实时目录
    dates = pd.bdate_range("2026-08-01", periods=80)
    idx_dir = tmp_path / "data/china/indices"
    eq_dir = tmp_path / "data/china/equities"
    rates_dir = tmp_path / "data/china/rates"
    liq_dir = tmp_path / "data/china/liquidity"
    cred_dir = tmp_path / "data/china/credit"
    macro_dir = tmp_path / "data/china/macro"
    fred_rates = tmp_path / "data/fred/rates"
    fx_dir = tmp_path / "data/fx"
    for d in (idx_dir, eq_dir, rates_dir, liq_dir, cred_dir, macro_dir, fred_rates, fx_dir):
        d.mkdir(parents=True, exist_ok=True)

    df_idx = pd.DataFrame(
        {
            "open": 4000.0,
            "high": 4050.0,
            "low": 3950.0,
            "close": [3900.0 + i * 2 for i in range(len(dates))],
            "volume": 100000,
            "amount": 5e11,
            "pe": 13.5,
        },
        index=dates,
    )
    df_idx.index.name = "date"
    for code in ("000001.SS", "000300.SS", "399001.SZ", "399006.SZ", "HSI", "HSTECH"):
        df_idx.to_csv(idx_dir / f"{code}.csv")
    df_idx.to_csv(eq_dir / "600519.SS.csv")
    df_idx.to_csv(eq_dir / "9988.HK.csv")
    df_idx.to_csv(eq_dir / "BABA.csv")
    fund_row = [{"ticker": "600519.SS", "pe_ttm": 22.5, "market_cap": 1e12, "currency": "CNY"}]
    pd.DataFrame(fund_row).to_csv(eq_dir / "fundamentals.csv", index=False)
    pd.DataFrame({"USDHKD": 7.78, "USDCNH": 7.15}, index=dates).rename_axis("date").to_csv(
        fx_dir / "fx_pairs.csv"
    )
    pd.DataFrame(
        {
            "cgb_1y": 1.05,
            "cgb_2y": 1.10,
            "cgb_3y": 1.15,
            "cgb_5y": 1.25,
            "cgb_10y": 1.50,
            "cgb_30y": 1.95,
            "aaa_bank_3y": 1.45,
            "aaa_cp_3y": 1.65,
            "aaa_cp_5y": 1.75,
        },
        index=dates,
    ).rename_axis("date").to_csv(rates_dir / "cgb_curve.csv")
    pd.DataFrame({"DGS2": 4.1, "DGS10": 4.5, "DGS30": 4.8}, index=dates).rename_axis("date").to_csv(
        fred_rates / "rates.csv"
    )
    pd.DataFrame(
        {
            "fdr001": 1.3,
            "fdr007": 1.35,
            "fr007": 1.4,
            "shibor_1w": 1.36,
            "shibor_3m": 1.42,
            "lpr_1y": 3.0,
            "lpr_5y": 3.5,
        },
        index=dates,
    ).rename_axis("date").to_csv(liq_dir / "interbank_rates.csv")
    pd.DataFrame(
        {
            "omo_7d_rate": 1.4,
            "omo_7d_100m_cny": 1000.0,
            "omo_on_rate": None,
            "omo_on_100m_cny": 0.0,
            "omo_14d_100m_cny": 0.0,
            "omo_other_100m_cny": 0.0,
            "omo_total_100m_cny": 1000.0,
            "omo_maturity_100m_cny": 800.0,
            "omo_net_100m_cny": 200.0,
        },
        index=dates,
    ).rename_axis("date").to_csv(liq_dir / "pbc_omo.csv")

    months = pd.date_range("2026-06-30", periods=6, freq="ME")
    pd.DataFrame(
        {
            "tsf_stock_t_cny": [460 + i for i in range(6)],
            "tsf_stock_yoy_pct": [7.5, 7.4, 7.3, 7.2, 7.1, 7.0],
            "tsf_flow_100m_cny": 15000.0,
            "rmb_loan_flow_100m_cny": 5000.0,
            "gov_bond_flow_100m_cny": 9000.0,
            "corp_bond_flow_100m_cny": 800.0,
            "shadow_credit_flow_100m_cny": 100.0,
            "equity_flow_100m_cny": 100.0,
            "m2_yoy_pct": 7.1,
            "m1_yoy_pct": 4.2,
            "m1_m2_gap_pp": -2.9,
            "household_mlt_loan_flow_100m_cny": -1000.0,
            "corp_mlt_loan_flow_100m_cny": 4500.0,
        },
        index=months,
    ).rename_axis("date").to_csv(cred_dir / "tsf_money.csv")
    pd.DataFrame(
        {
            "mfg_pmi": 49.4,
            "mfg_new_orders": 49.4,
            "mfg_finished_inventory": 48.9,
            "non_mfg_pmi": 49.7,
            "composite_pmi": 50.0,
        },
        index=months,
    ).rename_axis("date").to_csv(macro_dir / "pmi.csv")
    pd.DataFrame(
        {
            "industrial_va_yoy_pct": 4.6,
            "industrial_va_ytd_yoy_pct": 5.0,
            "high_tech_mfg_yoy_pct": 12.0,
        },
        index=months,
    ).rename_axis("date").to_csv(macro_dir / "industrial.csv")
    pd.DataFrame(
        {
            "exports_b_cny": 2890.0,
            "exports_yoy_pct": 23.4,
            "imports_b_cny": 2100.0,
            "imports_yoy_pct": 34.3,
            "trade_balance_b_cny": 790.0,
            "total_trade_yoy_pct": 27.8,
        },
        index=months,
    ).rename_axis("date").to_csv(macro_dir / "trade.csv")

    eq = generate_cn_equities(tmp_path)
    rt = generate_cn_rates(tmp_path)
    lq = generate_cn_liquidity(tmp_path)
    cr = generate_cn_credit(tmp_path)
    gr = generate_cn_growth(tmp_path)

    assert eq["a_leaders"][0]["pe"] == pytest.approx(22.5)
    assert rt["cards"]["us_cn_30y_bp"] == pytest.approx(-285.0)
    assert lq["cards"]["omo_latest_net_100m_cny"] == pytest.approx(200.0)
    assert cr["cards"]["tsf_yoy_chg3m_pp"] == pytest.approx(-0.3)
    assert gr["cards"]["pmi_order_inv_gap"] == pytest.approx(0.5)

    monkeypatch.setattr(consensus, "ROOT", tmp_path)
    res = consensus.compute(today=dates[-1].date())
    assert res["cn_market"]["n_members"] == 6
    assert res["cn_macro"]["n_members"] == 6
    assert all(m.get("calendar") == "XNYS" for m in res["market"]["members"])
    out_cn = consensus.append_cn_history(res, intraday=False)
    assert out_cn is not None and out_cn.exists()
    assert pd.read_csv(out_cn).iloc[0]["source"] == "final"

    # 真实仓库冒烟（确保通胀页在仓内真实 CSV 可运行）
    inf = generate_cn_inflation()
    assert inf["as_of"] is not None
