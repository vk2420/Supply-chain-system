"""Core team sizing and cross-department deployment.

Warehouses do not hire and release people day to day. The labour problem has
two levels, and this module solves both:

1. Strategic (monthly or quarterly), `size_core_team`:
   how many permanent people each department should have, how many of them to
   cross-train for other departments, and which weekdays to give rest days on.
   Peaks are covered by moving cross-trained people, then overtime, then a
   small flex (temp/agency) pool. It is a two-stage stochastic programme: the
   core team is chosen once, and every historical day is a scenario that the
   same team has to cover. Solved as a mixed-integer programme with SCIP.

2. Daily, `deploy_day`:
   given the fixed team that turned up, put each person in a department and
   activity they are trained for (CP-SAT), and only then add overtime and
   flex hours for what is left.

North star: core coverage, the share of the workload done by the core team
in normal hours, without overtime or flex people.

Costs are in "core shifts": one paid shift of a permanent person = 1. Pass
`shift_cost` to turn them into money.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, fields

import pandas as pd
from ortools.linear_solver import pywraplp
from ortools.sat.python import cp_model

from . import planner, workspace

DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


@dataclass
class WorkforcePolicy:
    days_per_week: float = 6.0  # shifts each permanent person works per week
    absence_rate: float = 0.05  # sick days, leave and no-shows, share of rostered shifts
    overtime_max_share: float = 0.15  # extra hours a present person may work, share of a shift
    overtime_premium: float = 1.5  # cost of an overtime hour vs a normal hour
    flex_max_people: int = 15  # temps or agency people you can get on one day, whole site
    flex_premium: float = 1.6  # cost of a flex shift vs a core shift (agency margin, onboarding)
    flex_efficiency: float = 0.75  # flex people work this fast vs trained core people
    cross_efficiency: float = 0.85  # a person working outside their home department
    training_cost_shifts: float = 10.0  # one-off cost to train one person in one more department
    cross_train_max_share: float = 0.4  # at most this share of a department trained elsewhere
    horizon_days: int = 91  # planning period over which training cost is spread
    growth_pct: float = 0.0  # expected volume change vs history for the period
    unmet_penalty: float = 5.0  # cost of a standard shift of work left undone
    shift_cost: float | None = None  # optional money per core shift, for the report

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_dict(cls, d: dict) -> "WorkforcePolicy":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})

    @property
    def presence(self) -> float:
        return 1 - self.absence_rate


def save_policy(policy: WorkforcePolicy) -> None:
    workspace.home().mkdir(parents=True, exist_ok=True)
    workspace.path("workforce_policy.json").write_text(policy.to_json())


def load_policy() -> WorkforcePolicy:
    p = workspace.path("workforce_policy.json")
    return WorkforcePolicy.from_dict(json.loads(p.read_text())) if p.exists() else WorkforcePolicy()


# ---------------------------------------------------------------- workload


def department_need(volumes: pd.DataFrame, standards: pd.DataFrame, flows: dict[str, str],
                    productive_hours: float) -> pd.DataFrame:
    """Person-shifts of work per date and department, at standard pace."""
    # planner.workload has no date column, so run it per date.
    rows = []
    for d, g in volumes.groupby("date"):
        wl = planner.workload(g, standards, flows)
        for dept, h in wl.groupby("department")["hours"].sum().items():
            rows.append({"date": d, "department": dept, "hours": round(float(h), 2),
                         "fte": round(float(h) / productive_hours, 3)})
    return pd.DataFrame(rows)


def roster_departments(roster: pd.DataFrame) -> tuple[dict[str, str], dict[str, list[str]]]:
    if "home_department" not in roster.columns:
        raise ValueError("roster.csv has no home_department column; add one (see docs/data-format.md) "
                         "or re-import so it is derived from the task log")
    home = dict(zip(roster["worker_id"], roster["home_department"]))
    deps = {}
    for w in roster.itertuples(index=False):
        extra = getattr(w, "departments", "") if "departments" in roster.columns else ""
        extra = [] if not isinstance(extra, str) else [x for x in extra.split(";") if x]
        deps[w.worker_id] = [w.home_department] + [x for x in extra if x != w.home_department]
    return home, deps


def current_team(roster: pd.DataFrame) -> tuple[dict[str, int], dict[tuple[str, str], int]]:
    home, deps = roster_departments(roster)
    core = pd.Series(home).value_counts().to_dict()
    cross: dict[tuple[str, str], int] = {}
    for w, ds in deps.items():
        for e in ds[1:]:
            cross[(home[w], e)] = cross.get((home[w], e), 0) + 1
    return {k: int(v) for k, v in core.items()}, cross


# ---------------------------------------------------------------- strategic


def _solve(need: pd.DataFrame, policy: WorkforcePolicy, fixed_core: dict | None = None,
           fixed_cross: dict | None = None, fixed_off: dict | None = None,
           allow_cross: bool = True, time_limit_s: float = 30.0) -> dict:
    """need: date, department, fte. Returns the team and how each day is covered."""
    p = policy
    piv = need.pivot_table(index="date", columns="department", values="fte", aggfunc="sum").fillna(0.0)
    piv = piv * (1 + p.growth_pct / 100)
    depts = list(piv.columns)
    dates = list(piv.index)
    dow = {d: pd.Timestamp(d).day_of_week for d in dates}
    S = len(dates)
    solver = pywraplp.Solver.CreateSolver("SCIP") or pywraplp.Solver.CreateSolver("CBC")
    solver.SetTimeLimit(int(time_limit_s * 1000))
    inf = solver.infinity()
    big = int(math.ceil(piv.max().max() * 3 + 10))

    core = {d: solver.IntVar(0, big, f"core_{d}") for d in depts}
    pairs = [(d, e) for d in depts for e in depts if d != e]
    cross = {(d, e): solver.IntVar(0, big if allow_cross else 0, f"cross_{d}_{e}") for d, e in pairs}
    off = {(k, d): solver.NumVar(0, inf, f"off_{k}_{d}") for k in range(7) for d in depts}
    rest_per_week = 7 - p.days_per_week
    for d in depts:
        if fixed_core is not None:
            solver.Add(core[d] == int(fixed_core.get(d, 0)))
        if fixed_off is not None:
            for k in range(7):
                solver.Add(off[k, d] == float(fixed_off.get((k, d), 0.0)))
            continue
        solver.Add(sum(off[k, d] for k in range(7)) == rest_per_week * core[d])
        for k in range(7):
            solver.Add(off[k, d] <= core[d])
        solver.Add(sum(cross[d, e] for e in depts if e != d) <= p.cross_train_max_share * core[d] + 1e-9)
    if fixed_cross is not None:
        for d, e in pairs:
            solver.Add(cross[d, e] == int(fixed_cross.get((d, e), 0)))

    mv, ot, fx, un = {}, {}, {}, {}
    for s in dates:
        for d in depts:
            ot[s, d] = solver.NumVar(0, inf, "")
            fx[s, d] = solver.NumVar(0, inf, "")
            un[s, d] = solver.NumVar(0, inf, "")
        for d, e in pairs:
            mv[s, d, e] = solver.NumVar(0, inf, "")
            solver.Add(mv[s, d, e] <= p.presence * cross[d, e])
        for d in depts:
            present = p.presence * (core[d] - off[dow[s], d])
            out = sum(mv[s, d, e] for e in depts if e != d)
            inn = sum(mv[s, e, d] for e in depts if e != d)
            solver.Add(out <= present)
            solver.Add(ot[s, d] <= p.overtime_max_share * present)
            solver.Add(present - out + p.cross_efficiency * inn + ot[s, d]
                       + p.flex_efficiency * fx[s, d] + un[s, d] >= float(piv.at[s, d]))
        solver.Add(sum(fx[s, d] for d in depts) <= p.flex_max_people)

    daily_core = sum(core[d] for d in depts) * p.days_per_week / 7
    training = p.training_cost_shifts * sum(cross.values()) / p.horizon_days
    variable = sum(p.overtime_premium * ot[k] + p.flex_premium * fx[k] + p.unmet_penalty * un[k] for k in ot)
    tie = 1e-3 * sum(mv.values())  # prefer people in their home department
    solver.Minimize(daily_core + training + (variable + tie) / S)
    status = solver.Solve()
    if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
        raise RuntimeError("Workforce sizing found no solution")

    core_v = {d: int(round(core[d].solution_value())) for d in depts}
    cross_v = {k: int(round(v.solution_value())) for k, v in cross.items()}
    off_v = {k: v.solution_value() for k, v in off.items()}
    rows = []
    for s in dates:
        for d in depts:
            n = float(piv.at[s, d])
            o, f, u = ot[s, d].solution_value(), fx[s, d].solution_value(), un[s, d].solution_value()
            inn = sum(mv[s, e, d].solution_value() for e in depts if e != d)
            rows.append({"date": s, "department": d, "need_fte": round(n, 2),
                         "present_core": round(p.presence * (core_v[d] - off_v[dow[s], d]), 2),
                         "moved_in": round(inn, 2), "overtime_fte": round(o, 2),
                         "flex_people": round(f, 2), "unmet_fte": round(u, 2),
                         "core_covered_fte": round(max(n - o - p.flex_efficiency * f - u, 0.0), 2)})
    days = pd.DataFrame(rows)
    return {"core": core_v, "cross": cross_v, "off": off_v, "days": days, "depts": depts,
            "objective": solver.Objective().Value(), "status": "optimal" if status == 0 else "feasible"}


def _kpis(res: dict, p: WorkforcePolicy) -> dict:
    d = res["days"]
    n_days = d["date"].nunique()
    need = float(d["need_fte"].sum())
    head = sum(res["core"].values())
    ot, fx, un = (float(d[c].sum()) / n_days for c in ["overtime_fte", "flex_people", "unmet_fte"])
    core_week = head * p.days_per_week
    var_week = 7 * (p.overtime_premium * ot + p.flex_premium * fx)
    train_week = 7 * p.training_cost_shifts * sum(res["cross"].values()) / p.horizon_days
    by_day = d.groupby("date")[["need_fte", "core_covered_fte", "unmet_fte"]].sum()
    out = {
        "core_headcount": head,
        "cross_trained_people": int(sum(res["cross"].values())),
        "core_coverage_pct": round(100 * float(d["core_covered_fte"].sum()) / need, 1) if need else 100.0,
        "days_fully_covered_by_core_pct": round(100 * float(
            ((d["overtime_fte"] + d["flex_people"] + d["unmet_fte"]) < 0.05).groupby(d["date"]).all().mean()), 1),
        "days_with_unmet_work": int((by_day["unmet_fte"] >= 0.5).sum()),
        "avg_overtime_fte_per_day": round(ot, 2),
        "avg_flex_people_per_day": round(fx, 2),
        "avg_unmet_fte_per_day": round(un, 2),
        "weekly_cost_shifts": round(core_week + var_week + train_week, 1),
        "weekly_core_shifts": round(core_week, 1),
        "weekly_overtime_and_flex_shifts": round(var_week, 1),
        "weekly_training_shifts": round(train_week, 1),
    }
    if p.shift_cost:
        out["weekly_cost_money"] = round(out["weekly_cost_shifts"] * p.shift_cost, 0)
    return out


def size_core_team(need: pd.DataFrame, policy: WorkforcePolicy | None = None,
                   roster: pd.DataFrame | None = None, holdout_days: int = 28) -> dict:
    """Pick the core team per department, cross-training and rest days, and compare options.

    need: date, department, fte (person-shifts of work at standard pace).
    holdout_days: the last N days are kept back and the team chosen on the
    earlier days is tested on them, so the coverage figure is not flattering.
    """
    p = policy or WorkforcePolicy()
    dates = sorted(need["date"].unique())
    if len(dates) < 14:
        raise ValueError("need at least 14 days of history to size a team")
    best = _solve(need, p)
    no_cross = _solve(need, p, allow_cross=False)
    options = {"recommended": _kpis(best, p), "without_cross_training": _kpis(no_cross, p)}

    # Cover every day with permanent people only (what "never short" staffing costs).
    peak_policy = WorkforcePolicy.from_dict({**asdict(p), "flex_max_people": 0, "overtime_max_share": 0.0,
                                             "unmet_penalty": 1000.0})
    options["core_only_no_overtime_or_flex"] = _kpis(_solve(need, peak_policy, allow_cross=False), p)

    if roster is not None and "home_department" in roster.columns:
        c_core, c_cross = current_team(roster)
        cur = _solve(need, p, fixed_core=c_core, fixed_cross=c_cross)
        options["current_roster"] = _kpis(cur, p)

    holdout = None
    if holdout_days > 0 and len(dates) >= holdout_days + 28:
        cut = dates[-holdout_days]
        fit = _solve(need[need["date"] < cut], p)
        # growth_pct is the change from history to the future, so the held-back days are
        # tested as they really were.
        actual = WorkforcePolicy.from_dict({**asdict(p), "growth_pct": 0.0})
        test = _solve(need[need["date"] >= cut], actual, fixed_core=fit["core"], fixed_cross=fit["cross"],
                      fixed_off=fit["off"])
        holdout = {"fit_until": dates[-holdout_days - 1], "tested_on": [cut, dates[-1]], **_kpis(test, p)}

    team = pd.DataFrame([{"department": d, "core_headcount": best["core"][d],
                          "avg_need_fte": round(float(need[need["department"] == d]["fte"].mean()
                                                      * (1 + p.growth_pct / 100)), 1),
                          "p90_need_fte": round(float(need[need["department"] == d]["fte"].quantile(0.9)
                                                      * (1 + p.growth_pct / 100)), 1)}
                         for d in best["depts"]])
    if roster is not None and "home_department" in roster.columns:
        team["current_headcount"] = team["department"].map(current_team(roster)[0]).fillna(0).astype(int)
    cross = pd.DataFrame([{"home_department": d, "also_trained_for": e, "people": n}
                          for (d, e), n in best["cross"].items() if n > 0],
                         columns=["home_department", "also_trained_for", "people"])
    rest = pd.DataFrame([{"department": d, **{DOW[k]: round(best["off"][k, d], 1) for k in range(7)}}
                         for d in best["depts"]])
    rec, nc = options["recommended"], options["without_cross_training"]
    saving = nc["weekly_cost_shifts"] - rec["weekly_cost_shifts"]
    return {"policy": asdict(p), "team": team, "cross_training": cross, "rest_days": rest,
            "options": options, "holdout": holdout, "days": best["days"],
            "cross_training_saving_shifts_per_week": round(saving, 1),
            "status": best["status"]}


def report(res: dict) -> str:
    p = WorkforcePolicy.from_dict(res["policy"])
    o = res["options"]
    rec = o["recommended"]
    lines = ["# Core team plan", "",
             f"**Core coverage: {rec['core_coverage_pct']}%** of the workload done by the permanent team "
             "in normal hours (no overtime, no flex people).", ""]
    if res["holdout"]:
        h = res["holdout"]
        lines += [f"Tested on days it had not seen ({h['tested_on'][0]} to {h['tested_on'][1]}): "
                  f"{h['core_coverage_pct']}% core coverage, {h['days_with_unmet_work']} day(s) with work left undone.", ""]
    lines += ["## Permanent headcount by department", "",
              "| department | core headcount | " + ("current | " if "current_headcount" in res["team"] else "")
              + "average need (FTE) | busy-day need, p90 (FTE) |",
              "|---|---:|" + ("---:|" if "current_headcount" in res["team"] else "") + "---:|---:|"]
    for r in res["team"].to_dict("records"):
        cur = f" {r['current_headcount']} |" if "current_headcount" in r else ""
        lines.append(f"| {r['department']} | {r['core_headcount']} |{cur} {r['avg_need_fte']} | {r['p90_need_fte']} |")
    lines += ["", "## Cross-training", ""]
    if res["cross_training"].empty:
        lines.append("No cross-training pays for itself at these costs.")
    else:
        for r in res["cross_training"].to_dict("records"):
            who = "person" if r["people"] == 1 else "people"
            lines.append(f"- Train **{r['people']}** {r['home_department']} {who} to also work in {r['also_trained_for']}.")
        lines += ["", f"Cross-training saves about {res['cross_training_saving_shifts_per_week']} core shifts a week "
                  f"vs the same plan without it (core coverage {o['without_cross_training']['core_coverage_pct']}% "
                  f"-> {rec['core_coverage_pct']}%)."]
    lines += ["", "## Rest days (people off per weekday)", "",
              "| department | " + " | ".join(DOW) + " |", "|---|" + "---:|" * 7]
    for r in res["rest_days"].to_dict("records"):
        lines.append(f"| {r['department']} | " + " | ".join(str(r[d]) for d in DOW) + " |")
    lines += ["", "Rest days fall on the quiet weekdays, so more of the team is in on the busy ones.",
              "", "## Options compared (per week, in core shifts)", "",
              "| option | core headcount | cross-trained | core coverage | overtime FTE/day | flex people/day | "
              "days with work undone | weekly cost |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    names = {"recommended": "recommended", "without_cross_training": "same, no cross-training",
             "core_only_no_overtime_or_flex": "permanent staff only, sized for peaks",
             "current_roster": "your current roster"}
    for k, v in o.items():
        lines.append(f"| {names[k]} | {v['core_headcount']} | {v['cross_trained_people']} | {v['core_coverage_pct']}% | "
                     f"{v['avg_overtime_fte_per_day']} | {v['avg_flex_people_per_day']} | {v['days_with_unmet_work']} | "
                     f"{v['weekly_cost_shifts']}" + (f" ({v['weekly_cost_money']:,.0f})" if "weekly_cost_money" in v else "")
                     + " |")
    lines += ["", "## Assumptions", "",
              f"- {p.days_per_week:g} shifts per person per week, {100 * p.absence_rate:g}% absence.",
              f"- Overtime up to {100 * p.overtime_max_share:g}% of a shift at {p.overtime_premium:g}x; "
              f"up to {p.flex_max_people} flex people a day at {p.flex_premium:g}x a shift and "
              f"{100 * p.flex_efficiency:g}% speed.",
              f"- Cross-trained people work at {100 * p.cross_efficiency:g}% speed outside their home department; "
              f"training costs {p.training_cost_shifts:g} shifts per person, spread over {p.horizon_days} days.",
              f"- Volume {p.growth_pct:+g}% vs history.",
              "", "Every historical day is a scenario the same team has to cover. Change the assumptions with "
              "`sca size --help` and compare."]
    return "\n".join(lines)


# ---------------------------------------------------------------- daily


def deploy_day(fc: pd.DataFrame, standards: pd.DataFrame, roster: pd.DataFrame,
               assumptions: planner.ShiftAssumptions | None = None, policy: WorkforcePolicy | None = None,
               absent: list[str] | None = None, flows: dict[str, str] | None = None,
               time_limit_s: float = 8.0, uplift: dict[str, float] | None = None,
               known: pd.DataFrame | None = None, setup=None) -> dict:
    """Put the core team that turned up where the work is, then add overtime and flex hours.

    uplift: {activity: factor} safety margin on forecast hours (see margin.py), as in planner.plan_day.
    known: certain work, see planner.workload.
    setup: floor.Setup with shifts and cut-offs. With it, enough people have to be there at the right hours, not only
    enough over the day, and shortfall_hours is the work that would miss a cut-off or not be done at all.
    """
    a_ = assumptions or planner.ShiftAssumptions()
    p = policy or WorkforcePolicy()
    flows = flows or workspace.DEFAULT_FLOWS
    ph = a_.productive_hours
    uplift = uplift or {}
    wl = planner.workload(fc, standards, flows, known)
    need = planner.with_margin(wl, uplift).groupby([wl["department"], wl["activity"]]).sum().to_dict()
    home, deps = roster_departments(roster)
    absent = set(absent or []) & set(roster["worker_id"].astype(str))  # unknown ids are reported upstream
    workers = roster[~roster["worker_id"].isin(absent)].reset_index(drop=True)

    scale = 100
    m = cp_model.CpModel()
    x, cap = {}, {}
    for w in workers.itertuples(index=False):
        skills = w.skills.split(";")
        for d in deps[w.worker_id]:
            eff = 1.0 if d == home[w.worker_id] else p.cross_efficiency
            for a in skills:
                if (d, a) in need:
                    x[w.worker_id, d, a] = m.NewBoolVar("")
                    cap[w.worker_id, d] = int(round(ph * eff / w.skill_factor * scale))
        m.AddAtMostOne(v for (wid, _, _), v in x.items() if wid == w.worker_id)
    shift = dict(zip(workers["worker_id"], workers["shift"].astype(str))) if setup else {}
    shifts = list(setup.shifts) if setup else [None]
    windows: dict[tuple[str, str], list] = {c: [] for c in need}
    flex_times: dict[tuple[str, str], tuple[float, float]] = {}
    if setup:
        for d in dict.fromkeys(d for d, _ in need):
            for flow in dict.fromkeys(flows.values()):
                steps = [a for a in flows if flows[a] == flow and need.get((d, a), 0) > 0]
                for w in setup.windows(steps, flow, d, p.overtime_max_share):
                    windows[d, w.activity].append(w)
                    flex_times[d, w.activity] = w.flex_shift
    ot_pp = int(round(p.overtime_max_share * ph * scale))
    short, ot, fx = {}, {}, {}
    for c, hrs in need.items():
        n = int(round(hrs * scale))
        short[c] = m.NewIntVar(0, n, "")
        by_shift = {s: m.NewIntVar(0, n, "") for s in shifts}
        ot[c] = sum(by_shift.values())
        fx[c] = m.NewIntVar(0, n, "")
        in_cell = [(wid, v) for (wid, d, a), v in x.items() if (d, a) == c]
        for s in shifts:
            m.Add(by_shift[s] <= ot_pp * sum(v for wid, v in in_cell if s is None or shift[wid] == s))
        m.Add(sum(cap[wid, c[0]] * v for wid, v in in_cell) + ot[c] + fx[c] + short[c] >= n)
        for w in windows[c]:  # in thousandths, because a window holds part of a shift
            m.Add(sum(int(1000 * w.on_shift[shift[wid]]) * cap[wid, c[0]] * v for wid, v in in_cell)
                  + sum(int(1000 * w.overtime[s]) * by_shift[s] for s in shifts)
                  + int(1000 * w.flex) * fx[c] + 1000 * short[c] >= int(1000 * w.share * n))
    m.Add(sum(fx.values()) <= int(p.flex_max_people * ph * p.flex_efficiency * scale))
    primary = dict(zip(workers["worker_id"], workers["primary_activity"]))
    moved = sum(v for (wid, d, _), v in x.items() if d != home[wid])
    off_primary = sum(v for (wid, _, a), v in x.items() if primary[wid] != a)
    w_ot = int(round(100 * p.overtime_premium))
    w_fx = int(round(100 * p.flex_premium / p.flex_efficiency))
    m.Minimize(1_000_000 * sum(short.values()) + w_fx * sum(fx.values()) + w_ot * sum(ot.values())
               + 300 * moved + 100 * sum(x.values()) + 20 * off_primary)
    solver = cp_model.CpSolver()
    planner.repeatable(solver, time_limit_s)
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("Solver found no deployment")

    assign = [{"worker_id": wid, "department": d, "activity": a, "home_department": home[wid],
               "capacity_hours": cap[wid, d] / scale, "primary_activity": primary[wid]}
              for (wid, d, a), v in x.items() if solver.Value(v)]
    adf = pd.DataFrame(assign, columns=["worker_id", "department", "activity", "home_department",
                                        "capacity_hours", "primary_activity"])
    cells = []
    for (d, a), hrs in need.items():
        sub = adf[(adf["department"] == d) & (adf["activity"] == a)]
        cells.append({"department": d, "activity": a, "workload_hours": round(hrs, 2),
                      "required_fte": round(hrs / ph, 2), "headcount": int(len(sub)),
                      "from_other_departments": int((sub["home_department"] != d).sum()),
                      "capacity_hours": round(float(sub["capacity_hours"].sum()), 2),
                      "overtime_hours": solver.Value(ot[d, a]) / scale,
                      "flex_hours": solver.Value(fx[d, a]) / scale,
                      "shortfall_hours": solver.Value(short[d, a]) / scale,
                      "cross_trained_moves": int((sub["primary_activity"] != a).sum())})
    cdf = pd.DataFrame(cells)
    order = [a for a in flows if a in set(cdf["activity"])]
    summary = (cdf.groupby("activity")[["workload_hours", "required_fte", "headcount", "capacity_hours",
                                        "overtime_hours", "flex_hours", "shortfall_hours", "cross_trained_moves"]]
               .sum().reindex(order).round(2).reset_index())
    planner.add_hour_columns(summary, wl, uplift)
    total = float(cdf["workload_hours"].sum())
    extra = float(cdf["overtime_hours"].sum() + cdf["flex_hours"].sum() + cdf["shortfall_hours"].sum())
    spare = workers[~workers["worker_id"].isin(adf["worker_id"])]["worker_id"].tolist()
    moves = adf[adf["department"] != adf["home_department"]][["worker_id", "home_department", "department", "activity"]]
    summary.attrs.update({"solver_status": solver.StatusName(status), "spare_workers": spare,
                          "absent": sorted(absent)})
    by_shift, flex_shifts = None, []
    if setup:
        adf["shift"] = adf["worker_id"].map(shift)
        by_shift = (adf.groupby(["activity", "shift"]).size().unstack(fill_value=0).reindex(index=order, columns=shifts, fill_value=0)
                    .rename_axis(columns=None).reset_index())
        flex_shifts = [{"department": d, "activity": a, "hours": solver.Value(fx[d, a]) / scale, "from": t[0], "to": t[1]}
                       for (d, a), t in flex_times.items() if solver.Value(fx[d, a]) > 0]
    return {"workload": wl, "summary": summary, "assignments": adf, "by_department": cdf, "by_shift": by_shift, "flex_shifts": flex_shifts,
            "moves": moves, "assumptions": a_, "policy": p,
            "core_coverage_pct": round(100 * max(total - extra, 0) / total, 1) if total else 100.0,
            "flex_people": math.ceil(float(cdf["flex_hours"].sum()) / (ph * p.flex_efficiency) - 1e-9)}
