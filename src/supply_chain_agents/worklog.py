"""What the task log can tell us beyond minutes per unit.

When the log holds every task (an imported WMS export does, the demo's 5% sample does not):

- the hours really worked per day and activity are known, so a plan can be checked against
  them instead of against our own standards;
- we can see how much of a flow each activity handles. Not every unit that is picked is packed,
  and a replenishment move is not a pick.
"""

from __future__ import annotations

import pandas as pd

CELL = ["department", "sku_class"]


def drivers(flows: dict[str, str], present) -> dict[str, str]:
    """The activity that counts each flow's units: the first one of the flow found in the log."""
    present = set(present)
    out: dict[str, str] = {}
    for a, f in flows.items():
        if a in present:
            out.setdefault(f, a)
    return out


def is_complete(tasks: pd.DataFrame, volumes: pd.DataFrame, flows: dict[str, str]) -> bool:
    """True when the units in the log match volumes.csv within 5%, over the days they share."""
    drv = drivers(flows, tasks["activity"])
    shared = set(tasks["date"]) & set(volumes["date"])
    if not shared or not drv:
        return False
    v = volumes[volumes["date"].isin(shared)]
    t = tasks[tasks["date"].isin(shared)]
    for flow, a in drv.items():
        total = float(v[f"{flow}_units"].sum())
        if total and not 0.95 <= float(t.loc[t["activity"] == a, "units"].sum()) / total <= 1.05:
            return False
    return True


def hours(tasks: pd.DataFrame) -> pd.Series:
    """Logged hours, indexed by (date, activity)."""
    return tasks.groupby(["date", "activity"])["minutes"].sum() / 60


def flow_shares(tasks: pd.DataFrame, flows: dict[str, str]) -> pd.DataFrame:
    """Units and tasks of each activity per unit and task of its flow, by department and SKU class.

    Work in a cell whose flow has no units (packing logged under another SKU class, say) is spread over
    the department's other cells, so its minutes are not lost.
    """
    g = tasks.groupby(["activity"] + CELL).agg(units=("units", "sum"), tasks=("units", "size"),
                                               minutes=("minutes", "sum")).reset_index()
    parts = []
    for flow, drv in drivers(flows, g["activity"]).items():
        base = g.loc[g["activity"] == drv, CELL + ["units", "tasks"]]
        own = g[g["activity"].map(flows) == flow].merge(base, on=CELL, how="left", suffixes=("", "_flow"))
        own["seen"] = own["minutes"].where(own["units_flow"].notna(), 0.0)
        dept = own.groupby(["activity", "department"])[["minutes", "seen"]].transform("sum")
        spread = (dept["minutes"] / dept["seen"].where(dept["seen"] > 0)).fillna(1.0)
        own["units_per_flow_unit"] = own["units"] / own["units_flow"] * spread
        own["tasks_per_flow_task"] = own["tasks"] / own["tasks_flow"] * spread
        parts.append(own)
    return pd.concat(parts)[["activity"] + CELL + ["units_per_flow_unit", "tasks_per_flow_task"]]


def unplanned(tasks: pd.DataFrame, flows: dict[str, str]) -> list[str]:
    """Activity and department pairs whose flow has no units at all, so no plan will include them."""
    drv = drivers(flows, tasks["activity"])
    seen = {f: set(tasks.loc[tasks["activity"] == a, "department"]) for f, a in drv.items()}
    hrs = tasks.groupby(["activity", "department"])["minutes"].sum() / 60
    return [f"{a} in {d}: {h:,.0f} logged hours will not be planned, because {drv[flows[a]]} has no units there"
            for (a, d), h in hrs.items() if d not in seen[flows[a]]]
