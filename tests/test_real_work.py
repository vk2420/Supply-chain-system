"""Standards per task and unit, complete task logs, known work and the simple-rule backtest."""

import json

import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import backtest, importer, known_work, margin, planner, standards, standards_test, synthetic, worklog, workspace
from supply_chain_agents.agents import Coordinator, ExceptionsAgent, StandardsAgent, VolumeAgent

FLOWS = {"receiving": "inbound", "picking": "outbound", "packing": "outbound"}
PER_TASK, PER_UNIT = {"small": 0.4, "large": 1.5}, {"small": 0.02, "large": 0.05}


def _site(days=70, packed=0.4, seed=0):
    """A site whose log holds every task: a fixed time per task, and only some picks are packed."""
    rng = np.random.default_rng(seed)
    rows = []
    for day in pd.date_range("2026-01-05", periods=days):
        for dept, n in (("A", 60), ("B", 30)):
            for cls in PER_TASK:
                for act in FLOWS:
                    k = rng.poisson(n * (packed if act == "packing" else 1))
                    u = rng.integers(1, 60, k)
                    m = (PER_TASK[cls] + PER_UNIT[cls] * u) * rng.lognormal(-0.045, 0.3, k)
                    rows.append(pd.DataFrame({"date": day.date().isoformat(), "worker_id": [f"W{i % 12}" for i in range(k)], "activity": act,
                                              "department": dept, "sku_class": cls, "units": u, "minutes": m.round(3)}))
    return pd.concat(rows, ignore_index=True)


@pytest.fixture(scope="module")
def site():
    return _site()


@pytest.fixture
def home(site, tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path / "ws"))
    site.to_csv(tmp_path / "export.csv", index=False)
    (tmp_path / "map.json").write_text(json.dumps({"activity_flow": FLOWS}))
    out = importer.import_history(tmp_path / "export.csv", tmp_path / "map.json")
    assert out["ok"], out["report_markdown"]
    return tmp_path


def test_two_part_standard_recovers_time_per_task_and_unit(site):
    s = standards.estimate_standards(site)
    pick = s[s["activity"] == "picking"]
    at_20 = pick["min_per_task"] + 20 * pick["min_per_extra_unit"]
    true = pick["sku_class"].map(PER_TASK) + 20 * pick["sku_class"].map(PER_UNIT)
    assert (at_20 / true - 1).abs().max() < 0.12
    # where time is proportional to units, the fixed part all but vanishes
    d = synthetic.generate(synthetic.WarehouseConfig(days=30, seed=2))
    s = standards.estimate_standards(d["tasks"])
    assert (s["min_per_task"] / (20 * s["min_per_unit"])).max() < 0.1


def test_two_part_standard_survives_one_task_and_equal_sizes():
    t = pd.DataFrame({"activity": "picking", "department": "A", "sku_class": ["x", "y", "y"], "units": 5, "minutes": [1.0, 2.0, 2.0]})
    s = standards.estimate_standards(t)
    assert np.isfinite(s[["min_per_task", "min_per_extra_unit"]].to_numpy()).all()
    one = standards.estimate_standards(t.head(1)).iloc[0]
    assert one["min_per_task"] + 5 * one["min_per_extra_unit"] == pytest.approx(1.0, abs=1e-3)


def test_more_small_tasks_need_more_people_than_few_big_ones(site):
    std = standards.estimate_standards(site)
    fc = pd.DataFrame({"department": "A", "sku_class": "small", "inbound_units": 0, "outbound_units": 3000,
                       "inbound_tasks": 0, "outbound_tasks": [1000]})
    many = planner.workload(fc, std, FLOWS)["hours"].sum()
    few = planner.workload(fc.assign(outbound_tasks=50), std, FLOWS)["hours"].sum()
    assert many > 3 * few


def test_import_keeps_slow_work_and_drops_impossible_times():
    t = _site(days=3)
    t.loc[0, "minutes"] = 12.0      # slow, but somebody worked it
    t.loc[1, "minutes"] = 200.0     # scanner left on
    t.loc[2, ["units", "minutes"]] = [50, 0.001]
    out, rep = importer.clean_tasks(t, {"activity_flow": FLOWS})
    assert 12.0 in set(out["minutes"]) and 200.0 not in set(out["minutes"])
    assert rep.rows_in - rep.rows_out <= 8  # the noise itself may cost a few


def test_import_says_when_dropped_tasks_hold_much_of_the_time():
    t = _site(days=3)
    t.loc[t.index[::50], "minutes"] = 100.0
    _, rep = importer.clean_tasks(t, {"activity_flow": FLOWS})
    assert any("of the logged time" in w for w in rep.warnings)


