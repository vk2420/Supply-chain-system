"""Backtest: what would our plan have done on days you already ran?

For each day in the window the planner only sees history before that day:
standards are estimated from tasks before the window, and the forecast from
volumes before the day. Headcounts per activity and day:

- planned   people our plan would have rostered the day before
- rule      what a manager would do without us: the average volume of the last four
            same weekdays, one units-per-hour rate per activity, and the same safety margin
- known     the same plan if the day's outbound orders had been known the evening before
            (only when the task log holds every task, see `needed`)
- actual    people you actually ran (from actual_shifts.csv, if you have it)
- needed    what the day turned out to need. When the task log holds every task, that is
            the time really logged, so the standards are on trial too. When it holds
            only a sample, it is the real units at our standard pace

Over-staffing is people above "needed", short-staffing is people below it.
"""

from __future__ import annotations

import math

import pandas as pd

from . import forecast, margin, planner, standards, worklog, workspace

MIN_HISTORY = 28  # days before the first tested day, when there are no shifts to say where to start


def _window(volumes: pd.DataFrame, window_days: int) -> tuple[list[str], pd.DataFrame | None]:
    """The days to test, and the shifts that were run if we have them."""
    if workspace.path("actual_shifts.csv").exists():
        actual = workspace.load("actual_shifts.csv")
        days = sorted(set(actual["date"]) & set(volumes["date"]))[-window_days:]
        if not days:
            raise ValueError("actual_shifts.csv and volumes.csv share no dates")
        return days, actual
    days = sorted(volumes["date"].unique())
    if len(days) < MIN_HISTORY + 7:
        raise ValueError(f"volumes.csv has {len(days)} days; a backtest without actual_shifts.csv needs {MIN_HISTORY + 7} or more")
    return days[MIN_HISTORY:][-window_days:], None


def _learn(tasks: pd.DataFrame, volumes: pd.DataFrame, flows: dict, start: str) -> tuple[pd.DataFrame, pd.Series | None]:
    """Standards from before the window, and logged hours if the log holds every task."""
    train = tasks[tasks["date"] < start]
    if train.empty:
        raise ValueError(f"no task history before {start} to learn standards from")
    full = worklog.is_complete(tasks, volumes, flows)
    return (standards.estimate_standards(train, flows=flows if full else None),
            worklog.hours(tasks) if full else None)


def _needed(volumes: pd.DataFrame, std: pd.DataFrame, flows: dict, logged: pd.Series | None, dates: list[str]) -> pd.Series:
    if logged is not None:
        return logged
    return pd.concat({d: planner.workload(volumes[volumes["date"] == d], std, flows).groupby("activity")["hours"].sum()
                      for d in dates})


def simple_rule(tasks: pd.DataFrame, volumes: pd.DataFrame, flows: dict, start: str, full: bool) -> pd.DataFrame:
    """Hours by (date, activity) from the last four same weekdays and one rate per activity learned before `start`."""
    daily = volumes.groupby("date")[["inbound_units", "outbound_units"]].sum()
    daily.index = pd.to_datetime(daily.index)
    daily = daily.asfreq("D", fill_value=0)
    usual = daily.groupby(daily.index.day_of_week).transform(lambda x: x.shift(1).rolling(4, min_periods=1).mean())
    old = tasks[tasks["date"] < start]
    minutes = old.groupby("activity")["minutes"].sum()
    if full:  # hours per unit of the flow, so an activity that touches few of the units is not overstated
        units = pd.Series({a: daily.loc[daily.index < pd.Timestamp(start), f"{f}_units"].sum() for a, f in flows.items()})
    else:
        units = old.groupby("activity")["units"].sum()
    out = pd.DataFrame({a: usual[f"{f}_units"] * minutes.get(a, 0.0) / max(float(units.get(a, 0)), 1.0) / 60 for a, f in flows.items()})
    out.index = out.index.date.astype(str)
    return out.dropna(how="all")


