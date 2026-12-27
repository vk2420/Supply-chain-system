import asyncio

import pandas as pd
import pytest

from supply_chain_agents import forecast, planner, standards, synthetic


@pytest.fixture(scope="module")
def data():
    return synthetic.generate(synthetic.WarehouseConfig(days=70, workers=160, seed=1))


def test_standards_recover_hidden_truth(data):
    std = standards.estimate_standards(data["tasks"])
    g = standards.grade(std, data["truth"])
    assert g["pooled_mape_pct"] < 10


def test_pooling_helps_sparse_cells():
    cfg = synthetic.WarehouseConfig(days=40, workers=130, seed=3)
    d = synthetic.generate(cfg)
    # Thin out one cell so it only has a handful of tasks.
    t = d["tasks"]
    cell = (t["department"] == "Bulky") & (t["sku_class"] == "medium")
    t = pd.concat([t[~cell], t[cell].groupby("activity").head(3)])
    std = standards.estimate_standards(t)
    sparse = std[std["tasks"] <= 3]
    assert not sparse.empty
    assert (sparse["weight"] < 1).all()


def test_forecast_shape(data):
    last = data["volumes"]["date"].max()
    nxt = (pd.Timestamp(last) + pd.Timedelta(days=1)).date().isoformat()
    fc = forecast.forecast(data["volumes"], nxt)
    assert set(fc.columns) >= {"department", "sku_class", "inbound_units", "outbound_units"}
    assert (fc[["inbound_units", "outbound_units"]] >= 0).all().all()


def test_plan_covers_workload(data):
    std = standards.estimate_standards(data["tasks"])
    last = data["volumes"]["date"].max()
    fc = forecast.forecast(data["volumes"], (pd.Timestamp(last) + pd.Timedelta(days=1)).date().isoformat())
    plan = planner.plan_day(fc, std, data["roster"])
    s = plan["summary"]
    assert s["shortfall_hours"].sum() == 0
    a = plan["assignments"]
    assert a["worker_id"].is_unique
    skills = dict(zip(data["roster"]["worker_id"], data["roster"]["skills"].str.split(";")))
    assert all(r.activity in skills[r.worker_id] for r in a.itertuples())


def test_absences_reduce_available_people(data):
    std = standards.estimate_standards(data["tasks"])
    fc = forecast.forecast(data["volumes"], data["volumes"]["date"].max())
    absent = data["roster"]["worker_id"].head(10).tolist()
    plan = planner.plan_day(fc, std, data["roster"], absent=absent)
    assert not set(absent) & set(plan["assignments"]["worker_id"])


def test_cycle_and_mcp_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    from supply_chain_agents import mcp_server
    from supply_chain_agents.agents import Coordinator, ExceptionsAgent, FloorAgent

    from supply_chain_agents import labour_pack

    info = labour_pack.generate_demo_warehouse(days=60, workers=130, seed=2)
    nxt = (pd.Timestamp(info["last_history_date"]) + pd.Timedelta(days=1)).date().isoformat()
    out = Coordinator().run_day(nxt)
    assert "# Labour plan" in out["report"]
    assert len(FloorAgent().start().data["board"]) == 15
    counts = [{"department": "Furniture", "activity": "picking", "units_done": 30}]
    pace = labour_pack.check_floor_pace("10:00", counts)
    assert any(r["status"] == "late" for r in pace["data"]["board"]) and "no count for" in " ".join(pace["warnings"])
    exc = ExceptionsAgent().run(volume_change_pct=20, department="Furniture")
    assert "change_vs_previous_plan" in exc.data

    tools = asyncio.run(mcp_server.server.list_tools())
    names = {t.name for t in tools}
    assert {"plan_day", "estimate_standards", "run_daily_cycle", "floor_setup", "start_shift", "check_floor_pace", "record_move"} <= names
