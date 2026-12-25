import pandas as pd
import pytest

from supply_chain_agents import forecast, importer, planner, standards, synthetic, workforce, workspace


@pytest.fixture(scope="module")
def demo():
    d = synthetic.generate(synthetic.WarehouseConfig(days=84, seed=11))
    std = standards.estimate_standards(d["tasks"])
    need = workforce.department_need(d["volumes"], std, workspace.DEFAULT_FLOWS,
                                     planner.ShiftAssumptions().productive_hours)
    return d, std, need


def test_synthetic_roster_has_departments(demo):
    r = demo[0]["roster"]
    assert set(r["home_department"]) == set(synthetic.DEPARTMENTS)
    assert all(x.split(";")[0] == h for x, h in zip(r["departments"], r["home_department"]))


def test_sizing_beats_peak_staffing_and_cross_training_helps(demo):
    d, _, need = demo
    res = workforce.size_core_team(need, roster=d["roster"], holdout_days=21)
    o = res["options"]
    rec = o["recommended"]
    assert rec["weekly_cost_shifts"] <= o["without_cross_training"]["weekly_cost_shifts"] + 1e-6
    assert rec["weekly_cost_shifts"] < o["core_only_no_overtime_or_flex"]["weekly_cost_shifts"]
    assert 80 < rec["core_coverage_pct"] <= 100
    assert o["core_only_no_overtime_or_flex"]["core_coverage_pct"] == 100.0
    assert res["holdout"] is not None
    # Rest days add up to (7 - shifts per week) per person.
    rest = res["rest_days"].set_index("department")[workforce.DOW].sum(axis=1)
    team = res["team"].set_index("department")["core_headcount"]
    assert ((rest - team * (7 - 6)).abs() < 0.5).all()  # shown to one decimal
    assert "# Core team plan" in workforce.report(res)


def test_more_growth_needs_more_people(demo):
    _, _, need = demo
    base = workforce.size_core_team(need, holdout_days=0)
    grow = workforce.size_core_team(need, workforce.WorkforcePolicy(growth_pct=20), holdout_days=0)
    assert grow["options"]["recommended"]["core_headcount"] > base["options"]["recommended"]["core_headcount"]


def test_deploy_keeps_people_in_trained_departments(demo):
    d, std, _ = demo
    nxt = (pd.Timestamp(d["volumes"]["date"].max()) + pd.Timedelta(days=1)).date().isoformat()
    fc = forecast.forecast(d["volumes"], nxt)
    out = workforce.deploy_day(fc, std, d["roster"], time_limit_s=4)
    a = out["assignments"]
    assert a["worker_id"].is_unique
    deps = dict(zip(d["roster"]["worker_id"], d["roster"]["departments"].str.split(";")))
    skills = dict(zip(d["roster"]["worker_id"], d["roster"]["skills"].str.split(";")))
    assert all(r.department in deps[r.worker_id] and r.activity in skills[r.worker_id] for r in a.itertuples())
    assert 0 <= out["core_coverage_pct"] <= 100


def test_deploy_uses_overtime_and_flex_when_team_is_small(demo):
    d, std, _ = demo
    fc = forecast.forecast(d["volumes"], d["volumes"]["date"].max())
    absent = d["roster"]["worker_id"].head(60).tolist()
    out = workforce.deploy_day(fc, std, d["roster"], absent=absent, time_limit_s=4)
    s = out["summary"]
    assert s["overtime_hours"].sum() + s["flex_hours"].sum() > 0
    assert out["core_coverage_pct"] < 100
    assert not set(absent) & set(out["assignments"]["worker_id"])


def test_derived_roster_finds_home_department(demo):
    d = demo[0]
    r = importer.derive_roster(d["tasks"])
    truth = dict(zip(d["roster"]["worker_id"], d["roster"]["home_department"]))
    hit = (r["home_department"] == r["worker_id"].map(truth)).mean()
    assert hit > 0.85


def test_workforce_agent_and_pack_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    from supply_chain_agents import labour_pack

    labour_pack.generate_demo_warehouse(days=70, seed=3)
    out = labour_pack.size_core_team(growth_pct=5, holdout_days=14)
    assert out["data"]["team"] and "report_markdown" in out["data"]
    assert (tmp_path / "workforce_policy.json").exists()
    assert workforce.load_policy().growth_pct == 5
    assert (tmp_path / "core_team.csv").exists()