def run(window_days: int = 28, assumptions: planner.ShiftAssumptions | None = None,
        policy: margin.MarginPolicy | None = None, write: bool = True, _misses: pd.DataFrame | None = None) -> dict:
    """policy None reads labour_policy.json (default: cover 80% of activity-days)."""
    assumptions = assumptions or planner.ShiftAssumptions()
    policy = policy or margin.load_policy()
    tasks, volumes = workspace.load("task_log.csv"), workspace.load("volumes.csv")
    flows = workspace.activity_flows()
    days, actual = _window(volumes, window_days)
    start = days[0]
    std, logged = _learn(tasks, volumes, flows, start)
    ph = assumptions.productive_hours
    misses = _misses if _misses is not None else _all_misses(volumes, std, flows, days[-1], logged)

    past = [d for d in sorted(volumes["date"].unique()) if d <= days[-1]][-(window_days + policy.lookback_days + 7):]
    need = _needed(volumes, std, flows, logged, past)
    rule = simple_rule(tasks, volumes, flows, start, logged is not None)
    r = rule.stack().rename("rule").to_frame().join(need.rename("need").rename_axis([None, None]))
    r = r[(r["rule"] > 0) & r["need"].notna()].rename_axis(["date", "activity"]).reset_index()
    rule_misses = r.assign(ratio=r["need"] / r["rule"])[["date", "activity", "ratio"]]

    outbound = [a for a, f in flows.items() if f == "outbound"]
    known_misses = margin.standard_misses(volumes, std, flows, past, logged)
    hist = forecast.History(volumes, workspace.calendar())
    rows = []
    for d in days:
        plan_h = planner.workload(forecast.forecast(hist, d), std, flows).groupby("activity")["hours"].sum()
        need_h = need.get(d, pd.Series(dtype=float))
        act = actual[actual["date"] == d].set_index("activity")["headcount"] if actual is not None else {}
        up = margin.uplifts(misses, d, policy, flows)
        rule_up = margin.uplifts(rule_misses, d, policy, flows)
        if logged is not None:
            real_h = planner.workload(volumes[volumes["date"] == d], std, flows).groupby("activity")["hours"].sum()
            known_up = margin.uplifts(known_misses, d, policy, flows)
        for a in flows:
            if a not in need_h.index and a not in act:
                continue
            rows.append({"date": d, "activity": a,
                         "forecast_only": math.ceil(plan_h.get(a, 0) / ph),
                         "uplift": up[a]["uplift"],
                         "planned": math.ceil(round(plan_h.get(a, 0) * up[a]["uplift"] / ph, 6)),
                         "rule": math.ceil(round(float(rule.at[d, a]) * rule_up[a]["uplift"] / ph, 6)) if d in rule.index else 0,
                         **({"known": math.ceil(round(real_h.get(a, 0) * known_up[a]["uplift"] / ph, 6)) if a in outbound
                             else math.ceil(round(plan_h.get(a, 0) * up[a]["uplift"] / ph, 6))} if logged is not None else {}),
                         "needed": round(need_h.get(a, 0) / ph, 2),
                         **({"actual": int(act.get(a, 0))} if actual is not None else {})})
    df = pd.DataFrame(rows)
    who = {"plan": "planned", "rule": "rule"} | ({"known": "known"} if logged is not None else {}) | ({"actual": "actual"} if actual is not None else {})
    for col in who.values():
        gap = df[col] - df["needed"]
        df[f"{col}_over"] = gap.clip(lower=0).round(2)
        df[f"{col}_short"] = (-gap).clip(lower=0).round(2)
    if write:
        workspace.save(df, "backtest.csv")

    by_act = df.groupby("activity")[[f"{c}_{x}" for c in who.values() for x in ("over", "short")]].sum().round(1)
    tot = by_act.sum().round(1)
    summary = {"days": len(days), "from": days[0], "to": days[-1], "standards_learned_from_tasks_before": start,
               "needed_is": "logged time" if logged is not None else "real units at standard pace",
               "target_coverage": policy.target_coverage}
    for name in ("actual", "rule", "plan", "known"):
        c = who.get(name)
        summary[f"{name}_over_person_days"] = float(tot[f"{c}_over"]) if c else None
        summary[f"{name}_short_person_days"] = float(tot[f"{c}_short"]) if c else None
        summary[f"days_{name}_was_short"] = int((df.groupby("date")[f"{c}_short"].sum() >= 1).sum()) if c else None
        summary[f"{name}_activity_days_covered_pct"] = round(100 * float((df[c] >= df["needed"]).mean()), 1) if c else None
    summary["by_activity"] = by_act.reset_index().to_dict("records")
    summary["warning"] = worklog.low_time_warning(tasks, ph) if logged is not None else None
    summary["report_markdown"] = report(summary, ph)
    if write:
        (workspace.home() / "backtest_report.md").write_text(summary["report_markdown"])
    return summary


