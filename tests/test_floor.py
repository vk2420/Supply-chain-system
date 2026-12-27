"""The hourly check: cut-offs, shifts, steps that wait for each other, moves, and the running day."""

import json

import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import cli, floor, floor_test, floor_view, shift_day, synthetic, workspace
from supply_chain_agents.agents import Coordinator, FloorAgent
from supply_chain_agents.planner import ShiftAssumptions

FLOWS = {"picking": "outbound", "packing": "outbound"}
SETUP = {"shifts": {"day": ["06:00", "14:00"]}, "cutoffs": [{"name": "truck", "flow": "outbound", "time": "14:00", "share": 1.0}],
         "step_gap_minutes": 60, "move_minutes": 0}
ONE = ShiftAssumptions(shift_hours=8, break_hours=0, utilisation=1.0)  # one person, one standard hour an hour


def _day(pick_hours=20.0, pack_hours=8.0, pickers=4, packers=2, skills="picking;packing", setup=SETUP, roster=None, **kw):
    wl = pd.DataFrame({"activity": ["picking", "packing"], "department": "A", "sku_class": "x", "units": [200, 200],
                       "hours": [pick_hours, pack_hours]})
    ids = [f"W{i}" for i in range(pickers + packers)]
    act = ["picking"] * pickers + ["packing"] * packers
    r = pd.DataFrame({"worker_id": ids, "primary_activity": act, "skills": skills, "skill_factor": 1.0, "shift": "day"}) if roster is None else roster
    team = pd.DataFrame({"worker_id": ids, "department": "A", "activity": act})
    return floor.Day(floor.Setup.from_dict(setup), wl, team, r, FLOWS, ONE, **kw)


def _counts(time, pick, pack, **kw):
    return pd.DataFrame({"time": time, "department": "A", "activity": ["picking", "packing"], "units_done": [pick, pack], **kw})


def _rows(day, st):
    return {r["activity"]: r for r in floor.board(day, st)}


def test_enough_people_make_the_cutoff_and_the_step_before_is_due_earlier():
    b = _rows(d := _day(), floor.state(d, 6.0))
    assert b["picking"]["due"] == "13:00" and b["packing"]["due"] == "14:00"
    assert b["picking"]["expected_finish"] == "11:00" and b["picking"]["status"] == "on track"
    assert b["picking"]["can_lend"] >= 1


def test_nobody_packs_what_is_not_picked():
    d = _day(pick_hours=40, pickers=4, packers=6)   # picking needs 10 h, so packing starves
    st = floor.state(d, 6.0)
    path = d.run(d.capacity(), st.done, 0, st.hours, st.release)
    assert (path[:, 1] / 8 <= path[:, 0] / 40 + 1e-9).all()
    b = _rows(d, st)
    assert b["packing"]["status"] == "late" and b["packing"]["extra_people_needed"] is None and b["packing"]["waiting_for"] == "picking"
    assert b["picking"]["extra_people_needed"] == 2  # 40 h in the 7 h to 13:00 is 5.7 people, 4 are there


def test_moves_fix_a_late_step_without_breaking_another():
    d = _day(pick_hours=30, pack_hours=8, pickers=4, packers=3)
    st = floor.state(d, 6.0)
    before = floor.late_hours(d, d.run(d.capacity(), st.done, 0, st.hours, st.release), st)
    moves = floor.suggest_moves(d, st)
    after = floor.late_hours(d, d.run(d.capacity(), st.done, 0, st.hours, st.release), st)
    assert before.sum() > 1 and after.sum() < 0.1 and (after <= before + floor.MAX_HARM).all()
    assert moves and all(m["to_activity"] == "picking" for m in moves)


