"""Day-ahead labour plan.

1. Workload: forecast units x minutes per unit, per activity and department.
2. Assignment: OR-Tools CP-SAT puts each available worker on one activity they
   are trained for, covering the workload with as few people as possible and
   preferring each worker's primary activity.

Every headcount in the output can be traced back to units, a standard and a
capacity assumption. Nothing is guessed.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from ortools.sat.python import cp_model

from .workspace import DEFAULT_FLOWS


@dataclass
class ShiftAssumptions:
    shift_hours: float = 9.0
    break_hours: float = 1.0
    utilisation: float = 0.85  # share of paid working time spent on direct work

    @property
    def productive_hours(self) -> float:
        return (self.shift_hours - self.break_hours) * self.utilisation


WORKLOAD_COLUMNS = ["activity", "department", "sku_class", "units", "min_per_unit", "hours", "standard_source", "known",
                    "known_uplift"]
_RATES = ["min_per_unit", "min_per_task", "min_per_extra_unit", "units_per_flow_unit", "tasks_per_flow_task"]


def workload(fc: pd.DataFrame, standards: pd.DataFrame, flows: dict[str, str] | None = None,
             known: pd.DataFrame | None = None) -> pd.DataFrame:
    """Standard hours per activity, department and SKU class.

    fc: units per flow, and optionally tasks per flow (inbound_tasks, outbound_tasks). With tasks the
    two-part standard is used, without them minutes per unit.
    known: work already certain (see known_work.py): activity, department, sku_class, units, tasks,
    counted in the units of the flow. Its rows are marked, because the forecast's safety margin is not
    for them; an optional `uplift` column carries their own.
    """
    flows = flows or DEFAULT_FLOWS
    keys = ["activity", "department", "sku_class"]
    std = standards.reindex(columns=keys + _RATES)
    cells = {k: r for k, *r in zip(zip(*(std[c] for c in keys)), *(std[c] for c in _RATES))}
    by_class = {k: r.tolist() for k, r in std.groupby(["activity", "sku_class"])[_RATES].mean().iterrows()}
    by_activity = {k: r.tolist() for k, r in std.groupby("activity")[_RATES].mean().iterrows()}
    rows = []

    def add(a, department, sku_class, units, tasks, is_known=False, known_uplift=1.0):
        if not units > 0:
            return
        for table, key, src in ((cells, (a, department, sku_class), "standard"),
                                (by_class, (a, sku_class), "fallback: other departments"),
                                (by_activity, a, "fallback: whole activity")):
            if key in table:
                mpu, per_task, per_unit, u_share, t_share = table[key]
                break
        else:
            raise ValueError(f"No standard for {(a, department, sku_class)}: the task log has no {a} tasks")
        u = units if pd.isna(u_share) else units * u_share
        if pd.isna(tasks) or pd.isna(per_task):
            minutes = u * mpu
        else:
            minutes = (tasks if pd.isna(t_share) else tasks * t_share) * per_task + u * per_unit
        rows.append({"activity": a, "department": department, "sku_class": sku_class, "units": int(round(u)),
                     "min_per_unit": round(minutes / u, 4) if u else 0.0, "hours": round(minutes / 60, 2),
                     "standard_source": src, "known": is_known, "known_uplift": known_uplift})

    has_tasks = {f: f"{f}_tasks" in fc.columns for f in ("inbound", "outbound")}
    for r in fc.itertuples(index=False):
        for a, flow in flows.items():
            tasks = getattr(r, f"{flow}_tasks") if has_tasks[flow] else float("nan")
            add(a, r.department, r.sku_class, getattr(r, f"{flow}_units"), tasks)
    if known is not None:
        for r in known.itertuples(index=False):
            add(r.activity, r.department, r.sku_class, r.units, r.tasks, True, getattr(r, "uplift", 1.0))
    return pd.DataFrame(rows, columns=WORKLOAD_COLUMNS).astype({"known": bool})


def with_margin(wl: pd.DataFrame, uplift: dict[str, float] | None) -> pd.Series:
    """Hours to staff per workload row. The margin covers forecast misses, so known work has its own, smaller one."""
    factor = wl["activity"].map(uplift or {}).astype(float).fillna(1.0)
    return wl["hours"] * factor.where(~wl["known"], wl["known_uplift"])


def add_hour_columns(summary: pd.DataFrame, wl: pd.DataFrame, uplift: dict[str, float]) -> None:
    """Show where the planned hours come from: forecast, the margin on it, and known work."""
    fc_h = wl[~wl["known"]].groupby("activity")["hours"].sum()
    known_h = (wl["hours"] * wl["known_uplift"])[wl["known"]].groupby(wl["activity"]).sum()
    summary.insert(1, "forecast_hours", summary["activity"].map(fc_h).fillna(0.0).round(2))
    summary.insert(2, "margin_uplift", summary["activity"].map(lambda a: uplift.get(a, 1.0)))
    summary.insert(3, "known_hours", summary["activity"].map(known_h).fillna(0.0).round(2))


def repeatable(solver: cp_model.CpSolver, limit: float) -> None:
    """Same data, same plan. Stop on work done, not on the clock, and let the workers take turns.

    A clock limit makes the answer depend on how busy the computer is. The clock below is only a
    last resort for a machine far slower than usual.
    """
    solver.parameters.num_workers = 4
    solver.parameters.interleave_search = True
    solver.parameters.random_seed = 1
    solver.parameters.max_deterministic_time = limit
    solver.parameters.max_time_in_seconds = 15 * limit


def assign(
    demand_hours: dict[str, float],
    roster: pd.DataFrame,
    assumptions: ShiftAssumptions,
    absent: list[str] | None = None,
    time_limit_s: float = 5.0,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    absent = set(absent or [])
    workers = roster[~roster["worker_id"].isin(absent)].reset_index(drop=True)
    model = cp_model.CpModel()
    scale = 100  # centi-hours
    cap = {w.worker_id: int(round(assumptions.productive_hours / w.skill_factor * scale))
           for w in workers.itertuples()}
    x = {}
    for w in workers.itertuples():
        skills = w.skills.split(";")
        for a in skills:
            if a in demand_hours:
                x[w.worker_id, a] = model.NewBoolVar(f"x_{w.worker_id}_{a}")
        model.AddAtMostOne(v for (wid, _), v in x.items() if wid == w.worker_id)
    shortfall = {}
    for a, hrs in demand_hours.items():
        need = int(round(hrs * scale))
        shortfall[a] = model.NewIntVar(0, need, f"short_{a}")
        model.Add(sum(cap[wid] * v for (wid, aa), v in x.items() if aa == a) + shortfall[a] >= need)
    primary = dict(zip(workers["worker_id"], workers["primary_activity"]))
    used = sum(x.values())
    off_primary = sum(v for (wid, a), v in x.items() if primary[wid] != a)
    model.Minimize(10_000 * sum(shortfall.values()) + 100 * used + off_primary)
    solver = cp_model.CpSolver()
    repeatable(solver, time_limit_s)
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("Solver found no plan")
    assignments = [
        {"worker_id": wid, "activity": a, "capacity_hours": cap[wid] / scale,
         "primary_activity": primary[wid]}
        for (wid, a), v in x.items() if solver.Value(v)
    ]
    adf = pd.DataFrame(assignments, columns=["worker_id", "activity", "capacity_hours", "primary_activity"])
    summary = []
    for a, hrs in demand_hours.items():
        sub = adf[adf["activity"] == a]
        summary.append(
            {"activity": a, "workload_hours": round(hrs, 2),
             "required_fte": round(hrs / assumptions.productive_hours, 2),
             "headcount": int(len(sub)),
             "capacity_hours": round(float(sub["capacity_hours"].sum()), 2),
             "shortfall_hours": round(solver.Value(shortfall[a]) / scale, 2),
             "cross_trained_moves": int((sub["primary_activity"] != a).sum())}
        )
    idle = workers[~workers["worker_id"].isin(adf["worker_id"])]["worker_id"].tolist()
    sdf = pd.DataFrame(summary)
    sdf.attrs["solver_status"] = solver.StatusName(status)
    sdf.attrs["spare_workers"] = idle
    sdf.attrs["absent"] = sorted(absent & set(roster["worker_id"]))
    return sdf, adf


def plan_day(fc, standards, roster, assumptions=None, absent=None, flows=None, uplift=None, known=None):
    """uplift: {activity: factor} safety margin on forecast hours (see margin.py).
    known: certain work, see workload()."""
    assumptions = assumptions or ShiftAssumptions()
    flows = flows or DEFAULT_FLOWS
    uplift = uplift or {}
    wl = workload(fc, standards, flows, known)
    planned = with_margin(wl, uplift).groupby(wl["activity"]).sum()
    demand = planned.reindex(list(flows)).dropna().to_dict()
    summary, assignments = assign(demand, roster, assumptions, absent)
    add_hour_columns(summary, wl, uplift)
    return {"workload": wl, "summary": summary, "assignments": assignments,
            "assumptions": assumptions}
