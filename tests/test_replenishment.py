import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import inventory_data, inventory_sim, replenishment as rp
from supply_chain_agents.inventory_pack import single_sku_policy
from supply_chain_agents.packs import available


# ------------------------------------------------------------------ formulas
def test_normal_cdf_and_loss_match_known_values():
    assert rp.ncdf(1.6448536) == pytest.approx(0.95, abs=1e-6)
    assert rp.normal_loss(0.0) == pytest.approx(0.3989423, abs=1e-6)
    assert rp.normal_loss(1.0) == pytest.approx(0.0833155, abs=1e-6)


def test_eoq_textbook_example():
    # D = 1200/yr, K = 100, c = 6, h = 25% -> sqrt(2*1200*100/1.5) = 400
    assert float(rp.eoq(1200, 100, 6, 0.25)) == pytest.approx(400.0)
    # EOQ minimises ordering + holding cost
    c = [float(rp.eoq_cost(q, 1200, 100, 6, 0.25)) for q in (300, 400, 500)]
    assert c[1] < c[0] and c[1] < c[2]


def test_fill_rate_safety_factor_solves_the_loss_equation():
    q, sig = 500.0, 100.0
    k = float(rp.k_for_fill_rate(0.98, q, sig, lost_sales=False))
    assert sig * float(rp.normal_loss(k)) == pytest.approx((1 - 0.98) * q, rel=1e-6)
    # higher target -> more safety stock; with lost sales a cycle serves Q, so slightly less is needed
    assert rp.k_for_fill_rate(0.99, q, sig, False) > k
    assert rp.k_for_fill_rate(0.98, q, sig, True) < k


def test_sigma_over_interval_adds_lead_time_risk():
    assert float(rp.sigma_over_interval(10, 50, 4)) == pytest.approx(20.0)
    assert float(rp.sigma_over_interval(10, 50, 4, 1.0)) == pytest.approx(np.sqrt(400 + 2500))


def test_round_order_packs_and_moq():
    assert list(rp.round_order([0, 1, 13, 25], pack_size=12, moq=24)) == [0, 24, 24, 36]


def test_demand_classes_and_abc():
    rng = np.random.default_rng(0)
    smooth = rng.poisson(50, 365)
    lumpy = np.where(rng.random(365) < 0.1, rng.exponential(100, 365) + 1, 0)
    intermittent = np.where(rng.random(365) < 0.1, 10, 0)
    _, _, cls = rp.demand_class(np.vstack([smooth, lumpy, intermittent]))
    assert list(cls) == ["smooth", "lumpy", "intermittent"]
    abc, xyz = rp.abc_xyz(np.array([800, 100, 60, 40]), np.array([0.2, 0.7, 1.5, 0.1]))
    assert list(abc) == ["A", "B", "B", "C"] and list(xyz) == ["X", "Y", "Z", "X"]


def test_croston_sba_tracks_the_rate_of_intermittent_demand():
    rng = np.random.default_rng(1)
    y = np.where(rng.random((50, 2000)) < 0.2, 10.0, 0.0)   # true rate 2 a day
    est = rp.croston_sba(y)[:, -1].mean()
    assert est == pytest.approx(2.0, rel=0.1)


def test_empirical_level_meets_fill_rate_on_its_own_samples():
    rng = np.random.default_rng(2)
    samples = rng.gamma(0.5, 200, size=(1, 5000))  # skewed, not normal
    S = rp.empirical_level(samples, 0.95, 300.0, lost_sales=False)
    esc = np.maximum(samples - S[:, None], 0).mean()
    assert esc <= 0.05 * 300 + 1e-6
    assert esc == pytest.approx(0.05 * 300, rel=0.02)


def test_single_sku_tool():
    r = single_sku_policy(daily_demand=40, demand_sd=12, lead_time=5, fill_rate=0.98)
    assert r["reorder_point_min"] == pytest.approx(40 * 5 + r["safety_stock"], abs=0.2)
    assert r["max_order_up_to"] > r["reorder_point_min"]


