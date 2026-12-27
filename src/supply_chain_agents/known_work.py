"""Work you already know about tomorrow: booked orders, expected receipts and backlog.

A forecast is only needed for what nobody has told us yet. By the evening before, a site knows most
of tomorrow: orders already released, trailers already announced, and whatever today did not finish.
One small CSV carries it, one row per line of work:

    kind       booked   work due that day, more may still come: the forecast only fills the rest
               final    the whole of that flow for that department: replaces the forecast
               backlog  left over from earlier days: added on top
    flow       inbound or outbound (booked and final)
    activity   where the backlog is waiting, e.g. packing. Later steps of the same flow are added too
    department
    sku_class  optional: without it the units are split like the forecast
    units
    tasks      optional: order lines or pallets, for the fixed time per task
    date       optional: default is the day being planned

Do not list the same order as both booked and backlog.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from . import workspace
from .core import Field, Schema, validate

FILE = "known_work.csv"
KINDS = ["booked", "final", "backlog"]
CELL = ["department", "sku_class"]

SCHEMA = Schema(
    "known work",
    [
        Field("kind", allowed=KINDS, description="booked, final or backlog", example="booked"),
        Field("flow", required=False, allowed=["inbound", "outbound"], description="for booked and final", example="outbound"),
        Field("activity", required=False, description="for backlog: where it is waiting", example=""),
        Field("department", description="same names as the task log", example="Furniture"),
        Field("sku_class", required=False, description="empty: split like the forecast", example="large"),
        Field("units", "float", min_value=0, description="units", example="320"),
        Field("tasks", "float", required=False, min_value=0, description="order lines or pallets, if known", example="140"),
        Field("date", "date", required=False, description="default: the day being planned", example=""),
    ],
)


def read(file: str | Path, date: str, flows: dict[str, str]) -> pd.DataFrame:
    """Load and check a known-work file. Unlike history, a bad row is refused, not dropped."""
    raw = pd.read_csv(file)
    raw.columns = [str(c).strip().lower() for c in raw.columns]
    for c in ("kind", "flow"):
        if c in raw.columns:
            raw[c] = raw[c].astype("string").str.strip().str.lower()
    df, rep = validate(raw, SCHEMA)
    problems = [f"{n} rows: {why}" for why, n in rep.dropped.items() if n] + rep.warnings
    missing = [c for c in SCHEMA.required if c not in raw.columns]
    if missing:
        problems = [f"missing columns {missing}"]
    df = df.reindex(columns=[f.name for f in SCHEMA.fields])
    back = df["kind"] == "backlog"
    if df.loc[~back, "flow"].isna().any():
        problems.append("booked and final rows need a flow (inbound or outbound)")
    if (back & ~df["activity"].isin(list(flows))).any():
        problems.append(f"backlog rows need an activity, one of {list(flows)}")
    if problems:
        raise ValueError(f"{Path(file).name} was not used. Fix it first: " + "; ".join(problems))
    df["date"] = df["date"].astype("string").fillna(date)
    pair = df[~back].groupby(["date", "flow", "department"])["kind"].nunique()
    if (pair > 1).any():
        raise ValueError(f"{Path(file).name}: {pair[pair > 1].index[0]} has both booked and final rows; use one of them")
    return df


def for_date(date: str | None) -> pd.DataFrame:
    """Rows of the saved file that apply to this day."""
    p = workspace.path(FILE)
    if date is None or not p.exists():
        return pd.DataFrame(columns=[f.name for f in SCHEMA.fields])
    df = pd.read_csv(p, dtype={"department": str, "sku_class": str})
    return df[df["date"] == date].reset_index(drop=True)


def _split(row, fc: pd.DataFrame, std: pd.DataFrame, flow: str) -> list[tuple[str, float]]:
    """SKU classes and shares for a row: its own class, or the forecast's mix, or the mix in the task log."""
    if isinstance(row.sku_class, str) and row.sku_class:
        return [(row.sku_class, 1.0)]
    mix = fc[fc["department"] == row.department].groupby("sku_class")[f"{flow}_units"].sum()
    if not mix.sum() > 0:
        mix = std[std["department"] == row.department].groupby("sku_class")["units"].sum()
    if not mix.sum() > 0:
        raise ValueError(f"known work: '{row.department}' is not in your history, so say which sku_class its units are")
    return [(c, float(s)) for c, s in (mix / mix.sum()).items() if s > 0]


def apply(fc: pd.DataFrame, known: pd.DataFrame, std: pd.DataFrame,
          flows: dict[str, str]) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """Return the forecast that is left, the certain work by activity, and a line per change."""
    fc = fc.copy()
    flow_cols = [c for c in fc.columns if c.endswith(("_units", "_tasks"))]
    fc[flow_cols] = fc[flow_cols].astype(float)
    shares = std.set_index(["activity"] + CELL).reindex(columns=["units_per_flow_unit", "tasks_per_flow_task"])
    order = list(flows)
    planned = set(std["activity"])
    work, booked = [], []
    for r in known.itertuples(index=False):
        flow = flows[r.activity] if r.kind == "backlog" else r.flow
        steps = [a for a in order if flows[a] == flow and a in planned]
        if r.kind == "backlog":
            steps = [a for a in steps if order.index(a) >= order.index(r.activity)]
        for cls, part in _split(r, fc, std, flow):
            units, tasks = r.units * part, (np.nan if pd.isna(r.tasks) else r.tasks * part)
            if r.kind == "backlog":
                # waiting units are counted at that activity; turn them into units of the flow
                key = (r.activity, r.department, cls)
                u, t = shares.loc[key] if key in shares.index else (np.nan, np.nan)
                units, tasks = units / (u if u > 0 else 1.0), tasks / (t if t > 0 else 1.0)
            else:
                booked.append({"kind": r.kind, "flow": flow, "department": r.department, "sku_class": cls, "units": units})
            work += [{"activity": a, "department": r.department, "sku_class": cls, "units": units, "tasks": tasks,
                      "kind": r.kind} for a in steps]

    notes = []
    b = pd.DataFrame(booked, columns=["kind", "flow"] + CELL + ["units"])
    for (kind, flow, dept), g in b.groupby(["kind", "flow", "department"]):
        cols = [c for c in (f"{flow}_units", f"{flow}_tasks") if c in fc.columns]
        here = fc["department"] == dept
        before = float(fc.loc[here, f"{flow}_units"].sum())
        if kind == "final":
            fc.loc[here, cols] = 0.0
        else:
            have = fc["sku_class"].map(g.groupby("sku_class")["units"].sum()).fillna(0.0)
            was = fc[f"{flow}_units"]
            left = ((was - have).clip(lower=0) / was.where(was > 0)).fillna(0.0)
            fc.loc[here, cols] = fc.loc[here, cols].mul(left[here], axis=0)
        after = float(fc.loc[here, f"{flow}_units"].sum())
        notes.append(f"{dept} {flow}: {g['units'].sum():,.0f} units {kind}, forecast was {before:,.0f}, "
                     f"{after:,.0f} still forecast")
    for (a, dept), g in known[known["kind"] == "backlog"].groupby(["activity", "department"]):
        notes.append(f"{dept}: {g['units'].sum():,.0f} units of backlog waiting at {a}, added on top")
    return fc, pd.DataFrame(work, columns=["activity"] + CELL + ["units", "tasks", "kind"]), notes
