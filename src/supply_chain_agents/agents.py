"""The agents.

Each agent owns one job and hands every calculation to a deterministic engine
(standards, forecast, planner, floor). They return numbers plus a short
explanation. When a language model is connected through the MCP server, it
calls these agents as tools and explains their output; it never produces a
headcount on its own.

    Coordinator
      |-- DataAgent        checks the input files and flags gaps
      |-- StandardsAgent   minutes per unit by activity, department, SKU class
      |-- VolumeAgent      forecast units for the day
      |-- WorkforceAgent   core headcount per department, cross-training, rest days
      |-- PlanningAgent    workload hours and who goes where (CP-SAT), across
      |                    departments when the roster has home departments
      |-- FloorAgent       hourly check against the cut-offs and suggested moves
      |-- ExceptionsAgent  re-plans for absences or surprise volume
      |-- ImportAgent      turns a WMS task export into the files above
      `-- BacktestAgent    compares the plan with shifts you actually ran
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from . import (backtest, calendars, floor, forecast, importer, known_work, margin, planner, shift_day, standards, standards_test,
               workforce, worklog, workspace)


@dataclass
class AgentResult:
    agent: str
    summary: str
    data: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"agent": self.agent, "summary": self.summary, "warnings": self.warnings, "data": self.data}


def _records(df: pd.DataFrame) -> list[dict]:
    return df.to_dict("records")


class DataAgent:
    name = "data"

    def run(self) -> AgentResult:
        warnings, info = [], {}
        for fname, cols in workspace.REQUIRED.items():
            try:
                df = workspace.load(fname)
            except FileNotFoundError as e:
                warnings.append(str(e))
                continue
            missing = [c for c in cols if c not in df.columns]
            if missing:
                warnings.append(f"{fname} is missing columns: {missing}")
            info[fname] = {"rows": int(len(df))}
            if fname == "task_log.csv" and not missing:
                bad = int(((df["units"] <= 0) | (df["minutes"] <= 0)).sum())
                if bad:
                    warnings.append(f"{bad} task rows have zero or negative units/minutes and will be ignored")
                unknown = sorted(set(df["activity"]) - set(workspace.activity_flows()))
                if unknown:
                    warnings.append(f"Unknown activities in task log: {unknown}")
                info[fname]["date_range"] = [str(df["date"].min()), str(df["date"].max())]
            if fname == "volumes.csv" and not missing:
                info[fname]["date_range"] = [str(df["date"].min()), str(df["date"].max())]
                if len(df):
                    suspects = forecast.History(df, workspace.calendar()).suspects()
                    info[fname]["suspect_days"] = suspects
                    warnings += forecast.suspect_messages(suspects)
                    quiet = calendars.quiet_days(df, workspace.calendar())
                    info[fname]["quiet_days_without_a_name"] = quiet
                    if len(quiet) >= 5:
                        warnings.append(f"{len(quiet)} days in the last year had under {calendars.QUIET:.0%} of the usual volume "
                                        f"and no name in calendar.csv (latest {quiet[-1]['date']}). If they are holidays, "
                                        "`sca calendar --country XX` names them and the forecast learns from them")
        ok = not warnings
        return AgentResult(self.name, "All input files look usable." if ok else
                           f"{len(warnings)} issue(s) found in the input files.", info, warnings)


def learn_standards() -> pd.DataFrame:
    tasks, flows = workspace.load("task_log.csv"), workspace.activity_flows()
    full = workspace.path("volumes.csv").exists() and worklog.is_complete(tasks, workspace.load("volumes.csv"), flows)
    return standards.estimate_standards(tasks, flows=flows if full else None)


class StandardsAgent:
    name = "standards"

    def test(self, holdout_days: int = 28) -> AgentResult:
        """Do these standards beat a plain average on days they have not seen?"""
        r = standards_test.run(holdout_days)
        return AgentResult(self.name, r["verdict"], r)

    def run(self) -> AgentResult:
        std = learn_standards()
        workspace.save(std, "standards.csv")
        pooled = std[std["source"] != "own data"]
        data = {"cells": int(len(std)), "pooling_k": float(std["k"].iloc[0]),
                "pooled_cells": _records(pooled[["activity", "department", "sku_class", "tasks", "min_per_unit"]])}
        if workspace.path("hidden_true_standards.csv").exists():
            data["grade_vs_hidden_truth"] = standards.grade(std, workspace.load("hidden_true_standards.csv"))
        return AgentResult(self.name, f"Estimated {len(std)} standards; {len(pooled)} borrow strength "
                           "from other departments because they have few tasks.", data)


class VolumeAgent:
    name = "volume"

    def run(self, date: str) -> AgentResult:
        vol = workspace.load("volumes.csv")
        cal = workspace.calendar()
        fc = forecast.forecast(vol, date, calendar=cal)
        workspace.save(fc, "forecast.csv")
        totals = fc.groupby("department")[["inbound_units", "outbound_units"]].sum()
        return AgentResult(self.name, f"Forecast for {date}: {int(fc['inbound_units'].sum())} units in, "
                           f"{int(fc['outbound_units'].sum())} units out.",
                           {"by_department": totals.reset_index().to_dict("records"),
                            "closed": fc.attrs["closed"],
                            "backtest_last_21_days": forecast.backtest(vol, calendar=cal)}, fc.attrs["notes"])


def logged_hours(flows: dict[str, str]) -> pd.Series | None:
    """Hours really worked per day and activity, when the task log holds every task."""
    if not (workspace.path("task_log.csv").exists() and workspace.path("volumes.csv").exists()):
        return None
    tasks = workspace.load("task_log.csv")
    return worklog.hours(tasks) if worklog.is_complete(tasks, workspace.load("volumes.csv"), flows) else None


class PlanningAgent:
    name = "planning"

    def run(self, absent: list[str] | None = None, fc: pd.DataFrame | None = None,
            assumptions: planner.ShiftAssumptions | None = None) -> AgentResult:
        fc = fc if fc is not None else workspace.load("forecast.csv")
        std = workspace.load("standards.csv")
        roster = workspace.load("roster.csv")
        flows = workspace.activity_flows()
        policy = margin.load_policy()
        date = str(fc["date"].iloc[0]) if "date" in fc.columns and len(fc) else None
        fc, known, notes = known_work.apply(fc, known_work.for_date(date), std, flows)
        if not fc[["inbound_units", "outbound_units"]].to_numpy().any() and known.empty:
            return self._closed(roster, flows, policy, absent, assumptions or planner.ShiftAssumptions())
        margins = (margin.for_day(date, std, policy, flows=flows, logged=logged_hours(flows)) if date
                   else margin.uplifts(pd.DataFrame(columns=["date", "activity", "ratio"]), "", margin.MarginPolicy(None), flows))
        uplift = {k: v["uplift"] for k, v in margins.items()}
        if len(known):
            # the volume is certain, the pace is not: known work gets the margin the standards themselves need
            volumes = workspace.load("volumes.csv")
            past = sorted(d for d in volumes["date"].unique() if d < date)[-policy.lookback_days:]
            own = margin.uplifts(margin.standard_misses(volumes, std, flows, past, logged_hours(flows)), date, policy, flows)
            known["uplift"] = known["activity"].map(lambda a: own[a]["uplift"])
        setup, shift_notes = self._shifts(roster)
        if "home_department" in roster.columns:
            plan = workforce.deploy_day(fc, std, roster, assumptions, workforce.load_policy(), absent, flows,
                                        uplift=uplift, known=known, setup=setup)
        else:
            plan = planner.plan_day(fc, std, roster, assumptions, absent, flows, uplift=uplift, known=known)
        s, a = plan["summary"], plan["assignments"]
        workspace.save(s, "plan_summary.csv")
        workspace.save(a, "plan_assignments.csv")
        workspace.save(plan["workload"], "plan_workload.csv")
        why = "would miss a cut-off or not be done" if setup else "not covered"
        warnings = [f"{r.activity}: {r.shortfall_hours} standard hours {why}"
                    for r in s.itertuples() if r.shortfall_hours > 0]
        unknown = sorted(set(absent or []) - set(roster["worker_id"].astype(str)))
        if unknown:
            warnings.append(f"absent ids not in the roster, so nobody was taken off for them: {', '.join(unknown[:10])}"
                            + (", ..." if len(unknown) > 10 else ""))
        text = (f"{int(s['headcount'].sum())} people planned for {s['workload_hours'].sum():.1f} standard hours "
                f"({len(s.attrs['spare_workers'])} spare, {len(s.attrs['absent'])} absent).")
        data = {"summary": _records(s), "spare_workers": s.attrs["spare_workers"],
             "absent": len(s.attrs["absent"]), "known_work": notes,
             "safety_margin": {"target_coverage": policy.target_coverage,
                               "lookback_days": policy.lookback_days, "by_activity": margins,
                               "how": "forecast hours x uplift; uplift = the forecast miss that "
                                      "target_coverage of recent days stayed under"},
             "solver_status": s.attrs["solver_status"],
             "productive_hours_per_person": plan["assumptions"].productive_hours}
        data["shift_notes"] = shift_notes
        if plan.get("by_shift") is not None:
            data["by_shift"] = _records(plan["by_shift"])
            data["flex_shifts"] = [f | {"from": floor.clock(f["from"]), "to": floor.clock(f["to"])} for f in plan["flex_shifts"]]
        if "by_department" in plan:
            workspace.save(plan["by_department"], "plan_by_department.csv")
            data.update({"by_department": _records(plan["by_department"]), "moves": _records(plan["moves"]),
                         "core_coverage_pct": plan["core_coverage_pct"], "flex_people": plan["flex_people"]})
            ot = float(s["overtime_hours"].sum())
            text += (f" Core coverage {plan['core_coverage_pct']}%: {len(plan['moves'])} people work outside "
                     f"their home department, {ot:.1f} overtime hours, {plan['flex_people']} flex people.")
        return AgentResult(self.name, text, data, warnings)

    @staticmethod
    def _shifts(roster: pd.DataFrame) -> tuple[floor.Setup | None, list[str]]:
        """Shifts and cut-offs for the plan, or why they are not used."""
        if not workspace.path(floor.SETUP_FILE).exists():
            return None, (["Shifts and truck cut-offs are not in this plan. `sca shift setup` adds them."]
                          if "shift" in roster.columns and roster["shift"].nunique() > 1 else [])
        setup = floor.Setup.load()
        if "shift" not in roster.columns or "home_department" not in roster.columns:
            return None, [f"{floor.SETUP_FILE} is not used in this plan: the roster needs the columns shift and home_department."]
        unknown = sorted(set(roster["shift"].astype(str)) - set(setup.shifts))
        if unknown:
            raise ValueError(f"the roster uses shifts {unknown} that are not in {floor.SETUP_FILE} ({', '.join(setup.shifts)})")
        cut = ", ".join(f"{c['name']} {floor.clock(c['time'])}" for c in setup.cutoffs)
        return setup, [f"People are placed so that each step can make its cut-off ({cut})."
                       + (f" These are example times: put yours in {floor.SETUP_FILE}." if setup.example else "")]

    def _closed(self, roster, flows, policy, absent, assumptions) -> AgentResult:
        """No work forecast: nobody is rostered, and yesterday's plan files are not left behind."""
        s = pd.DataFrame([{"activity": a, "forecast_hours": 0.0, "margin_uplift": 1.0, "known_hours": 0.0, "workload_hours": 0.0,
                           "required_fte": 0.0, "headcount": 0, "capacity_hours": 0.0, "overtime_hours": 0.0,
                           "flex_hours": 0.0, "shortfall_hours": 0.0, "cross_trained_moves": 0} for a in flows])
        workspace.save(s, "plan_summary.csv")
        workspace.save(pd.DataFrame(columns=["worker_id", "activity", "capacity_hours", "primary_activity"]),
                       "plan_assignments.csv")
        workspace.save(pd.DataFrame(columns=planner.WORKLOAD_COLUMNS), "plan_workload.csv")
        workspace.path("plan_by_department.csv").unlink(missing_ok=True)
        ids = roster["worker_id"].astype(str)
        away = set(absent or []) & set(ids)
        return AgentResult(self.name, "Site closed or no work forecast: 0 people planned.",
                           {"summary": _records(s), "spare_workers": [w for w in ids if w not in away],
                            "absent": len(away), "site_closed": True,
                            "safety_margin": {"target_coverage": policy.target_coverage,
                                              "lookback_days": policy.lookback_days, "by_activity": {},
                                              "how": "no work forecast, so no margin"},
                            "solver_status": "NOT_NEEDED",
                            "productive_hours_per_person": assumptions.productive_hours})