def test_missing_activity_is_reported_not_a_crash(tmp_path, monkeypatch, site):
    monkeypatch.setenv("SCA_HOME", str(tmp_path / "ws"))
    site.to_csv(tmp_path / "e.csv", index=False)
    (tmp_path / "m.json").write_text(json.dumps({"activity_flow": FLOWS | {"loading": "outbound"}}))
    out = importer.import_history(tmp_path / "e.csv", tmp_path / "m.json")
    assert any("loading" in w for w in out["reports"][0]["warnings"])
    assert "# Labour plan" in Coordinator().run_day("2026-03-16")["report"]


def test_plan_counts_only_the_units_an_activity_handles(home, site):
    out = Coordinator().run_day("2026-03-16")
    plan = {s["activity"]: s["forecast_hours"] for s in out["results"][-1]["data"]["summary"]}
    worked = site.groupby("activity")["minutes"].sum() / 60 / site["date"].nunique()
    for a in FLOWS:
        assert plan[a] == pytest.approx(worked[a], rel=0.15), a


def test_sampled_log_is_not_taken_for_complete():
    d = synthetic.generate(synthetic.WarehouseConfig(days=20, seed=2))
    assert not worklog.is_complete(d["tasks"], d["volumes"], workspace.DEFAULT_FLOWS)


def test_standards_test_prefers_detail_when_it_matters(home):
    r = StandardsAgent().test(21).data
    e = {m["method"]: m["error_pct"] for m in r["methods"]}
    assert e["task_and_units"] < e["one_rate"]
    assert "Standards test" in r["report_markdown"]


def test_backtest_without_shifts_uses_logged_time_and_a_simple_rule(home):
    s = backtest.run(21)
    assert s["needed_is"] == "logged time" and s["actual_over_person_days"] is None
    assert s["rule_over_person_days"] >= 0 and s["known_short_person_days"] >= 0
    assert "simple rule" in s["report_markdown"] and "shifts you ran" not in s["report_markdown"]
    assert "shifts you ran" not in str(backtest.sweep(14, [None, 0.8])["rows"])


def test_simple_rule_never_looks_ahead(home, site):
    vol = workspace.load("volumes.csv")
    start = sorted(vol["date"].unique())[-10]
    a = backtest.simple_rule(site, vol, FLOWS, start, True)
    later = vol.copy()
    later.loc[later["date"] >= start, "outbound_units"] *= 5
    b = backtest.simple_rule(site, later, FLOWS, start, True)
    pd.testing.assert_series_equal(a.loc[start], b.loc[start])


def _known(home, rows, date="2026-03-16"):
    pd.DataFrame(rows).to_csv(home / "k.csv", index=False)
    return known_work.read(home / "k.csv", date, FLOWS)


def test_known_work_replaces_fills_and_adds(home):
    StandardsAgent().run()
    VolumeAgent().run("2026-03-16")
    fc, std = workspace.load("forecast.csv"), workspace.load("standards.csv")
    a_out = fc.loc[fc["department"] == "A", "outbound_units"].sum()
    k = _known(home, [{"kind": "final", "flow": "outbound", "department": "A", "units": 100},
                      {"kind": "booked", "flow": "inbound", "department": "B", "sku_class": "small", "units": 10},
                      {"kind": "backlog", "activity": "packing", "department": "B", "sku_class": "large", "units": 60}])
    left, work, notes = known_work.apply(fc, k, std, FLOWS)
    assert a_out > 0 and left.loc[left["department"] == "A", "outbound_units"].sum() == 0
    b = lambda d: d.loc[(d["department"] == "B") & (d["sku_class"] == "small"), "inbound_units"].sum()
    assert b(left) == pytest.approx(b(fc) - 10)
    assert set(work.loc[work["kind"] == "backlog", "activity"]) == {"packing"}   # picking is already done
    assert len(notes) == 3
    # backlog is counted at the activity where it waits, though only 40% of picked units are packed
    wl = planner.workload(left, std, FLOWS, work)
    assert wl[wl["known"] & (wl["activity"] == "packing") & (wl["department"] == "B")]["units"].sum() == pytest.approx(60, abs=1)