# ------------------------------------------------------------ data + backtest
def _sales(days=900, seed=3) -> pd.DataFrame:
    """Synthetic daily sales for 12 SKUs in 2 stores: half smooth with weekly season, half lumpy."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2023-01-01", periods=days)
    rows = []
    for store in ("S1", "S2"):
        for i in range(12):
            if i < 6:
                lam = (20 + 5 * i) * (1 + 0.3 * (dates.day_of_week >= 5))
                q = rng.poisson(lam)
            else:
                q = np.where(rng.random(days) < 0.15, rng.integers(5, 120, days), 0)
            rows.append(pd.DataFrame({"date": dates.date.astype(str), "item": f"SKU{i:02d}",
                                      "location": store, "qty": q}))
    return pd.concat(rows)


def test_generic_import_and_kaggle_shapes(tmp_path):
    s = _sales(60)
    p = tmp_path / "sales.csv"
    s.to_csv(p, index=False)
    m, fmt = inventory_data.load(str(p))
    assert fmt == "generic" and m.y.shape == (24, 60) and m.y.sum() == s["qty"].sum()

    k = s.rename(columns={"item": "item", "location": "store", "qty": "sales"})
    p2 = tmp_path / "train.csv"
    k.to_csv(p2, index=False)
    assert inventory_data.load(str(p2))[1] == "store-item"

    pd_raw = pd.DataFrame({"Product_Code": ["P1", "P1", "P2"], "Warehouse": ["W", "W", "W"],
                           "Product_Category": ["C", "C", "C"], "Date": ["2016/1/2", "2016/1/3", "2016/1/3"],
                           "Order_Demand": ["100 ", "(20)", "5"]})
    p3 = tmp_path / "hpd.csv"
    pd_raw.to_csv(p3, index=False)
    m3, fmt3 = inventory_data.load(str(p3))
    assert fmt3 == "product-demand" and m3.y.sum() == 105   # the return in brackets is dropped
    assert any("below 0" in k for k in m3.report.dropped)


def test_backtest_trains_then_hits_target_on_unseen_period(tmp_path):
    p = tmp_path / "sales.csv"
    _sales().to_csv(p, index=False)
    m, _ = inventory_data.load(str(p))
    cfg = inventory_sim.InventoryConfig(test_days=240, history_days=180, warmup_days=28, fill_rate=0.95)
    r = inventory_sim.backtest(m, cfg, ["minmax", "RS"])
    summ = r["summary"].set_index("policy")
    assert {k.split("|")[0] for k in r["choice"]} <= {"smooth", "erratic", "intermittent", "lumpy"}
    assert summ.loc["auto", "fill_rate"] > 0.92            # near the target on data it never saw
    assert summ.loc["auto", "avg_stock_days"] < summ.loc["cover", "avg_stock_days"] * 1.5
    assert r["train_window"][1] < r["test_window"][0]     # no overlap, no look-ahead
    md = inventory_sim.report_markdown(r)
    assert "auto" in md and "cover" in md


def test_plan_and_order_proposal(tmp_path):
    p = tmp_path / "sales.csv"
    _sales().to_csv(p, index=False)
    m, _ = inventory_data.load(str(p))
    cfg = inventory_sim.InventoryConfig(test_days=240, history_days=180, warmup_days=28)
    trained = inventory_sim.train(m, cfg, ["minmax", "RS"])
    params = inventory_sim.current_parameters(m, cfg, trained)
    assert len(params) == 24
    assert (params["max_order_up_to"] >= params["min_reorder_point"]).all()
    stock = params[["item", "location"]].copy()
    stock["on_hand"], stock["on_order"] = 0, 0
    orders = inventory_sim.propose_orders(params, stock, inventory_sim.InventoryConfig(pack_size=6))
    assert len(orders) > 0 and (orders["order_qty"] % 6 == 0).all()


def test_inventory_pack_is_registered():
    names = {p.name for p in available()}
    assert {"warehouse-labour", "inventory-replenishment"} <= names