def _all_misses(volumes: pd.DataFrame, std: pd.DataFrame, flows: dict, last: str, logged: pd.Series | None = None,
                lookback: int = 120) -> pd.DataFrame:
    dates = sorted(d for d in volumes["date"].unique() if d <= last)[1:][-lookback:]
    return margin.forecast_misses(volumes, std, flows, dates, logged)


COVERAGE_GRID = [None, 0.5, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95]


def sweep(window_days: int = 28, grid: list[float | None] | None = None,
          assumptions: planner.ShiftAssumptions | None = None) -> dict:
    """Run the backtest at several safety margins and show the over vs short trade-off."""
    grid = grid or COVERAGE_GRID
    assumptions = assumptions or planner.ShiftAssumptions()
    tasks, volumes = workspace.load("task_log.csv"), workspace.load("volumes.csv")
    flows = workspace.activity_flows()
    days, actual = _window(volumes, window_days)
    std, logged = _learn(tasks, volumes, flows, days[0])
    misses = _all_misses(volumes, std, flows, days[-1], logged)
    rows, base = [], None
    for q in grid:
        s = run(window_days, assumptions, margin.MarginPolicy(target_coverage=q), write=False, _misses=misses)
        base = base or s
        rows.append({"target_coverage": "none" if q is None else q,
                     "over_person_days": s["plan_over_person_days"],
                     "short_person_days": s["plan_short_person_days"],
                     "days_short": s["days_plan_was_short"],
                     "activity_days_covered_pct": s["plan_activity_days_covered_pct"]})
    ran = [{"target_coverage": "shifts you ran", "over_person_days": base["actual_over_person_days"],
           "short_person_days": base["actual_short_person_days"], "days_short": base["days_actual_was_short"],
           "activity_days_covered_pct": base["actual_activity_days_covered_pct"]}] if actual is not None else []
    table = pd.DataFrame(rows + ran)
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
    cover = "no margin" if s["target_coverage"] is None else f"cover {s['target_coverage']:.0%}"
    names = {"actual": "shifts you ran", "rule": f"simple rule: last 4 same weekdays, one rate ({cover})",
             "plan": f"this planner ({cover})",
             "known": "this planner, had tomorrow's outbound orders been passed with `--known`"}
    names = {k: v for k, v in names.items() if s[f"{k}_over_person_days"] is not None}
    col = {"actual": "actual", "rule": "rule", "plan": "planned", "known": "known"}
    lines = [f"# Backtest {s['from']} to {s['to']} ({s['days']} days)", "",
             "| | over-staffed (person-days) | short-staffed (person-days) | days short |", "|---|---:|---:|---:|"]
    lines += [f"| {v} | {s[f'{k}_over_person_days']} | {s[f'{k}_short_person_days']} | {s[f'days_{k}_was_short']} |"
              for k, v in names.items()]
    short = {"actual": "ran", "rule": "rule", "plan": "plan", "known": "known"}
    lines += ["", "By activity:", "",
              "| activity | " + " | ".join(f"{short[k]}: over | {short[k]}: short" for k in names) + " |",
              "|---|" + "---:|" * (2 * len(names))]
    lines += [f"| {r['activity']} | " + " | ".join(f"{r[f'{col[k]}_over']} | {r[f'{col[k]}_short']}" for k in names) + " |"
              for r in s["by_activity"]]
    if s["needed_is"] == "logged time":
        needed = (f"\"Needed\" is the time your task log shows for that day, divided by {productive_hours:.2f} productive hours "
                  "per person. It does not depend on our standards.")
    else:
        needed = (f"\"Needed\" is the work that actually arrived at the standards learned before "
                  f"{s['standards_learned_from_tasks_before']}, divided by {productive_hours:.2f} productive hours per person, "
                  "because the task log holds only part of the volume. The simple rule is therefore judged by our own standards.")
    if s.get("warning"):
        lines += ["", f"**Careful:** {s['warning']}."]
    lines += ["", needed + " The plan and the rule only used data from before each day.", "",
              "Read this with a supervisor: if 'needed' looks wrong for an activity, its standard or its scans "
              "need checking before the plan is trusted."]
    return "\n".join(lines)
