import json

import pandas as pd
import pytest

from supply_chain_agents import backtest, brief, cli, margin, synthetic
from supply_chain_agents.agents import Coordinator
from supply_chain_agents.packs import available


def _demo(tmp_path, monkeypatch, days=100):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig(days=days, seed=4)), tmp_path)


def test_uplift_is_the_chosen_quantile_and_ignores_later_days():
    misses = pd.DataFrame({"date": [f"2026-01-{d:02d}" for d in range(1, 21)] + ["2026-02-01"],
                           "activity": ["picking"] * 21,
                           "ratio": [0.9 + 0.01 * i for i in range(20)] + [5.0]})
    up = margin.uplifts(misses, "2026-01-25", margin.MarginPolicy(target_coverage=0.5), ["picking"])
    assert abs(up["picking"]["uplift"] - 0.995) < 1e-9          # median of 0.90..1.09; the 5.0 is later
    assert margin.uplifts(misses, "2026-01-25", margin.MarginPolicy(None), ["picking"])["picking"]["uplift"] == 1.0


def test_one_off_days_are_forgotten():
    misses = pd.DataFrame({"date": [f"2026-01-{d:02d}" for d in range(1, 21)],
                           "activity": "picking", "ratio": [1.0] * 19 + [3.0]})
    pol = margin.MarginPolicy(target_coverage=0.99)
    assert margin.uplifts(misses, "2026-02-01", pol, ["picking"])["picking"]["uplift"] > 1.5
    pol.one_off_days = ["2026-01-20"]
    assert margin.uplifts(misses, "2026-02-01", pol, ["picking"])["picking"]["uplift"] == 1.0


def test_cost_ratio_sets_target():
    assert margin.MarginPolicy.from_costs(3, 1).target_coverage == 0.75


def test_more_coverage_trades_surplus_for_fewer_short_days(tmp_path, monkeypatch):
    _demo(tmp_path, monkeypatch)
    r = backtest.sweep(window_days=21, grid=[None, 0.5, 0.9])
    rows = r["rows"][:3]
    assert rows[0]["short_person_days"] > rows[1]["short_person_days"] > rows[2]["short_person_days"]
    assert rows[0]["over_person_days"] < rows[2]["over_person_days"]
    assert (tmp_path / "margin_sweep.md").exists()


def test_plan_applies_saved_margin(tmp_path, monkeypatch):
    _demo(tmp_path, monkeypatch)
    margin.save_policy(margin.MarginPolicy(target_coverage=None))
    flat = Coordinator().run_day("2026-04-15")
    margin.save_policy(margin.MarginPolicy(target_coverage=0.95))
    lifted = Coordinator().run_day("2026-04-15")
    head = lambda out: sum(s["headcount"] for s in out["results"][-1]["data"]["summary"])  # noqa: E731
    assert head(lifted) > head(flat)
    assert json.loads((tmp_path / "labour_policy.json").read_text())["target_coverage"] == 0.95


def test_demo_brief_has_both_sections_with_reasons(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    out = brief.demo()
    assert out["sections"] == ["people", "reorders"]
    for sec in ("people", "reorders"):
        assert out[sec]["rows"], sec
        assert all(r["because"] for r in out[sec]["rows"])
    assert out["people"]["headcount"] > 0
    assert (tmp_path / "brief.md").read_text().startswith("# Daily brief")


def test_brief_skips_what_it_has_no_data_for(tmp_path, monkeypatch):
    _demo(tmp_path, monkeypatch, days=60)
    out = brief.build()
    assert out["sections"] == ["people"]
    assert "reorders" in out["skipped"]


def test_old_quick_commerce_users_are_told_where_it_went(tmp_path, monkeypatch, capsys):
    _demo(tmp_path, monkeypatch, days=60)
    (tmp_path / "brief.json").write_text(json.dumps({"qcom_sales": "old.csv"}))
    assert "Quick-commerce-for-all" in brief.build()["skipped"]["stockout risks"]
    with pytest.raises(SystemExit) as e:
        cli.main(["qcom", "analyse", "sales.csv", "--json"])
    assert e.value.code == 2 and "Quick-commerce-for-all" in capsys.readouterr().err


def test_brief_and_margin_tools_registered():
    tools = {fn.__name__ for p in available() for fn in p.tools}
    assert {"daily_brief", "safety_margin_tradeoff", "set_safety_margin"} <= tools
