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


def workload(fc: pd.DataFrame, standards: pd.DataFrame, flows: dict[str, str] | None = None) -> pd.DataFrame:
    flows = flows or DEFAULT_FLOWS
    std = standards.set_index(["activity", "department", "sku_class"])["min_per_unit"]
    parent = standards.groupby(["activity", "sku_class"])["min_per_unit"].mean()
    rows = []
    for r in fc.itertuples(index=False):
        for a, flow in flows.items():
            units = r.inbound_units if flow == "inbound" else r.outbound_units
            if units <= 0:
                continue
            key = (a, r.department, r.sku_class)
            if key in std.index:
                mpu, src = float(std[key]), "standard"
            elif (a, r.sku_class) in parent.index:
                mpu, src = float(parent[(a, r.sku_class)]), "fallback: other departments"
            else:
                raise ValueError(f"No standard for {key} and no fallback")
            rows.append(
                {"activity": a, "department": r.department, "sku_class": r.sku_class,
                 "units": int(units), "min_per_unit": round(mpu, 4),
                 "hours": round(units * mpu / 60, 2), "standard_source": src}
            )
    return pd.DataFrame(rows, columns=["activity", "department", "sku_class", "units", "min_per_unit",
                                       "hours", "standard_source"])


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


def plan_day(fc, standards, roster, assumptions=None, absent=None, flows=None, uplift=None):
    """uplift: {activity: factor} safety margin on forecast hours (see margin.py)."""
    assumptions = assumptions or ShiftAssumptions()
    flows = flows or DEFAULT_FLOWS
    uplift = uplift or {}
    wl = workload(fc, standards, flows)
    forecast_h = wl.groupby("activity")["hours"].sum().reindex(list(flows)).dropna().to_dict()
    demand = {a: h * uplift.get(a, 1.0) for a, h in forecast_h.items()}
    summary, assignments = assign(demand, roster, assumptions, absent)
    summary.insert(1, "forecast_hours", summary["activity"].map(forecast_h).round(2))
    summary.insert(2, "margin_uplift", summary["activity"].map(lambda a: uplift.get(a, 1.0)))
    return {"workload": wl, "summary": summary, "assignments": assignments,
            "assumptions": assumptions}