def test_known_work_reaches_the_plan_and_survives_a_replan(home):
    before = Coordinator().run_day("2026-03-16")["results"][-1]["data"]["summary"]
    workspace.save(_known(home, [{"kind": "backlog", "activity": "picking", "department": "A", "sku_class": "large", "units": 5000}]),
                   known_work.FILE)
    out = Coordinator().run_day("2026-03-16")
    after = out["results"][-1]["data"]["summary"]
    hours = lambda s, a: next(x["workload_hours"] for x in s if x["activity"] == a)
    assert hours(after, "picking") > hours(before, "picking") + 1 and hours(after, "receiving") == hours(before, "receiving")
    assert "backlog waiting at picking" in out["report"]
    again = ExceptionsAgent().run(absent=["W1"]).data["summary"]
    assert hours(again, "picking") == hours(after, "picking")
    other_day = Coordinator().run_day("2026-03-17")["results"][-1]["data"]
    assert not other_day["known_work"]


@pytest.mark.parametrize("row, says", [
    ({"kind": "boked", "flow": "outbound", "department": "A", "units": 5}, "kind"),
    ({"kind": "booked", "department": "A", "units": 5}, "flow"),
    ({"kind": "backlog", "activity": "sorting", "department": "A", "units": 5}, "activity"),
    ({"kind": "booked", "flow": "outbound", "department": "A", "units": "many"}, "units"),
])
def test_a_bad_known_work_row_is_refused(home, row, says):
    with pytest.raises(ValueError, match=says):
        _known(home, [row])


def test_unknown_department_without_a_class_is_refused(home):
    StandardsAgent().run()
    VolumeAgent().run("2026-03-16")
    k = _known(home, [{"kind": "booked", "flow": "outbound", "department": "New", "units": 5}])
    with pytest.raises(ValueError, match="New"):
        known_work.apply(workspace.load("forecast.csv"), k, workspace.load("standards.csv"), FLOWS)


def test_known_work_gets_its_own_margin():
    wl = pd.DataFrame({"activity": ["picking"] * 2, "hours": [10.0, 10.0], "known": [False, True], "known_uplift": [1.0, 1.05]})
    assert planner.with_margin(wl, {"picking": 1.2}).tolist() == [12.0, 10.5]
    assert margin.standard_misses(None, None, {}, ["2026-01-01"], None).empty


def test_methods_are_all_scored():
    assert set(standards_test.predict(_site(5), _site(5, seed=1)).columns) == set(standards_test.METHODS)


def _daily_totals(site):
    """The same work as one row per person, activity and day, the way some systems export it."""
    keys = ["date", "worker_id", "activity", "department", "sku_class"]
    return site.groupby(keys).agg(units=("units", "sum"), minutes=("minutes", "sum"), tasks=("units", "size")).reset_index()


def test_daily_totals_give_the_same_standards_as_single_tasks(site):
    totals = _daily_totals(site)
    assert len(totals) < len(site) / 2
    a = standards.estimate_standards(site).set_index(standards.KEYS)
    b = standards.estimate_standards(totals).set_index(standards.KEYS)
    at_30 = lambda s: s["min_per_task"] + 30 * s["min_per_extra_unit"]
    assert (at_30(b) / at_30(a) - 1).abs().max() < 0.05


def test_import_reads_a_tasks_column_and_keeps_long_days(site, tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path / "ws"))
    totals = _daily_totals(site)
    long_day = totals["minutes"].idxmax()
    times = 300 / totals.loc[long_day, "minutes"]
    for c in ("minutes", "units", "tasks"):
        totals[c] = totals[c].astype(float)
        totals.loc[long_day, c] *= times
    totals["tasks"] = totals["tasks"].round()
    totals.rename(columns={"tasks": "Scans"}).to_csv(tmp_path / "e.csv", index=False)
    cols = {c: c for c in totals.columns if c != "tasks"} | {"tasks": "Scans"}
    (tmp_path / "m.json").write_text(json.dumps({"columns": cols, "activity_flow": FLOWS}))
    out = importer.import_history(tmp_path / "e.csv", tmp_path / "m.json")
    assert out["ok"], out["report_markdown"]
    log = workspace.load("task_log.csv")
    assert log["minutes"].max() == pytest.approx(300, abs=0.1)  # over max_task_minutes, but only as a day's total
    picks = log[log["activity"] == "picking"]
    assert workspace.load("volumes.csv")["outbound_tasks"].sum() == picks["tasks"].sum()
    assert standards_test.run()["methods"][-1]["method"] == "task_and_units"


def test_low_logged_time_is_called_out(site):
    assert "Headcounts" in worklog.low_time_warning(site.assign(minutes=site["minutes"] / 20))
    assert worklog.low_time_warning(pd.DataFrame({"date": ["2026-01-05"], "worker_id": ["W1"], "minutes": [400.0]})) is None
