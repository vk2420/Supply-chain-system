import json

import numpy as np
import pandas as pd

from supply_chain_agents import backtest, importer, margin, standards, synthetic
from supply_chain_agents.core import Field, Schema, validate
from supply_chain_agents.packs import available


def test_core_validate_reports_why_rows_drop():
    schema = Schema("t", [Field("a"), Field("n", "float", min_value=0)])
    df = pd.DataFrame({"a": ["x", "", "y", "z"], "n": ["1", "2", "oops", "-1"]})
    out, rep = validate(df, schema)
    assert list(out["a"]) == ["x"]
    assert sum(rep.dropped.values()) == 3


def test_core_validate_missing_column_is_an_error():
    out, rep = validate(pd.DataFrame({"a": [1]}), Schema("t", [Field("a"), Field("b")]))
    assert not rep.ok and "missing" in rep.errors[0]


def _as_messy_export(tasks: pd.DataFrame, seed: int = 0) -> pd.DataFrame:
    """Turn a clean synthetic task log into a WMS-style export with codes, timestamps and junk."""
    rng = np.random.default_rng(seed)
    codes = {"receiving": "RCV", "putaway": "PTW", "picking": "PCK", "packing": "PAK", "loading": "LDG"}
    start = pd.to_datetime(tasks["date"]) + pd.to_timedelta(rng.integers(360, 1200, len(tasks)), unit="min")
    raw = pd.DataFrame({
        "User": tasks["worker_id"], "Task Type": tasks["activity"].map(codes), "Qty": tasks["units"],
        "Start": start, "End": start + pd.to_timedelta(tasks["minutes"], unit="min"),
        "Area": tasks["department"], "Class": tasks["sku_class"],
    })
    junk = pd.DataFrame({"User": ["U9", "U9", "U9"], "Task Type": ["PCK", "BREAK", "PCK"], "Qty": [0, 5, 3],
                         "Start": [start.iloc[0]] * 3, "End": [start.iloc[0] - pd.Timedelta(minutes=5),
                                                               start.iloc[0], start.iloc[0] + pd.Timedelta(hours=9)],
                         "Area": ["Furniture"] * 3, "Class": ["medium"] * 3})
    return pd.concat([raw, junk], ignore_index=True)


def test_import_messy_export_recovers_standards(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path / "ws"))
    d = synthetic.generate(synthetic.WarehouseConfig(days=40, seed=5))
    raw = _as_messy_export(d["tasks"])
    raw.to_csv(tmp_path / "export.csv", index=False)
    mapping = dict(importer.EXAMPLE_MAPPING)
    mapping["columns"] = {"worker_id": "User", "activity": "Task Type", "units": "Qty", "start_time": "Start",
                          "end_time": "End", "department": "Area", "sku_class": "Class"}
    (tmp_path / "map.json").write_text(json.dumps(mapping))
    out = importer.import_history(tmp_path / "export.csv", tmp_path / "map.json")
    assert out["ok"], out["report_markdown"]
    rep = out["reports"][0]
    assert rep["rows_out"] <= len(d["tasks"])
    assert rep["rows_in"] - rep["rows_out"] >= 3  # the junk rows are gone
    tasks = pd.read_csv(tmp_path / "ws" / "task_log.csv")
    g = standards.grade(standards.estimate_standards(tasks), d["truth"])
    assert g["pooled_mape_pct"] < 10
    roster = pd.read_csv(tmp_path / "ws" / "roster.csv")
    assert {"worker_id", "skills", "skill_factor"} <= set(roster.columns)


def test_template_import_and_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path / "ws"))
    paths = importer.write_templates(tmp_path / "tpl")
    out = importer.import_history(paths["task_export"], paths["mapping"])
    assert out["ok"]
    from supply_chain_agents.agents import Coordinator
    res = Coordinator().run_day("2026-03-09")
    assert "# Labour plan" in res["report"]


def test_backtest_on_demo(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig(days=90, seed=4)), tmp_path)
    s = backtest.run(window_days=21, policy=margin.MarginPolicy(target_coverage=None))
    assert s["days"] == 21
    # The demo site staffs from last week's volume plus 8%, so it over-staffs more than the plan.
    assert s["plan_over_person_days"] < s["actual_over_person_days"]
    assert (tmp_path / "backtest_report.md").exists()
    # With the default safety margin the plan is short less often than the shifts that were run.
    d = backtest.run(window_days=21)
    assert d["plan_short_person_days"] < d["actual_short_person_days"]


def test_labour_pack_is_registered():
    packs = available()
    names = {p.name for p in packs}
    assert "warehouse-labour" in names
    tools = {fn.__name__ for p in packs for fn in p.tools}
    assert {"import_history", "backtest_plan", "write_import_templates"} <= tools
