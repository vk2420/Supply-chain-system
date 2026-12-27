"""The running day: what was planned, who was moved, what was counted, and the supervisor's answer each hour.

Everything about the day sits in floor_day.json, copied from the plan when the shift starts, so a re-plan for tomorrow
cannot change today under the supervisor's feet.
"""

from __future__ import annotations

import copy
import json

import numpy as np
import pandas as pd

from . import floor, workforce, workspace

FILE, PLAN_FILE = "floor_day.json", "hourly_plan.csv"


def _records(df: pd.DataFrame) -> list[dict]:
    return json.loads(df.to_json(orient="records"))


def _load() -> dict:
    p = workspace.path(FILE)
    if not p.exists():
        raise FileNotFoundError("No shift has been started. Run `sca plan`, then `sca shift start`.")
    return json.loads(p.read_text())


def _save(d: dict) -> None:
    workspace.path(FILE).write_text(json.dumps(d))


def build(d: dict) -> floor.Day:
    """The day with every recorded move applied."""
    day = floor.Day(floor.Setup.load(), pd.DataFrame(d["workload"]), pd.DataFrame(d["assignments"]), pd.DataFrame(d["roster"]),
                    d["flows"], cross_efficiency=d["cross_efficiency"],
                    overtime={(o["department"], o["activity"]): o["overtime_hours"] for o in d["overtime"]},
                    flex={(o["department"], o["activity"]): o["flex_hours"] for o in d["overtime"]} if d.get("flex", True) else {})
    for m in d["moves"]:
        cell = None if m["to_activity"] is None else (m["to_department"], m["to_activity"])
        day.move(m["worker_id"], day.setup.hour(m["at"]), cell, day.setup.hour(m["until"]) if m.get("until") else None)
    return day