def test_no_move_when_nobody_is_trained_or_nobody_is_free():
    alone = pd.DataFrame({"worker_id": [f"W{i}" for i in range(7)], "primary_activity": ["picking"] * 4 + ["packing"] * 3, "shift": "day",
                          "skills": ["picking"] * 4 + ["packing"] * 3, "skill_factor": 1.0})
    d = _day(pick_hours=30, pickers=4, packers=3, roster=alone)
    assert floor.suggest_moves(d, floor.state(d, 6.0)) == []
    d = _day(pick_hours=40, pack_hours=16, pickers=4, packers=2)
    st = floor.state(d, 6.0)
    late = floor.late_hours(d, d.run(d.capacity(), st.done, 0, st.hours, st.release), st)
    floor.suggest_moves(d, st)
    assert (floor.late_hours(d, d.run(d.capacity(), st.done, 0, st.hours, st.release), st) <= late + 3 * floor.MAX_HARM).all()


def test_a_loan_ends_and_the_walk_costs_time():
    d = _day(setup=SETUP | {"move_minutes": 15})
    d.move("W0", 8.0, ("A", "packing"), until=10.0)
    assert [d.people(d.slot(h))[0] for h in (7, 8, 9.75, 10)] == [4, 3, 3, 4]
    cap = d.capacity().sum(axis=1) * 4
    assert cap[d.slot(8.0)] == pytest.approx(5) and cap[d.slot(10.0)] == pytest.approx(5) and cap[d.slot(9.0)] == pytest.approx(6)
    d.move("W1", 9.0, None)
    assert d.people(d.slot(9.0)).sum() == 5


def test_speed_is_pulled_toward_the_plan_and_waiting_is_not_slowness():
    d = _day()
    # 4 pickers x 2 h = 8 h possible, half done
    st = floor.state(d, 8.0, _counts("08:00", 40, 40))
    assert st.pace[0] == pytest.approx((4 + 8) / (8 + 8))
    # packers did everything that was picked (1.6 h of work), though they could have done 4 h
    assert st.pace[1] == pytest.approx(1.0)


def test_sku_class_counts_in_standard_hours():
    wl = pd.DataFrame({"activity": "picking", "department": "A", "sku_class": ["small", "large"], "units": [100, 100], "hours": [2.0, 18.0]})
    r = pd.DataFrame({"worker_id": ["W0"], "primary_activity": "picking", "skills": "picking", "skill_factor": 1.0, "shift": "day"})
    d = floor.Day(floor.Setup.from_dict(SETUP), wl, pd.DataFrame({"worker_id": ["W0"], "department": "A", "activity": "picking"}), r, FLOWS, ONE)
    c = pd.DataFrame({"department": "A", "activity": "picking", "sku_class": ["small", "large"], "units_done": [50, 10]})
    assert d.to_hours(c, "units_done")[0] == pytest.approx(50 * 0.02 + 10 * 0.18)


def test_more_work_than_planned_is_noticed():
    d = _day()
    st = floor.state(d, 8.0, _counts("08:00", 60, 60, units_waiting=[190, np.nan]))
    assert st.hours[0] == pytest.approx(25) and st.hours[1] == pytest.approx(10) and "25% more work" in st.notes[0]


def test_night_shift_crosses_midnight():
    s = floor.Setup.from_dict({"shifts": {"night": ["22:00", "06:00"]}, "cutoffs": [{"name": "t", "flow": "outbound", "time": "05:00"}]})
    assert (s.start, s.end, s.hour("01:30")) == (22, 30, 25.5) and floor.clock(25.5) == "01:30"


def test_overtime_keeps_the_day_shift_on():
    setup = SETUP | {"cutoffs": [{"name": "truck", "flow": "outbound", "time": "16:00", "share": 1.0}]}
    d = _day(setup=setup, overtime={("A", "picking"): 4.0})
    assert d.people(d.slot(14.5))[0] == 4 and d.people(d.slot(15.0))[0] == 0
    assert d.capacity()[:, 0].sum() == pytest.approx(4 * 8 + 4)


@pytest.mark.parametrize("change, why", [
    ({"cutoffs": [{"name": "t", "flow": "sideways", "time": "10:00"}]}, "flow must be"),
    ({"release": {"outbound": {"06:00": 0.5, "13:00": 0.9}}}, "rise to 1.0"),
    ({"shifts": {"day": ["6 am", "14:00"]}}, "not a clock time"),
])
def test_bad_setup_is_refused(change, why):
    with pytest.raises(ValueError, match=why):
        floor.Setup.from_dict(SETUP | change)


