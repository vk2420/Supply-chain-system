import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import qcom, qcom_data
from supply_chain_agents.packs import available
from supply_chain_agents.qcom_pack import qcom_demo, qcom_sku, qcom_where_lost


@pytest.fixture(scope="module")
def demo():
    p, truth = qcom_data.synthetic(stores=12, products=20, days=70, seed=3)
    return p, truth, qcom.analyse(p, truth=truth)


def test_hour_profiles_are_shares_and_shrink_to_pooled():
    rng = np.random.default_rng(0)
    hs = rng.random((40, 24))
    oos = np.zeros((40, 24), bool)
    group = np.repeat([0, 1], 20)
    oos[group == 1] = True                       # series 1 never has a clean day
    prof = qcom_data.hour_profiles(hs, oos, group)
    assert prof.sum(1) == pytest.approx([1.0, 1.0])
    pooled = hs[group == 0].sum(0) / hs[group == 0].sum()
    assert prof[1] == pytest.approx(pooled)      # no own evidence -> pooled shape


def test_recovered_demand_is_much_closer_to_truth_than_sales(demo):
    p, truth, r = demo
    t = r["truth_check"]
    assert t["recovered_wape"] < 0.5 * t["sales_as_demand_wape"]
    listed = ~np.isnan(p.sales)
    assert (r["demand"][listed] >= p.sales[listed] - 1e-9).all()     # never below what sold


def test_full_days_in_stock_are_left_alone(demo):
    p, _, r = demo
    full = (p.in_stock_share >= qcom.CLEAN) & ~np.isnan(p.sales)
    assert np.allclose(r["demand"][full], p.sales[full])


def test_forecast_on_recovered_demand_is_less_biased(demo):
    fb = demo[2]["forecast_backtest"]
    v = fb["vs_true_demand"]
    assert abs(v["model_on_recovered_demand"]["bias"]) < abs(v["naive_last_7_days"]["bias"])
    assert abs(v["model_on_recovered_demand"]["bias"]) < abs(v["model_on_sales"]["bias"])
    assert fb["level_window_days"] in (7, 14, 28)
    assert fb["noise_floor_wape"] < fb["scores"]["naive_last_7_days"]["wape"]


def test_forecast_backtest_never_sees_the_day_it_forecasts():
    p, truth = qcom_data.synthetic(stores=6, products=10, days=60, seed=8)
    a = qcom.forecast_backtest(p, 7)
    q = qcom_data.synthetic(stores=6, products=10, days=60, seed=8)[0]
    q.sales[:, -1] = q.sales[:, -1] * 5            # change only the last test day
    q.in_stock_share[:, -1] = 0.1
    b = qcom.forecast_backtest(q, 7)
    assert np.allclose(a["forecast_sales"][:, -1], b["forecast_sales"][:, -1])
    assert np.allclose(a["forecast_demand"][:, -1], b["forecast_demand"][:, -1])


def test_risk_list_is_short_and_beats_chance(demo):
    p, _, r = demo
    risk = r["risk_list"]
    assert 1 <= len(risk) <= int(np.ceil(0.05 * (~np.isnan(p.sales[:, -1])).sum()))
    assert risk["score"].is_monotonic_decreasing
    rb = r["risk_backtest"]
    assert rb["risk_list"]["precision"] > rb["base_rate_ran_out"]
    assert rb["risk_list"]["lost_units_captured"] > 2 * rb["list_share"]


def test_risk_probability_comes_from_history():
    p, _ = qcom_data.synthetic(stores=6, products=10, days=60, seed=4)
    prob = qcom.stockout_risk(p).attrs["probability_table"]
    assert prob.shape == (8, 2) and ((prob > 0) & (prob < 1)).all()


def test_availability_rollups_are_consistent(demo):
    av = demo[2]["availability"]
    s = av["series"]
    assert (s["lost_units"] >= -1e-9).all()
    for by in ("product", "store", "city"):
        assert av[by]["lost_units"].sum() == pytest.approx(s["lost_units"].sum())
        assert av[by]["in_stock_rate"].between(0, 1).all()


def test_every_sku_gets_a_call_with_a_reason(demo):
    card = demo[2]["scorecard"]
    allowed = {"keep", "fix availability", "grow", "check promo dependence", "fix price or cut"}
    assert set(card["call"]) <= allowed
    assert card["because"].str.len().gt(10).all()
    assert len(card) == demo[0].keys["product"].nunique()
    assert "cut or review" not in set(card["call"])       # removed: on open data most flagged SKUs grew
    assert card["slowest_20pct"].sum() >= 1


def test_negative_margin_is_flagged():
    p, truth = qcom_data.synthetic(stores=6, products=8, days=60, seed=5)
    prods = pd.DataFrame({"product": sorted(p.keys["product"].unique())})
    prods["price"] = 100.0
    prods["unit_cost"] = 60.0
    prods["commission_rate"] = 0.2
    prods.loc[0, "unit_cost"] = 95.0               # 100 x 0.8 - 95 < 0
    card = qcom.analyse(p, truth=truth, products=prods)["scorecard"]
    row = card[card["product"] == prods.loc[0, "product"]].iloc[0]
    assert row["call"] == "fix price or cut"
    assert row["margin_per_unit"] == pytest.approx(-15.0)


def test_csv_export_with_aliases_and_stock_hours(tmp_path):
    rows = []
    for d in pd.date_range("2026-01-01", periods=40):
        for st in ("S1", "S2"):
            rows.append({"Date": d.date(), "dark_store": st, "SKU": "A", "qty": 10, "oos_hours": 8 if d.day == 5 else 0})
    f = tmp_path / "export.csv"
    pd.DataFrame(rows).to_csv(f, index=False)
    p = qcom_data.load_csv(str(f))
    assert p.n == 2 and len(p.dates) == 40
    r = qcom.analyse(p)
    day5 = p.dates.get_indexer([pd.Timestamp("2026-01-05")])[0]
    assert r["demand"][0, day5] == pytest.approx(20.0, rel=0.05)   # half the selling day out -> about double


def test_pack_is_registered_and_tools_return_receipts(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    assert "quick-commerce" in {pk.name for pk in available()}
    out = qcom_demo(seed=2)
    s = out["summary"]
    assert "formulas" in s["receipts"] and s["receipts"]["source"].startswith("synthetic")
    # golden numbers for the demo brand: a regression in the maths moves them out of band
    assert 0.05 < s["lost_share"] < 0.2
    assert s["truth_check"]["recovered_wape"] < 0.12
    sku = s["sku_calls"]
    assert sum(sku.values()) > 0
    one = qcom_sku("SNK-000")
    assert one["found"] and one["call"]
    assert len(qcom_where_lost("city")["rows"]) == 4