class WorkforceAgent:
    """Strategic level: how many permanent people, who to cross-train, when to give rest days."""

    name = "workforce"

    def run(self, policy: workforce.WorkforcePolicy | None = None, holdout_days: int = 28,
            assumptions: planner.ShiftAssumptions | None = None) -> AgentResult:
        policy = policy or workforce.load_policy()
        assumptions = assumptions or planner.ShiftAssumptions()
        std = (workspace.load("standards.csv") if workspace.path("standards.csv").exists()
               else learn_standards())
        roster = workspace.load("roster.csv") if workspace.path("roster.csv").exists() else None
        volumes = workspace.load("volumes.csv")
        # a tenfold typing error on one day must not size the permanent team
        hist = forecast.History(volumes, workspace.calendar())
        suspects = hist.suspects(last_days=len(hist.days))
        volumes = volumes[~volumes["date"].isin({s["date"] for s in suspects})]
        need = workforce.department_need(volumes, std, workspace.activity_flows(),
                                         assumptions.productive_hours)
        res = workforce.size_core_team(need, policy, roster, holdout_days)
        workforce.save_policy(policy)
        workspace.save(res["team"], "core_team.csv")
        workspace.save(res["cross_training"], "cross_training.csv")
        workspace.save(res["rest_days"], "rest_days.csv")
        workspace.save(res["days"], "core_coverage_by_day.csv")
        md = workforce.report(res)
        (workspace.home() / "workforce_report.md").write_text(md)
        rec = res["options"]["recommended"]
        warnings = [f"{s['date']} left out of the sizing: {s['department']} {s['flow'].split('_')[0]} is {s['ratio']:g}x the usual "
                    "for that weekday. If it is real, name the day in calendar.csv" for s in suspects]
        if res["holdout"] and res["holdout"]["days_with_unmet_work"]:
            warnings.append(f"On the {holdout_days} held-back days the team left work undone on "
                            f"{res['holdout']['days_with_unmet_work']} day(s); consider growth_pct or a bigger flex pool.")
        summary = (f"Core team of {rec['core_headcount']} ({', '.join(f'{r.department} {r.core_headcount}' for r in res['team'].itertuples())}), "
                   f"{rec['cross_trained_people']} cross-trained; core coverage {rec['core_coverage_pct']}%.")
        return AgentResult(self.name, summary,
                           {"team": _records(res["team"]), "cross_training": _records(res["cross_training"]),
                            "rest_days": _records(res["rest_days"]), "options": res["options"],
                            "holdout": res["holdout"], "policy": res["policy"],
                            "cross_training_saving_shifts_per_week": res["cross_training_saving_shifts_per_week"],
                            "report_markdown": md}, warnings)