def start(absent: list[str] | None = None, flex: bool = True) -> dict:
    """Take today's plan, place people by shift so the cut-offs can be met, and write the hourly plan.

    flex=False: the flex people in the plan did not come."""
    wl, team, roster = (workspace.load(f) for f in ("plan_workload.csv", "plan_assignments.csv", "roster.csv"))
    fc = workspace.load("forecast.csv")
    by_dept = workspace.load("plan_by_department.csv") if workspace.path("plan_by_department.csv").exists() else pd.DataFrame()
    cols = ["department", "activity", "overtime_hours", "flex_hours"]
    d = {"date": str(fc["date"].iloc[0]), "flows": workspace.activity_flows(), "workload": _records(wl), "assignments": _records(team),
         "roster": _records(roster), "overtime": _records(by_dept[cols]) if len(by_dept) and "department" in team.columns else [],
         "cross_efficiency": workforce.load_policy().cross_efficiency, "flex": flex, "moves": [], "counts": [], "checks": []}
    ids = set(roster["worker_id"].astype(str))
    unknown = sorted(set(absent or []) - ids)
    if unknown:
        raise ValueError(f"not in the roster: {', '.join(unknown)}")
    first = floor.Setup.load().start
    d["moves"] = [_away(w, floor.clock(first)) for w in absent or []]
    day = build(d)
    notes = _notes(day)
    if len(by_dept) and by_dept["flex_hours"].sum() > 0.5:
        hours = f"{by_dept['flex_hours'].sum():.1f} h from flex people"
        notes.append(f"The plan counts on {hours}, in the shift before each step's last cut-off. If they do not come, start with --no-flex."
                     if flex else f"The plan counted on {hours}, who did not come.")
    st = floor.state(day, first)
    before = floor.board(day, st)
    moves = floor.suggest_moves(day, st, max_moves=max(20, len(day.workers) // 3))
    d["moves"] += moves
    workspace.save(floor.hourly_plan(day), PLAN_FILE)
    out = _answer(day, st, before, floor.board(day, st), moves, notes, d["date"])
    d["checks"] = [out]
    _save(d)
    return out | {"report_markdown": report(out, starting=True)}


def check(time: str, counts: str | pd.DataFrame | None = None, max_moves: int = 3, accept: bool = False) -> dict:
    """Where every step stands at this time, which cut-offs are at risk, and who to move now."""
    d = _load()
    day = build(d)
    now = day.setup.hour(time)
    at = floor.clock(day.grid[day.slot(now)])
    if counts is not None:
        new = floor.read_progress(counts, at, day)
        # counts are taken every quarter hour at most
        new["time"] = [floor.clock(day.grid[day.slot(day.setup.hour(t))]) for t in new["time"]]
        d["counts"] = [c for c in d["counts"] if c["time"] not in set(new["time"])] + _records(new)
    st = floor.state(day, now, pd.DataFrame(d["counts"]) if d["counts"] else None)
    before = floor.board(day, st)
    trial = copy.deepcopy(day)
    moves = floor.suggest_moves(trial, st, max_moves)
    out = _answer(day, st, before, floor.board(trial, st), moves, _notes(day) + st.notes, d["date"])
    if accept:
        d["moves"] += moves
    out["moves_recorded"] = accept
    d["checks"] = [c for c in d["checks"] if day.setup.hour(c["time"]) < day.grid[st.i0] - 1e-9] + [out]
    _save(d)
    return out | {"report_markdown": report(out)}


def _away(worker: str, at: str) -> dict:
    return {"worker_id": worker, "to_department": None, "to_activity": None, "at": at, "until": None}


def record_move(worker: str, at: str, department: str | None = None, activity: str | None = None, until: str | None = None) -> dict:
    """Write down a move the supervisor made, or with no activity that the person has left or did not come."""
    d = _load()
    day = build(d)
    if worker not in day.w:
        raise ValueError(f"{worker} is not in the roster")
    if activity is None:
        m = _away(worker, at)
    else:
        department = "All" if day.pooled else department
        if (department, activity) not in day.idx:
            raise ValueError(f"{activity} in {department} is not in today's plan")
        m = {"worker_id": worker, "to_department": department, "to_activity": activity, "at": at, "until": until}
    start_ = day.setup.hour(at)
    if until and day.setup.hour(until) <= start_:
        raise ValueError(f"the move ends ({until}) before it starts ({at})")
    d["moves"].append(m)
    _save(d)
    trained = activity is None or bool(day.trained[day.w[worker], day.idx[department, activity]])
    return m | {"trained": trained, "warnings": [] if trained else [f"{worker} is not trained for {activity} in {department}"]}


def _notes(day: floor.Day) -> list[str]:
    notes = list(day.warnings)
    if day.setup.example:
        notes.append(f'Shifts, cut-offs and release times are examples. Put yours in {floor.SETUP_FILE} and remove the "example" line.')
    return notes


def _answer(day, st, before, after, moves, notes, date) -> dict:
    late, still = [r for r in before if r["status"] == "late"], [r for r in after if r["status"] == "late"]
    for r, a in zip(before, after):
        r |= {"status_after_moves": a["status"], "late_units_after_moves": a["late_units"],
              "extra_people_after_moves": a["extra_people_needed"], "waiting_for_after_moves": a["waiting_for"]}
    path = day.run(day.capacity() * st.pace, st.done, st.i0, st.hours, st.release)
    share = [[round(float(v), 3) for v in col] for col in (path[::4] / st.hours).T]
    if not late:
        text = "Every step is on course for its cut-offs."
    else:
        text = f"{_count(len(late), 'step')} will miss a cut-off as things stand: {', '.join(_name(r) for r in late)}."
        if moves:
            text += f" With the {_count(len(moves), 'move')} below, " + (f"{len(still)} still will." if still else "none will.")
        else:
            text += " No move helps enough without putting another cut-off at risk."
    return {"date": date, "time": floor.clock(day.grid[st.i0]), "summary": text, "board": before, "moves": moves, "notes": notes,
            "projection": share}


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _name(r: dict) -> str:
    return f"{r['activity']} in {r['department']}"


def _still(r: dict) -> str:
    n, up = r["extra_people_after_moves"], r["waiting_for_after_moves"]
    line = f"{_name(r)}: about {r['late_units_after_moves']:,} units late for {r['cutoff']} ({r['due']})"
    if n:
        return (line + f". It needs {n} more {'person' if n == 1 else 'people'} from now until then: overtime, a flex person, or a later truck"
                + (f". {up.capitalize()} has to catch up too" if up else ""))
    return line + (f". It is waiting for {up}, so more people here will not help" if up else ". More people will not be enough: warn transport now")


def report(out: dict, starting: bool = False) -> str:
    lines = [f"# Floor at {out['time']}, {out['date']}", "", out["summary"], ""]
    if out["moves"]:
        lines += ["## Starting positions that differ from the daily plan" if starting else "## Move now", ""]
        for m in out["moves"]:
            until = f" to {m['until']}, then back" if m["until"] else " for the rest of the shift"
            lines.append(f"- **{m['worker_id']}** ({m['shift']}): {m['from_department']} {m['from_activity']} -> **{m['to_department']} "
                         f"{m['to_activity']}**, from {m['at']}{until}. Saves {m['late_hours_saved']} h of late work, helps {m['helps_cutoff']}.")
        lines.append("")
    still = [r for r in out["board"] if r["status_after_moves"] == "late"]
    if still:
        lines += ["## Still at risk after the moves", ""] + [f"- {_still(r)}." for r in still] + [""]
    lines += ["| department | step | people | done | plan by now | pace | next cut-off | expected | status | after moves | can lend for 2 h |",
              "|---|---|---:|---:|---:|---:|---|---|---|---|---:|"]
    for r in out["board"]:
        pace = f"{r['pace_pct']}%" if r["pace_pct"] is not None else ""
        due = f"{r['due']} {r['cutoff']}" if r["due"] else ""
        lines.append(f"| {r['department']} | {r['activity']} | {r['people']} | {r['units_done']:,} of {r['units_day']:,} | {r['plan_pct']}% | {pace} | "
                     f"{due} | {r['expected_finish'] or ('not today' if r['due'] else '')} | {r['status']} | {r['status_after_moves']} | {r['can_lend']} |")
    lines += ["", "Pace is today's speed against the standard for these goods, with work that was not there yet left out. "
              "100% is the planned speed, however many pieces that is."]
    lines += [f"- note: {n}" for n in out["notes"]]
    return "\n".join(lines)


def play_demo() -> dict:
    """A scripted day on the demo site: two people absent, and Home Goods picking at 60% speed from 08:00 to 10:00.

    Plays it with the suggested moves and without them, against the same hidden events. Both start from the same
    starting positions."""
    from . import floor_view
    absent = ["W023", "W061"]
    start(absent)
    rng = np.random.default_rng(3)
    day = build(_load())
    slow = day.idx["Home Goods", "picking"]
    speed = np.repeat(rng.normal(1.0, 0.05, (day.n // 4 + 1, len(day.cells))), 4, axis=0)[:day.n]
    speed[day.slot(8.0):day.slot(10.0), slow] *= 0.6
    results = {}
    for accept in (False, True):
        start(absent)
        done = np.zeros(len(day.cells))
        at_due: dict[int, float] = {}
        for i in range(0, day.n, 4):
            if i:
                waiting = np.where(day.up < 0, np.maximum(day.release[i] - done / day.hours, 0) * day.units, np.nan)
                check(floor.clock(day.grid[i]), pd.DataFrame({
                    "department": [c[0] for c in day.cells], "activity": [c[1] for c in day.cells],
                    "units_done": (done / day.hours * day.units).round(), "units_waiting": waiting.round()}), accept=accept)
            now = build(_load())
            path = now.run(now.capacity() * speed, done, i, day.hours, day.release)
            for j in range(len(day.due_cell)):
                if i < day.due_slot[j] <= i + 4:
                    c = day.due_cell[j]
                    at_due[j] = max(day.due_share[j] - path[day.due_slot[j] - i, c] / day.hours[c], 0) * day.units[c]
            done = path[min(4, day.n - i)]
        last = [j for j in at_due if day.due_cell[j] not in set(day.up)]
        out = [j for j in last if day.flow[day.due_cell[j]] == "outbound"]
        results["with the moves" if accept else "without moves"] = {
            "outbound_units_late": int(round(sum(at_due[j] for j in out))),
            "moves": sum(len(c["moves"]) for c in _load()["checks"][1:]) if accept else 0}
    path = floor_view.write(_load(), results)
    return {"results": results, "checks": _load()["checks"], "file": str(path)}
