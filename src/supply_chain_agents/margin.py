"""Safety margin for the labour plan: plan for a chosen share of days covered.

A forecast is a middle guess. Plan exactly to it and roughly half the days the
work that arrives is more than planned, so the floor runs short. The fix used
in inventory (safety stock) works for people too:

1. Walk forward over recent days. For each day, compare the hours the work
   really needed with the hours the forecast promised, per activity. That
   ratio is the forecast's miss on that day (1.10 = 10% more work than planned).
2. Pick the ratio at the quantile you want covered. With a target of 0.8 the
   plan is lifted by the miss that 80% of past days stayed under.
3. Multiply the forecast hours by that ratio before rostering.

So "target_coverage" is the one knob: the share of activity-days the plan
should cover. If you know what a short day and a surplus person cost, the
best target is short / (short + over) (the newsvendor critical ratio): if a
short person-day costs 3x a surplus one, cover 75% of days.

Only days before the planned day are used, so the margin never peeks ahead.
Days listed in ``one_off_days`` (a storm, a system outage, a one-time
customer push) are left out, so a single freak day does not inflate the
margin for the next two months.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from . import forecast, planner, workspace

POLICY_FILE = "labour_policy.json"


@dataclass
class MarginPolicy:
    target_coverage: float | None = 0.8  # None = plan straight to the forecast
    lookback_days: int = 56               # how many recent days of forecast misses to learn from
    min_days: int = 14                    # fewer misses than this: pool all activities together
    one_off_days: list[str] = field(default_factory=list)  # storms, outages: misses to forget

    @classmethod
    def from_costs(cls, short_cost: float, over_cost: float, **kw) -> "MarginPolicy":
        return cls(target_coverage=round(short_cost / (short_cost + over_cost), 4), **kw)


def load_policy() -> MarginPolicy:
    p = workspace.path(POLICY_FILE)
    if not p.exists():
        return MarginPolicy()
    raw = json.loads(p.read_text())
    if "short_cost" in raw and "over_cost" in raw and "target_coverage" not in raw:
        return MarginPolicy.from_costs(raw["short_cost"], raw["over_cost"])
    return MarginPolicy(**{k: v for k, v in raw.items() if k in MarginPolicy.__dataclass_fields__})


def save_policy(policy: MarginPolicy) -> str:
    workspace.home().mkdir(parents=True, exist_ok=True)
    p = workspace.path(POLICY_FILE)
    p.write_text(json.dumps(asdict(policy), indent=2))
    return str(p)


def forecast_misses(volumes: pd.DataFrame, std: pd.DataFrame, flows: dict[str, str],
                    dates: list[str], logged: pd.Series | None = None) -> pd.DataFrame:
    """needed hours / forecast hours per activity for each date, forecasting only from earlier days.

    logged: hours really worked by (date, activity), when the task log holds every task. Then the miss
    includes the standards being off, not only the volume. Without it, needed = real units at standard pace."""
    h = forecast.History(volumes, workspace.calendar())
    rows = []
    for d in dates:
        if any(s["date"] == d for s in h.suspects(h.position(d) + 1)):
            continue  # a likely typing error is not a forecast miss
        try:
            fc = forecast.forecast(h, d)
        except ValueError:
            continue
        real = volumes[volumes["date"] == d]
        if real.empty:
            continue
        plan_h = planner.workload(fc, std, flows).groupby("activity")["hours"].sum()
        need_h = (planner.workload(real, std, flows).groupby("activity")["hours"].sum() if logged is None
                  else logged.get(d, pd.Series(dtype=float)))
        for a in flows:
            if plan_h.get(a, 0) > 0:
                rows.append({"date": d, "activity": a, "ratio": need_h.get(a, 0) / plan_h[a]})
    return pd.DataFrame(rows, columns=["date", "activity", "ratio"])


def standard_misses(volumes: pd.DataFrame, std: pd.DataFrame, flows: dict[str, str], dates: list[str],
                    logged: pd.Series | None) -> pd.DataFrame:
    """logged hours / standard hours for the real volume: what still goes wrong when the work is known.

    Empty without a complete task log, because then nothing measures how far the standards are off."""
    rows = []
    for d in dates if logged is not None else []:
        plan_h = planner.workload(volumes[volumes["date"] == d], std, flows).groupby("activity")["hours"].sum()
        need_h = logged.get(d, pd.Series(dtype=float))
        rows += [{"date": d, "activity": a, "ratio": need_h.get(a, 0) / h} for a, h in plan_h.items() if h > 0]
    return pd.DataFrame(rows, columns=["date", "activity", "ratio"])


def uplifts(misses: pd.DataFrame, before: str, policy: MarginPolicy, activities) -> dict[str, dict]:
    """Uplift per activity from misses strictly before `before`, with how it was made."""
    if policy.target_coverage is None:
        return {a: {"uplift": 1.0, "days": 0, "basis": "no margin"} for a in activities}
    m = misses[(misses["date"] < before) & ~misses["date"].isin(policy.one_off_days)]
    recent = sorted(m["date"].unique())[-policy.lookback_days:]
    m = m[m["date"].isin(recent)]
    q = policy.target_coverage
    out = {}
    pooled = m["ratio"].to_numpy()
    for a in activities:
        r = m.loc[m["activity"] == a, "ratio"].to_numpy()
        if len(r) >= policy.min_days:
            out[a] = {"uplift": float(np.quantile(r, q)), "days": int(len(r)), "basis": "own misses"}
        elif len(pooled) >= policy.min_days:
            out[a] = {"uplift": float(np.quantile(pooled, q)), "days": int(len(pooled)),
                      "basis": "pooled across activities (few days of its own)"}
        else:
            out[a] = {"uplift": 1.0, "days": int(len(r)), "basis": "too little history, no margin"}
        out[a]["uplift"] = round(out[a]["uplift"], 4)
    return out


def for_day(date: str, std: pd.DataFrame, policy: MarginPolicy | None = None,
            volumes: pd.DataFrame | None = None, flows: dict[str, str] | None = None,
            logged: pd.Series | None = None) -> dict[str, dict]:
    """Uplifts to apply to the plan for `date`, learned from the days just before it."""
    policy = policy or load_policy()
    flows = flows or workspace.activity_flows()
    if policy.target_coverage is None:
        return uplifts(pd.DataFrame(columns=["date", "activity", "ratio"]), date, policy, flows)
    volumes = volumes if volumes is not None else workspace.load("volumes.csv")
    past = sorted(d for d in volumes["date"].unique() if d < date)[-policy.lookback_days:]
    return uplifts(forecast_misses(volumes, std, flows, past, logged), date, policy, flows)