class FloorAgent:
    """During the shift: who starts where, will each step make its cut-off, who should move now."""

    name = "floor"

    def start(self, absent: list[str] | None = None, flex: bool = True) -> AgentResult:
        return self._result(shift_day.start(absent, flex))

    def run(self, time: str, counts=None, max_moves: int = 3, accept: bool = False) -> AgentResult:
        return self._result(shift_day.check(time, counts, max_moves, accept))

    def _result(self, out: dict) -> AgentResult:
        return AgentResult(self.name, out["summary"], {k: v for k, v in out.items() if k not in ("summary", "notes", "projection")}, out["notes"])


class ExceptionsAgent:
    name = "exceptions"

    def run(self, absent: list[str] | None = None, volume_change_pct: float = 0.0,
            department: str | None = None) -> AgentResult:
        fc = workspace.load("forecast.csv")
        if volume_change_pct:
            mask = fc["department"] == department if department else slice(None)
            for col in [c for c in fc.columns if c.endswith(("_units", "_tasks"))]:
                fc.loc[mask, col] = (fc.loc[mask, col] * (1 + volume_change_pct / 100)).round().astype(int)
        before = workspace.load("plan_summary.csv") if workspace.path("plan_summary.csv").exists() else None
        res = PlanningAgent().run(absent=absent, fc=fc)
        if before is not None:
            after = pd.DataFrame(res.data["summary"])
            res.data["change_vs_previous_plan"] = _records(
                after[["activity", "headcount"]].merge(
                    before[["activity", "headcount"]], on="activity", suffixes=("_new", "_old")))
        res.agent = self.name
        return res