def test_cutoff_before_the_work_is_released_is_refused():
    with pytest.raises(ValueError, match="before that much is released"):
        _day(setup=SETUP | {"release": {"outbound": {"06:00": 0.5, "13:30": 1.0}}})


@pytest.mark.parametrize("counts, why", [
    (_counts("08:00", 40, -1), "below 0"),
    (_counts("08:00", 40, 40).assign(department="Z"), "not in today's plan"),
    (pd.concat([_counts("08:00", 40, 40)] * 2), "twice"),
    (_counts("23:00", 40, 40), "outside the day"),
])
def test_bad_counts_are_refused(counts, why):
    with pytest.raises(ValueError, match=why):
        floor.read_progress(counts, "08:00", _day())


def test_a_check_without_a_fresh_count_is_refused():
    d = _day()
    with pytest.raises(ValueError, match="pass the units done"):
        floor.state(d, 8.0)
    with pytest.raises(ValueError, match="newest one is 08:00"):
        floor.state(d, 9.0, _counts("08:00", 40, 40))


def test_moves_beat_no_moves_on_bad_days():
    d = _day(pick_hours=22, pack_hours=9, pickers=4, packers=2)
    r = floor_test.run(d, days=25, seed=5)
    late = {t["policy"]: t["outbound_units_late_pct"] for t in r["table"]}
    assert late["hourly check"] <= late["start board"] and 0 < late["start board"]


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    home = tmp_path_factory.mktemp("ws")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("SCA_HOME", str(home))
        synthetic.write(synthetic.generate(synthetic.WarehouseConfig(days=60)), home)
        Coordinator().run_day(cli._next_day(workspace.load("volumes.csv")))
        yield home


def _progress(share):
    day = shift_day.build(shift_day._load())
    return pd.DataFrame([{"department": d, "activity": a, "units_done": round(share * u)} for (d, a), u in zip(day.cells, day.units)])


def test_the_running_day(site, capsys):
    out = FloorAgent().start(["W002"])
    assert out.data["time"] == "06:00" and len(out.data["board"]) == 15
    hourly = pd.read_csv(site / "hourly_plan.csv")
    assert hourly.groupby(["department", "activity"])["units_by_end_of_hour"].apply(lambda s: s.is_monotonic_increasing).all()

    _progress(0.12).to_csv(site / "counts.csv", index=False)
    cli.main(["shift", "check", "09:00", "--done", str(site / "counts.csv"), "--accept"])
    assert "Floor at 09:00" in capsys.readouterr().out
    first = shift_day._load()
    # the same question again gives moves on top of the recorded ones, and one entry per hour stays on the screen
    shift_day.check("09:00")
    assert [c["time"] for c in shift_day._load()["checks"]] == ["06:00", "09:00"]
    assert len(shift_day._load()["moves"]) == len(first["moves"])

    m = shift_day.record_move("W003", "09:15", "Furniture", "picking", until="11:00")
    day = shift_day.build(shift_day._load())
    assert day.cells[day.where[day.w["W003"], day.slot(10.0)]] == ("Furniture", "picking") and m["until"] == "11:00"
    cli.main(["shift", "move", "W004", "--at", "09:30", "--away"])
    day = shift_day.build(shift_day._load())
    assert day.where[day.w["W004"], day.slot(12.0)] == -1
    with pytest.raises(ValueError, match="not in the roster"):
        shift_day.record_move("X1", "09:15", "Furniture", "picking")
    with pytest.raises(SystemExit):
        cli.main(["shift", "check", "10:00"])


def test_screen_is_one_safe_file(site):
    shift_day.start()
    d = shift_day._load()
    d["checks"][0]["summary"] = "</script><img src=x>"
    page = floor_view.html(floor_view.payload(d))
    assert "</script><img" not in page and "/*DATA*/null" not in page and "http" not in page
    assert str(site) not in page


