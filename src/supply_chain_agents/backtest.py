"""Backtest: what would our plan have done on days you already ran?

For each day in the window the planner only sees history before that day:
standards are estimated from tasks before the window, and the forecast from
volumes before the day. Three numbers per activity and day:

- planned   people our plan would have rostered the day before
- needed    people the work that actually arrived needed, at standard pace
- actual    people you actually ran (from actual_shifts.csv)

Over-staffing is people above "needed", short-staffing is people below it.
"""

from __future__ import annotations

import math

import pandas as pd

from . import forecast, margin, planner, standards, workspace


def run(window_days: int = 28, assumptions: planner.ShiftAssumptions | None = None,
        policy: margin.MarginPolicy | None = None, write: bool = True, _misses: pd.DataFrame | None = None) -> dict:
    """policy None reads labour_policy.json (default: cover 80% of activity-days)."""
    assumptions = assumptions or planner.ShiftAssumptions()
    policy = policy or margin.load_policy()
    tasks = workspace.load("task_log.csv")
    volumes = workspace.load("volumes.csv")
    actual = workspace.load("actual_shifts.csv")
    flows = workspace.activity_flows()

    days = sorted(set(actual["date"]) & set(volumes["date"]))[-window_days:]
    if not days:
        raise ValueError("actual_shifts.csv and volumes.csv share no dates")
    start = days[0]
    train = tasks[tasks["date"] < start]
    if train.empty:
        raise ValueError(f"no task history before {start} to learn standards from")
    std = standards.estimate_standards(train)
    ph = assumptions.productive_hours
    misses = _misses if _misses is not None else _all_misses(volumes, std, flows, days[-1])

    hist = forecast.History(volumes, workspace.calendar())
    rows = []
    for d in days:
        fc = forecast.forecast(hist, d)
        real = volumes[volumes["date"] == d]
        plan_h = planner.workload(fc, std, flows).groupby("activity")["hours"].sum()
        need_h = planner.workload(real, std, flows).groupby("activity")["hours"].sum()
        act = actual[actual["date"] == d].set_index("activity")["headcount"]
        up = margin.uplifts(misses, d, policy, flows)
        for a in flows:
            if a not in need_h.index and a not in act.index:
                continue
            rows.append({"date": d, "activity": a,
                         "forecast_only": math.ceil(plan_h.get(a, 0) / ph),
                         "uplift": up[a]["uplift"],
                         "planned": math.ceil(round(plan_h.get(a, 0) * up[a]["uplift"] / ph, 6)),
                         "needed": round(need_h.get(a, 0) / ph, 2),
                         "actual": int(act.get(a, 0))})
    df = pd.DataFrame(rows)
    for who in ["planned", "actual"]:
        gap = df[who] - df["needed"]
        df[f"{who}_over"] = gap.clip(lower=0).round(2)
        df[f"{who}_short"] = (-gap).clip(lower=0).round(2)
    if write:
        workspace.save(df, "backtest.csv")

    by_act = df.groupby("activity")[["planned_over", "planned_short", "actual_over", "actual_short"]].sum().round(1)
    tot = by_act.sum().round(1)
    short_days = lambda who: int((df.groupby("date")[f"{who}_short"].sum() >= 1).sum())  # noqa: E731
    summary = {
        "days": len(days), "from": days[0], "to": days[-1],
        "standards_learned_from_tasks_before": start,
        "actual_over_person_days": float(tot["actual_over"]),
        "actual_short_person_days": float(tot["actual_short"]),
        "plan_over_person_days": float(tot["planned_over"]),
        "plan_short_person_days": float(tot["planned_short"]),
        "days_actual_was_short": short_days("actual"),
        "days_plan_was_short": short_days("planned"),
        "target_coverage": policy.target_coverage,
        "plan_activity_days_covered_pct": round(100 * float((df["planned"] >= df["needed"]).mean()), 1),
        "actual_activity_days_covered_pct": round(100 * float((df["actual"] >= df["needed"]).mean()), 1),
    }
    summary["by_activity"] = by_act.reset_index().to_dict("records")
    summary["report_markdown"] = report(summary, ph)
    if write:
        (workspace.home() / "backtest_report.md").write_text(summary["report_markdown"])
    return summary


def _all_misses(volumes: pd.DataFrame, std: pd.DataFrame, flows: dict, last: str, lookback: int = 120) -> pd.DataFrame:
    dates = sorted(d for d in volumes["date"].unique() if d <= last)[1:][-lookback:]
    return margin.forecast_misses(volumes, std, flows, dates)