class ImportAgent:
    name = "import"

    def run(self, task_file: str, mapping_file: str | None = None, volumes_file: str | None = None,
            roster_file: str | None = None, actual_shifts_file: str | None = None,
            calendar_file: str | None = None) -> AgentResult:
        out = importer.import_history(task_file, mapping_file, volumes_file, roster_file, actual_shifts_file,
                                      calendar_file)
        warnings = [f"{r['table']}: {e}" for r in out["reports"] for e in r["errors"] + r["warnings"]]
        kept = out["reports"][0]
        summary = (f"Imported {kept['rows_out']} of {kept['rows_in']} tasks; wrote {', '.join(out['written'])}."
                   if out["ok"] else "Import failed; see warnings and import_report.md.")
        return AgentResult(self.name, summary, out, warnings)


class BacktestAgent:
    name = "backtest"

    def run(self, window_days: int = 28) -> AgentResult:
        s = backtest.run(window_days)
        summary = (f"Over {s['days']} days this plan would have been {s['plan_over_person_days']} person-days over and "
                   f"{s['plan_short_person_days']} short; a simple weekday average {s['rule_over_person_days']} over and "
                   f"{s['rule_short_person_days']} short")
        summary += (f"; the shifts you ran {s['actual_over_person_days']} over and {s['actual_short_person_days']} short."
                    if s["actual_over_person_days"] is not None else ".")
        return AgentResult(self.name, summary, s)


