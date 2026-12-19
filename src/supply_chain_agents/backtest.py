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

from . import forecast, planner, standards, workspace


def run(window_days: int = 28, assumptions: planner.ShiftAssumptions | None = None) -> dict:
    assumptions = assumptions or planner.ShiftAssumptions()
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

    rows = []
    for d in days:
        fc = forecast.forecast(volumes, d)
        real = volumes[volumes["date"] == d]
        plan_h = planner.workload(fc, std, flows).groupby("activity")["hours"].sum()
        need_h = planner.workload(real, std, flows).groupby("activity")["hours"].sum()
        act = actual[actual["date"] == d].set_index("activity")["headcount"]
        for a in flows:
            if a not in need_h.index and a not in act.index:
                continue
            rows.append({"date": d, "activity": a,
                         "planned": math.ceil(plan_h.get(a, 0) / ph),
                         "needed": round(need_h.get(a, 0) / ph, 2),
                         "actual": int(act.get(a, 0))})
    df = pd.DataFrame(rows)
    for who in ["planned", "actual"]:
        gap = df[who] - df["needed"]
        df[f"{who}_over"] = gap.clip(lower=0).round(2)
        df[f"{who}_short"] = (-gap).clip(lower=0).round(2)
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
    }
    summary["by_activity"] = by_act.reset_index().to_dict("records")
    summary["report_markdown"] = report(summary, ph)
    (workspace.home() / "backtest_report.md").write_text(summary["report_markdown"])
    return summary


def report(s: dict, productive_hours: float) -> str:
    lines = [
        f"# Backtest {s['from']} to {s['to']} ({s['days']} days)", "",
        "| | over-staffed (person-days) | short-staffed (person-days) | days short |",
        "|---|---:|---:|---:|",
        f"| shifts you ran | {s['actual_over_person_days']} | {s['actual_short_person_days']} | {s['days_actual_was_short']} |",
        f"| this planner | {s['plan_over_person_days']} | {s['plan_short_person_days']} | {s['days_plan_was_short']} |",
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
