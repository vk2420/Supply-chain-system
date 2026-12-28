"""Bring your own history: turn a WMS task export into the planner's files.

Input: one CSV with a row per completed task (the format most WMS and labour
systems can export), plus a small JSON mapping that says which of your columns
is which. Output, written to the workspace:

- task_log.csv     clean tasks with minutes per task
- volumes.csv      daily inbound / outbound units, derived from the tasks
                   (or validated from your own file)
- roster.csv       workers, trained activities and personal pace, derived from
                   the tasks (or validated from your own file)
- activities.json  which activities are driven by inbound or outbound units
- import_report.md what was kept, dropped and why

Run `sca template` to get an example export and mapping to copy.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import forecast, known_work, standards, workspace, worklog
from .core import Field, Schema, ValidationReport, apply_mapping, validate

TASK_EXPORT = Schema(
    "task export",
    [
        Field("worker_id", description="person or badge id", example="U1043"),
        Field("activity", description="task type, translated by activity_map", example="picking"),
        Field("units", "float", min_value=0.0001, description="units handled in the task", example="12"),
        Field("start_time", "datetime", required=False, description="task start", example="2026-03-02 08:14:00"),
        Field("end_time", "datetime", required=False, description="task end", example="2026-03-02 08:41:30"),
        Field("minutes", "float", required=False, description="task duration, if no start/end", example=""),
        Field("date", "date", required=False, description="work date, if no start_time", example=""),
        Field("department", required=False, description="department, area or client", example="Furniture"),
        Field("sku_class", required=False, description="handling class; or derive it with sku_class_rule", example="large"),
        Field("tasks", "float", required=False, min_value=1, description="tasks behind the row, if the export holds totals", example=""),
        Field("sku_measure", "float", required=False, description="cube or weight used by sku_class_rule", example="0.12"),
    ],
)

TASK_LOG = Schema(
    "task_log",
    [Field("date", "date"), Field("worker_id"), Field("activity"), Field("department"),
     Field("sku_class"), Field("units", "float", min_value=0.0001), Field("minutes", "float", min_value=0.01),
     Field("tasks", "float", required=False, min_value=1)],
)

VOLUMES = Schema(
    "volumes",
    [Field("date", "date"), Field("department"), Field("sku_class"),
     Field("inbound_units", "int", min_value=0), Field("outbound_units", "int", min_value=0),
     Field("inbound_tasks", "int", required=False, min_value=0),
     Field("outbound_tasks", "int", required=False, min_value=0)],
    key=["date", "department", "sku_class"],
)

ROSTER = Schema(
    "roster",
    [Field("worker_id"), Field("primary_activity"), Field("skills"),
     Field("skill_factor", "float", min_value=0.1), Field("shift", required=False),
     Field("home_department", required=False), Field("departments", required=False)],
    key=["worker_id"],
)

ACTUAL_SHIFTS = Schema(
    "actual_shifts",
    [Field("date", "date", description="work date", example="2026-03-02"),
     Field("activity", description="activity, same names as the task log", example="picking"),
     Field("headcount", "int", min_value=0, description="people who worked on it that day", example="31"),
     Field("paid_hours", "float", required=False, min_value=0, description="optional paid hours", example="279")],
    key=["date", "activity"],
)

CALENDAR = Schema(
    "calendar",
    [Field("date", "date", description="day it applies to, past or future", example="2026-03-20"),
     Field("closed", required=False, description="yes if nobody works, no if a usually closed day is worked", example=""),
     Field("event", required=False, description="promotion or holiday name, the same each time", example="spring promo")],
    key=["date"],
)

EXAMPLE_MAPPING = {
    "columns": {
        "worker_id": "User",
        "activity": "Task Type",
        "units": "Qty",
        "start_time": "Start",
        "end_time": "End",
        "department": "Area",
        "sku_measure": "Unit Cube m3",
    },
    "activity_map": {"RCV": "receiving", "PTW": "putaway", "PCK": "picking", "PAK": "packing", "LDG": "loading"},
    "activity_flow": {"receiving": "inbound", "putaway": "inbound",
                      "picking": "outbound", "packing": "outbound", "loading": "outbound"},
    "sku_class_rule": {"bins": [0.005, 0.05, 0.3], "labels": ["small", "medium", "large", "bulky"]},
    "default_department": "All",
    "default_sku_class": "standard",
    "max_task_minutes": 240,
    "long_task_minutes": 30,
    "min_tasks_for_skill": 20,
}


def read_mapping(path: str | Path | None) -> dict:
    if path is None:
        return {}
    return json.loads(Path(path).read_text())


def clean_tasks(raw: pd.DataFrame, mapping: dict) -> tuple[pd.DataFrame, ValidationReport]:
    cols = mapping.get("columns") or {c: c for c in raw.columns}
    df = apply_mapping(raw, cols, {"activity": mapping.get("activity_map", {})})
    df, rep = validate(df, TASK_EXPORT)
    if not rep.ok:
        return df, rep
    flows = mapping.get("activity_flow") or workspace.DEFAULT_FLOWS
    unknown = ~df["activity"].isin(list(flows))
    if unknown.any():
        vals = sorted(df.loc[unknown, "activity"].astype(str).unique().tolist())[:10]
        rep.dropped[f"activity not in activity_flow (e.g. {vals}); add it to activity_map/activity_flow"] = int(unknown.sum())
        df = df[~unknown]

    # Minutes from start/end when no duration column.
    if "minutes" not in df.columns or df["minutes"].isna().all():
        if not {"start_time", "end_time"} <= set(df.columns):
            rep.errors.append("need either a minutes column or both start_time and end_time")
            return df, rep
        df["minutes"] = (df["end_time"] - df["start_time"]).dt.total_seconds() / 60
    if "date" not in df.columns or df["date"].isna().all():
        if "start_time" not in df.columns:
            rep.errors.append("need either a date column or start_time")
            return df, rep
        df["date"] = df["start_time"].dt.date.astype("string")

    max_min = float(mapping.get("max_task_minutes", 240))
    totals = "tasks" in df.columns  # one row per person, activity and day: judge the time per task, and the row against a day
    if totals:
        df["tasks"] = worklog.counts(df)
    bad_dur = (df["minutes"].isna() | (df["minutes"] <= 0) | (df["minutes"] / worklog.counts(df) > max_min)
               | (df["minutes"] > max(max_min, 24 * 60)))
    rep.dropped[f"duration missing, zero/negative or over {max_min:g} min"] = int(bad_dur.sum())
    df = df[~bad_dur]

    if "department" not in df.columns:
        df["department"] = mapping.get("default_department", "All")
    df["department"] = df["department"].fillna(mapping.get("default_department", "All"))

    rule = mapping.get("sku_class_rule")
    if ("sku_class" not in df.columns or df["sku_class"].isna().all()) and rule and "sku_measure" in df.columns:
        edges = [-np.inf] + list(rule["bins"]) + [np.inf]
        df["sku_class"] = pd.cut(df["sku_measure"], edges, labels=rule["labels"]).astype("string")
    if "sku_class" not in df.columns:
        df["sku_class"] = mapping.get("default_sku_class", "standard")
    df["sku_class"] = df["sku_class"].fillna(mapping.get("default_sku_class", "standard"))

    # Impossible times, judged against the time a task of that size usually takes. A slow task is still
    # time somebody worked, so it only goes when it is both long and far over the usual.
    long_min = float(mapping.get("long_task_minutes", 30))
    std = standards.two_part(df, k=20.0).set_index(standards.KEYS)
    std = std.reindex(pd.MultiIndex.from_frame(df[standards.KEYS]))
    usual = std["min_per_task"].to_numpy() * worklog.counts(df).to_numpy(float) + std["min_per_extra_unit"].to_numpy() * df["units"].to_numpy(float)
    minutes = df["minutes"].to_numpy(float)
    fast, slow = minutes < usual / 10, (minutes > 10 * usual) & (minutes > long_min)
    rep.dropped["more than 10x faster than a task of that size"] = int(fast.sum())
    rep.dropped[f"more than 10x slower than a task of that size and over {long_min:g} min"] = int(slow.sum())
    gone = float(minutes[fast | slow].sum() / minutes.sum()) if len(df) else 0.0
    if gone > 0.05:
        rep.warnings.append(f"the tasks dropped as too fast or too slow hold {gone:.0%} of the logged time. If that was real work, "
                            "raise long_task_minutes in the mapping, or the plan will be short")
    df = df[~(fast | slow)]

    out = df[TASK_LOG.required + (["tasks"] if totals else [])].copy()
    out["minutes"] = out["minutes"].round(2)
    out, rep2 = validate(out, TASK_LOG)
    rep.errors += rep2.errors
    rep.rows_out = len(out)
    if rep.rows_in and rep.rows_out / rep.rows_in < 0.5 and not any("half" in e for e in rep.errors):
        rep.errors.append("more than half the rows were dropped; check the column mapping")
    thin = out.groupby(["activity", "department", "sku_class"]).size()
    thin = thin[thin < 30]
    if len(thin):
        rep.warnings.append(f"{len(thin)} activity/department/SKU-class cells have under 30 tasks; "
                            "their standards will lean on other departments")
    low = worklog.low_time_warning(out)
    if low:
        rep.warnings.append(low)
    n_days = out["date"].nunique()
    if n_days < 28:
        rep.warnings.append(f"only {n_days} days of history; 8 weeks or more gives a steadier forecast")
    return out.reset_index(drop=True), rep


def derive_volumes(tasks: pd.DataFrame, flows: dict[str, str]) -> pd.DataFrame:
    """Daily units and tasks per flow, counted at the first activity of each flow."""
    keys = ["date", "department", "sku_class"]
    parts = []
    for flow in ["inbound", "outbound"]:
        drivers = [a for a, f in flows.items() if f == flow and a in set(tasks["activity"])]
        if not drivers:
            continue
        g = tasks.assign(n=worklog.counts(tasks))[tasks["activity"] == drivers[0]].groupby(keys)
        parts += [g["units"].sum().rename(f"{flow}_units"), g["n"].sum().rename(f"{flow}_tasks")]
    vol = pd.concat(parts, axis=1).fillna(0).round().astype(int).reset_index()
    cols = ["inbound_units", "outbound_units", "inbound_tasks", "outbound_tasks"]
    for c in cols:
        if c not in vol.columns:
            vol[c] = 0
    return vol[keys + cols].sort_values(keys).reset_index(drop=True)


def derive_roster(tasks: pd.DataFrame, min_tasks: int = 20) -> pd.DataFrame:
    """Skills = activities a person did often enough; pace = their minutes vs the cell average.

    Home department = where they spent most time; departments = home plus any other where they did
    at least `min_tasks` tasks and 10% of their time (so they are already cross-trained for it).
    """
    keys = ["activity", "department", "sku_class"]
    cell_rate = tasks.groupby(keys)["minutes"].sum() / tasks.groupby(keys)["units"].sum()
    t = tasks.join(cell_rate.rename("cell_rate"), on=keys)
    t["std_minutes"] = t["units"] * t["cell_rate"]
    t["n"] = worklog.counts(t)
    if "tasks" in t.columns:  # totals: what a day's work should take depends on its tasks as well as its units
        std = standards.two_part(t, k=20.0).set_index(keys).reindex(pd.MultiIndex.from_frame(t[keys]))
        t["std_minutes"] = std["min_per_task"].to_numpy() * t["n"] + std["min_per_extra_unit"].to_numpy() * t["units"]
    rows = []
    for wid, g in t.groupby("worker_id"):
        counts = g.groupby("activity")["n"].sum()
        skills = counts[counts >= min_tasks].index.tolist() or [counts.idxmax()]
        hours = g.groupby("activity")["minutes"].sum()
        primary = hours[skills].idxmax()
        n = len(g)
        raw = float(g["minutes"].sum() / g["std_minutes"].sum())
        factor = 1 + (np.clip(raw, 0.6, 1.6) - 1) * n / (n + 50)
        dmin = g.groupby("department")["minutes"].sum().sort_values(ascending=False)
        dcount = g.groupby("department")["n"].sum()
        home_dept = dmin.index[0]
        others = [d for d in dmin.index[1:] if dcount[d] >= min_tasks and dmin[d] >= 0.1 * dmin.sum()]
        rows.append({"worker_id": wid, "primary_activity": primary,
                     "skills": ";".join([primary] + [s for s in skills if s != primary]),
                     "home_department": home_dept, "departments": ";".join([home_dept] + others),
                     "skill_factor": round(factor, 3), "tasks": int(g["n"].sum()),
                     "last_seen": g["date"].max()})
    return pd.DataFrame(rows)


def import_history(task_file: str | Path, mapping_file: str | Path | None = None,
                   volumes_file: str | Path | None = None, roster_file: str | Path | None = None,
                   actual_shifts_file: str | Path | None = None,
                   calendar_file: str | Path | None = None) -> dict:
    mapping = read_mapping(mapping_file)
    flows = mapping.get("activity_flow") or dict(workspace.DEFAULT_FLOWS)
    raw = pd.read_csv(task_file, low_memory=False)
    tasks, rep = clean_tasks(raw, mapping)
    reports = [rep]
    written = {}
    if rep.ok:
        written["task_log"] = str(workspace.save(tasks, "task_log.csv"))
        idle = [a for a in flows if a not in set(tasks["activity"])]
        if idle:
            rep.warnings.append(f"no tasks for {', '.join(idle)} in the export, so they will not be planned")
            flows = {a: f for a, f in flows.items() if a not in idle}
        rep.warnings += worklog.unplanned(tasks, flows)
        p = workspace.home() / "activities.json"
        p.write_text(json.dumps(flows, indent=2))
        written["activities"] = str(p)

        if volumes_file:
            vol, vrep = validate(pd.read_csv(volumes_file), VOLUMES)
            reports.append(vrep)
        else:
            vol = derive_volumes(tasks, flows)
            reports.append(ValidationReport("volumes (derived from tasks)", len(vol), len(vol)))
        if reports[-1].ok:
            written["volumes"] = str(workspace.save(vol, "volumes.csv"))

        if roster_file:
            ros, rrep = validate(pd.read_csv(roster_file), ROSTER)
            reports.append(rrep)
        else:
            ros = derive_roster(tasks, int(mapping.get("min_tasks_for_skill", 20)))
            reports.append(ValidationReport("roster (derived from tasks)", len(ros), len(ros),
                                            warnings=["derived roster includes everyone in the history; "
                                                      "remove leavers or pass your own roster file"]))
        if reports[-1].ok:
            written["roster"] = str(workspace.save(ros, "roster.csv"))

        # Imported data has no hidden truth; drop any left from a demo.
        workspace.path("hidden_true_standards.csv").unlink(missing_ok=True)
        setup = workspace.path("floor_setup.json")  # the demo site's shifts and cut-offs are not yours
        if setup.exists() and json.loads(setup.read_text()).get("example"):
            setup.unlink()

    if actual_shifts_file:
        act, arep = validate(pd.read_csv(actual_shifts_file), ACTUAL_SHIFTS)
        reports.append(arep)
        if arep.ok:
            written["actual_shifts"] = str(workspace.save(act, "actual_shifts.csv"))

    if calendar_file:
        cal = pd.read_csv(calendar_file, dtype=str)
        forecast.read_calendar(cal)  # refuses unreadable dates, repeated dates and unclear closed values
        reports.append(ValidationReport("calendar", len(cal), len(cal)))
        written["calendar"] = str(workspace.save(cal, "calendar.csv"))

    md = "# Import report\n\n" + "\n\n".join(r.markdown() for r in reports)
    workspace.home().mkdir(parents=True, exist_ok=True)
    (workspace.home() / "import_report.md").write_text(md)
    return {"ok": all(r.ok for r in reports), "written": written,
            "reports": [r.to_dict() for r in reports], "report_markdown": md}


def write_templates(out_dir: str | Path, rows: int = 400, seed: int = 11) -> dict[str, str]:
    """Write an example raw export, mapping and actual-shifts file (all synthetic)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    codes = {"receiving": "RCV", "putaway": "PTW", "picking": "PCK", "packing": "PAK", "loading": "LDG"}
    base = {"receiving": 0.9, "putaway": 1.6, "picking": 2.2, "packing": 1.4, "loading": 0.8}
    recs, t0 = [], pd.Timestamp("2026-03-02 07:00")
    for i in range(rows):
        act = list(codes)[i % 5]
        cube = float(rng.choice([0.002, 0.02, 0.12, 0.6]))
        qty = int(rng.integers(1, 30))
        mins = qty * base[act] * (0.35 if cube < 0.005 else 1 if cube < 0.05 else 2.4 if cube < 0.3 else 5) \
            * rng.lognormal(0, 0.3)
        start = t0 + pd.Timedelta(days=i // 80, minutes=int(rng.integers(0, 600)))
        recs.append({"User": f"U{1000 + i % 25}", "Task Type": codes[act], "Qty": qty,
                     "Start": start.strftime("%Y-%m-%d %H:%M:%S"),
                     "End": (start + pd.Timedelta(minutes=mins)).strftime("%Y-%m-%d %H:%M:%S"),
                     "Area": ["Furniture", "Home Goods", "Bulky"][i % 3], "Unit Cube m3": cube,
                     "Item": f"SKU-{int(rng.integers(10000, 99999))}"})
    paths = {}
    p = out / "example_task_export.csv"; pd.DataFrame(recs).to_csv(p, index=False); paths["task_export"] = str(p)
    p = out / "mapping.json"; p.write_text(json.dumps(EXAMPLE_MAPPING, indent=2)); paths["mapping"] = str(p)
    p = out / "actual_shifts_template.csv"; ACTUAL_SHIFTS.template().to_csv(p, index=False); paths["actual_shifts"] = str(p)
    p = out / "calendar_template.csv"; CALENDAR.template().to_csv(p, index=False); paths["calendar"] = str(p)
    p = out / "known_work_template.csv"; known_work.SCHEMA.template().to_csv(p, index=False); paths["known_work"] = str(p)
    return paths