class Coordinator:
    """Runs the daily cycle and writes a plain-language report."""

    def run_day(self, date: str, absent: list[str] | None = None) -> dict:
        results = [DataAgent().run()]
        if any("not found" in w for w in results[0].warnings):
            return {"date": date, "results": [r.to_dict() for r in results], "report": results[0].summary}
        results.append(StandardsAgent().run())
        results.append(VolumeAgent().run(date))
        results.append(PlanningAgent().run(absent=absent))
        return {"date": date, "results": [r.to_dict() for r in results], "report": self.report(date, results)}

    @staticmethod
    def report(date: str, results: list[AgentResult]) -> str:
        lines = [f"# Labour plan for {date}", ""]
        for r in results:
            lines.append(f"- **{r.agent}**: {r.summary}")
            for w in r.warnings:
                lines.append(f"  - warning: {w}")
        plan = next((r for r in results if r.agent == "planning"), None)
        if plan:
            lines += [f"  - {n}" for n in plan.data.get("known_work", [])]
            known = bool(plan.data.get("known_work"))
            lines += ["", "| activity | forecast h | margin | " + ("known h | " if known else "")
                      + "planned h | required FTE | headcount | shortfall h | cross-trained |",
                      "|---|" + "---:|" * (8 if known else 7)]
            for s in plan.data["summary"]:
                lines.append(f"| {s['activity']} | {s['forecast_hours']} | x{s['margin_uplift']:.2f} | "
                             + (f"{s['known_hours']} | " if known else "")
                             + f"{s['workload_hours']} | {s['required_fte']} | "
                             f"{s['headcount']} | {s['shortfall_hours']} | {s['cross_trained_moves']} |")
            if "by_department" in plan.data:
                lines += ["", f"**Core coverage {plan.data['core_coverage_pct']}%** (work done by the permanent team "
                          "in normal hours).", "",
                          "| department | workload h | headcount | from other depts | overtime h | flex h | shortfall h |",
                          "|---|---:|---:|---:|---:|---:|---:|"]
                bd = pd.DataFrame(plan.data["by_department"]).groupby("department")[
                    ["workload_hours", "headcount", "from_other_departments", "overtime_hours", "flex_hours",
                     "shortfall_hours"]].sum().round(2)
                for d, r in bd.iterrows():
                    lines.append(f"| {d} | {r.workload_hours} | {int(r.headcount)} | {int(r.from_other_departments)} | "
                                 f"{r.overtime_hours} | {r.flex_hours} | {r.shortfall_hours} |")
            if plan.data.get("by_shift"):
                names = [k for k in plan.data["by_shift"][0] if k != "activity"]
                lines += ["", "| people by shift | " + " | ".join(names) + " |", "|---|" + "---:|" * len(names)]
                lines += [f"| {r['activity']} | " + " | ".join(str(r[n]) for n in names) + " |" for r in plan.data["by_shift"]]
                lines += [""] + [f"- Flex: {f['hours']:.1f} h for {f['activity']} in {f['department']}, between {f['from']} and {f['to']}."
                                 for f in plan.data["flex_shifts"] if f["hours"] >= 0.25]
            lines += [""] + plan.data.get("shift_notes", [])
            m = plan.data.get("safety_margin", {})
            if m.get("target_coverage"):
                lines += ["", f"Safety margin: planned to cover {m['target_coverage']:.0%} of days, using how far the "
                          f"forecast missed over the last {m['lookback_days']} days. Change it with `sca margin set`."]
            lines += ["", f"Each person gives {plan.data['productive_hours_per_person']:.2f} productive hours "
                      "(shift minus breaks, times utilisation), adjusted for their own speed."]
        std = next((r for r in results if r.agent == "standards"), None)
        if std and "grade_vs_hidden_truth" in std.data:
            g = std.data["grade_vs_hidden_truth"]
            lines += ["", f"Standards check against the synthetic truth: raw error {g['raw_mape_pct']}%, "
                      f"pooled error {g['pooled_mape_pct']}% across {g['cells']} cells."]
        return "\n".join(lines)