def test_setup_is_needed_and_the_demo_one_does_not_survive_an_import(site, tmp_path, monkeypatch):
    from supply_chain_agents import importer
    assert json.loads((site / "floor_setup.json").read_text())["example"]
    monkeypatch.setenv("SCA_HOME", str(tmp_path / "own"))
    with pytest.raises(FileNotFoundError, match="sca shift setup"):
        floor.Setup.load()
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig(days=30)), workspace.home())
    files = importer.write_templates(tmp_path / "t")
    out = importer.import_history(workspace.path("task_log.csv"), None)
    assert out["ok"], out["report_markdown"]
    assert files and not workspace.path("floor_setup.json").exists()


def test_generating_the_demo_keeps_your_own_setup(tmp_path):
    (tmp_path / "floor_setup.json").write_text(json.dumps(SETUP))
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig(days=10)), tmp_path)
    assert json.loads((tmp_path / "floor_setup.json").read_text()) == SETUP


def _plan(setup, evening=6, flex=0):
    """12 people, one step, 40 h of work of which half is released at 14:00 and due at 22:00."""
    from supply_chain_agents import workforce
    n = 12
    roster = pd.DataFrame({"worker_id": [f"W{i:02d}" for i in range(n)], "primary_activity": "picking", "skills": "picking", "skill_factor": 1.0,
                           "home_department": "A", "departments": "A", "shift": ["evening"] * evening + ["day"] * (n - evening)})
    std = pd.DataFrame({"activity": ["picking"], "department": "A", "sku_class": "x", "min_per_unit": 1.0})
    fc = pd.DataFrame({"department": ["A"], "sku_class": "x", "inbound_units": 0, "outbound_units": 2400})
    policy = workforce.WorkforcePolicy(flex_max_people=flex, overtime_max_share=0.0)
    return workforce.deploy_day(fc, std, roster, ShiftAssumptions(8, 0, 1.0), policy, flows={"picking": "outbound"}, setup=setup)


PLAN_SETUP = {"shifts": {"day": ["06:00", "14:00"], "evening": ["14:00", "22:00"]},
              "cutoffs": [{"name": "truck", "flow": "outbound", "time": "22:00", "share": 1.0}],
              "release": {"outbound": {"06:00": 0.5, "13:59": 0.5, "14:00": 1.0}}}


def test_daily_plan_puts_enough_people_on_the_late_shift():
    setup = floor.Setup.from_dict(PLAN_SETUP)
    plan = _plan(setup)
    shifts = plan["by_shift"].iloc[0]
    assert shifts["evening"] >= 3 and shifts["day"] + shifts["evening"] == 5 and plan["summary"]["shortfall_hours"].sum() == 0
    # with two people in the evening, 16 of the 20 late hours can be done (and a minute's work by the day shift)
    short = _plan(setup, evening=2)
    assert short["summary"]["shortfall_hours"].sum() == pytest.approx(3.84, abs=0.02)
    # over the whole day there would be enough, which is all the plan saw before
    assert _plan(None, evening=2)["summary"]["shortfall_hours"].sum() == 0
    helped = _plan(setup, evening=2, flex=2)
    assert helped["summary"]["shortfall_hours"].sum() == 0 and helped["flex_shifts"][0]["to"] == 22


def test_flex_people_count_in_the_hourly_view():
    d = _day(flex={("A", "picking"): 4.0})
    assert d.capacity()[:, 0].sum() == pytest.approx(4 * 8 + 4)
    assert d.flex_cap[d.slot(13.0):, 0].sum() == pytest.approx(0)  # picking is due at 13:00


def test_plan_says_when_shifts_are_not_used(site, monkeypatch, tmp_path):
    from supply_chain_agents.agents import PlanningAgent
    roster = workspace.load("roster.csv")
    setup, notes = PlanningAgent._shifts(roster)
    assert setup and "example times" in notes[0]
    assert PlanningAgent._shifts(roster.drop(columns="shift"))[0] is None
    with pytest.raises(ValueError, match="not in floor_setup.json"):
        PlanningAgent._shifts(roster.assign(shift="night"))
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    assert PlanningAgent._shifts(roster) == (None, ["Shifts and truck cut-offs are not in this plan. `sca shift setup` adds them."])