COVERAGE_GRID = [None, 0.5, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95]


def sweep(window_days: int = 28, grid: list[float | None] | None = None,
          assumptions: planner.ShiftAssumptions | None = None) -> dict:
    """Run the backtest at several safety margins and show the over vs short trade-off."""
    grid = grid or COVERAGE_GRID
    assumptions = assumptions or planner.ShiftAssumptions()
    tasks, volumes = workspace.load("task_log.csv"), workspace.load("volumes.csv")
    actual = workspace.load("actual_shifts.csv")
    days = sorted(set(actual["date"]) & set(volumes["date"]))[-window_days:]
    std = standards.estimate_standards(tasks[tasks["date"] < days[0]])
    flows = workspace.activity_flows()
    misses = _all_misses(volumes, std, flows, days[-1])
    rows, base = [], None
    for q in grid:
        s = run(window_days, assumptions, margin.MarginPolicy(target_coverage=q), write=False, _misses=misses)
        base = base or s
        rows.append({"target_coverage": "none" if q is None else q,
                     "over_person_days": s["plan_over_person_days"],
                     "short_person_days": s["plan_short_person_days"],
                     "days_short": s["days_plan_was_short"],
                     "activity_days_covered_pct": s["plan_activity_days_covered_pct"]})
    ran = {"target_coverage": "shifts you ran", "over_person_days": base["actual_over_person_days"],
           "short_person_days": base["actual_short_person_days"], "days_short": base["days_actual_was_short"],
           "activity_days_covered_pct": base["actual_activity_days_covered_pct"]}
    table = pd.DataFrame(rows + [ran])
    workspace.save(table, "margin_sweep.csv")
    md = sweep_report(table, base)
    (workspace.home() / "margin_sweep.md").write_text(md)
    return {"window": [base["from"], base["to"]], "days": base["days"],
            "rows": table.to_dict("records"), "report_markdown": md}


def sweep_report(t: pd.DataFrame, base: dict) -> str:
    lines = [f"# Safety margin trade-off, {base['from']} to {base['to']} ({base['days']} days)", "",
             "Each row is the same backtest with a different target share of activity-days covered. "
             "Higher targets add people on top of the forecast, so short days fall and surplus rises.", "",
             "| target coverage | over-staffed (person-days) | short-staffed (person-days) | days short | activity-days covered |",
             "|---|---:|---:|---:|---:|"]
    for r in t.itertuples():
        lines.append(f"| {r.target_coverage} | {r.over_person_days} | {r.short_person_days} | "
                     f"{r.days_short} | {r.activity_days_covered_pct}% |")
    lines += ["", "How to choose: if a short person-day costs N times a surplus one, pick a target "
              "near N / (N + 1). Set it with `sca margin set --coverage 0.8` or "
              "`--short-cost 3 --over-cost 1`."]
    return "\n".join(lines)


def report(s: dict, productive_hours: float) -> str:
    lines = [
        f"# Backtest {s['from']} to {s['to']} ({s['days']} days)", "",
        "| | over-staffed (person-days) | short-staffed (person-days) | days short |",
        "|---|---:|---:|---:|",
        f"| shifts you ran | {s['actual_over_person_days']} | {s['actual_short_person_days']} | {s['days_actual_was_short']} |",
        f"| this planner (cover {s['target_coverage'] or 'none'}) | {s['plan_over_person_days']} | {s['plan_short_person_days']} | {s['days_plan_was_short']} |",
        "", "By activity:", "",
        "| activity | ran: over | ran: short | plan: over | plan: short |", "|---|---:|---:|---:|---:|",
    ]
    for r in s["by_activity"]:
        lines.append(f"| {r['activity']} | {r['actual_over']} | {r['actual_short']} | {r['planned_over']} | {r['planned_short']} |")
    hours_saved = (s["actual_over_person_days"] - s["plan_over_person_days"]) * productive_hours
    lines += ["",
              f"\"Needed\" is the work that actually arrived at the standards learned before {s['standards_learned_from_tasks_before']}, "
              f"divided by {productive_hours:.2f} productive hours per person. The plan only used data from before each day.",
              "",
              f"Difference in over-staffing: about {hours_saved:,.0f} productive hours over the window "
              "(positive means the planner would have rostered fewer surplus hours).",
              "",
              "Read this with a supervisor: if 'needed' looks wrong for an activity, the standard for it "
              "probably needs checking before the plan is trusted."]
    return "\n".join(lines)
