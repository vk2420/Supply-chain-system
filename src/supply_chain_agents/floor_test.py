"""Does the hourly check help? A made-up day that goes wrong, run four ways.

The planned day is the demo's. What really happens is drawn at random and hidden from the check: volumes and minutes
differ from the plan, people are absent, work is released late, speed varies by the hour, and on half the days one step
drops to about half speed for a few hours. Each policy sees only hourly counts of units done and waiting, and both
moving policies are allowed the same number of moves.

    as planned     the daily plan, nobody re-placed
    start board    people placed by shift at the start of the day, then nobody moves
    simple rule    start board, then each hour move people from the step furthest ahead of a straight line to the one furthest behind
    hourly check   start board, then the moves floor.py suggests

The days follow the same kind of flow the check assumes, so this shows whether the moves are sensible, not how much a
real site would gain.
"""

from __future__ import annotations

import copy

import numpy as np
import pandas as pd

from . import floor

POLICIES = ["as planned", "start board", "simple rule", "hourly check"]
MISSED = 0.02           # a truck wave counts as missed when more than this share of its units is late
WARN_AHEAD = 2.0        # hours


def truth(day: floor.Day, rng: np.random.Generator) -> dict:
    n, c = day.n, len(day.cells)
    volume = rng.lognormal(0, 0.10, c)[day.head]
    speed = rng.lognormal(0, 0.08, c) * np.repeat(rng.lognormal(0, 0.12, (n // 4 + 1, c)), 4, axis=0)[:n]
    if rng.random() < 0.5:
        start, length = int(rng.integers(0, n - 20)), int(rng.integers(8, 17))
        speed[start:start + length, rng.integers(0, c)] *= rng.uniform(0.4, 0.65)
    lag = int(rng.integers(0, 5))
    release = np.vstack([np.repeat(day.release[:1], lag, axis=0), day.release])[:n + 1]
    return {"volume": volume, "hours": day.hours * volume * rng.lognormal(0, 0.04, c), "speed": speed, "release": release,
            "absent": [w for w in day.workers if rng.random() < 0.03]}


def _rule(day: floor.Day, counts: pd.DataFrame, now: float, max_moves: int) -> None:
    """Percent done against percent of time gone, then move somebody who is trained."""
    done = counts["units_done"].to_numpy() / np.maximum(day.units, counts["units_done"].to_numpy())
    gap = done - min((now - day.setup.start) / (day.setup.cutoffs[-1]["time"] - day.setup.start), 1)
    i0, people = day.slot(now), day.people(day.slot(now))
    for _ in range(max_moves):
        for c in np.argsort(gap):
            if gap[c] > -0.10:
                return
            here = [w for w in range(len(day.workers)) if day.present[w, i0] and day.trained[w, c] and day.where[w, i0] >= 0
                    and gap[day.where[w, i0]] > 0 and people[day.where[w, i0]] > 1 and now - day.moved_at[w] >= floor.REST_AFTER_MOVE]
            if here:
                w = max(here, key=lambda w: gap[day.where[w, i0]])
                people[day.where[w, i0]] -= 1
                day.move(day.workers[w], now, day.cells[c])
                gap[c] += 0.05
                break
        else:
            return


def play(day: floor.Day, t: dict, policy: str, max_moves: int = 3, prior: float = floor.PRIOR_HOURS) -> dict:
    day = copy.deepcopy(day)
    start = floor.state(day, day.setup.start)
    moves = len(floor.suggest_moves(day, start, 60)) if policy != "as planned" else 0
    for w in t["absent"]:
        day.move(w, day.setup.start, None)
    real, done = np.zeros((day.n + 1, len(day.cells))), np.zeros(len(day.cells))
    counts, warned = [], {}
    units = day.units * t["volume"]
    for i in range(0, day.n, 4):
        now = day.grid[i]
        waiting = np.where(day.up < 0, np.maximum(t["release"][i] - done / t["hours"], 0) * units, np.nan)
        c = pd.DataFrame({"time": floor.clock(now), "department": [x[0] for x in day.cells], "activity": [x[1] for x in day.cells],
                          "sku_class": pd.NA, "units_done": done / t["hours"] * units, "units_waiting": waiting})
        counts.append(c)
        if i:
            if policy == "simple rule":
                before = day.moved_at.copy()
                _rule(day, c, now, max_moves)
                moves += int((day.moved_at != before).sum())
            else:
                st = floor.state(day, now, pd.concat(counts), prior)
                if policy == "hourly check":
                    moves += len(floor.suggest_moves(day, st, max_moves))
                late = floor.late_hours(day, day.run(day.capacity() * st.pace, st.done, st.i0, st.hours, st.release), st)
                for j in _last(day):
                    if WARN_AHEAD <= day.grid[day.due_slot[j]] - now < WARN_AHEAD + 1:
                        warned[j] = bool(late[j] > max(0.5, MISSED * day.due_share[j] * st.hours[day.due_cell[j]]))
        path = day.run(day.capacity() * t["speed"], done, i, t["hours"], t["release"])
        real[i:min(i + 4, day.n) + 1] = path[:min(4, day.n - i) + 1]
        done = real[min(i + 4, day.n)]
    out = []
    for j in _last(day):
        c = day.due_cell[j]
        late = max(day.due_share[j] - real[day.due_slot[j], c] / t["hours"][c], 0)
        out.append({"policy": policy, "flow": day.flow[c], "late_units": late * units[c], "due_units": day.due_share[j] * units[c],
                    "missed": late / day.due_share[j] > MISSED, "warned": warned.get(j)})
    return {"dues": out, "moves": moves}


def _last(day: floor.Day) -> list[int]:
    has_next = set(day.up[day.up >= 0])
    return [j for j in range(len(day.due_cell)) if day.due_cell[j] not in has_next]


def run(day: floor.Day, days: int = 100, seed: int = 1, max_moves: int = 3, prior: float = floor.PRIOR_HOURS) -> dict:
    rows, moves = [], dict.fromkeys(POLICIES, 0)
    for k in range(days):
        t = truth(day, np.random.default_rng([seed, k]))
        for p in POLICIES:
            r = play(day, t, p, max_moves, prior)
            moves[p] += r["moves"]
            rows += [{"day": k, **x} for x in r["dues"]]
    df = pd.DataFrame(rows)
    table = []
    for p, g in df.groupby("policy", sort=False):
        out = g[g["flow"] == "outbound"]
        table.append({"policy": p, "outbound_units_late_pct": round(100 * float(out["late_units"].sum() / out["due_units"].sum()), 2),
                      "cutoffs_missed_pct": round(100 * float(g["missed"].mean()), 1),
                      "days_all_on_time_pct": round(100 * float((~g.groupby("day")["missed"].any()).mean()), 1),
                      "moves_per_day": round(moves[p] / days, 1)})
    w = df[(df["policy"] == "start board") & df["warned"].notna()]
    hit = int((w["warned"].astype(bool) & w["missed"]).sum())
    return {"days": days, "table": table,
            "warnings": {"hours_ahead": WARN_AHEAD, "missed_cutoffs": int(w["missed"].sum()), "warned_and_missed": hit,
                         "false_alarms": int(w["warned"].astype(bool).sum()) - hit, "cutoffs": int(len(w))}}


def run_workspace(days: int = 20, seed: int = 1) -> dict:
    """The test on the plan that is in the workspace now."""
    from . import shift_day
    shift_day.start()
    d = shift_day._load()
    r = run(shift_day.build(d | {"moves": []}), days, seed)
    w = r["warnings"]
    r["report_markdown"] = "\n".join([
        f"# {days} made-up days that go wrong, {d['date']}'s plan", "",
        "| | outbound units late | cut-offs missed | moves a day |", "|---|---:|---:|---:|"]
        + [f"| {t['policy']} | {t['outbound_units_late_pct']}% | {t['cutoffs_missed_pct']}% | {t['moves_per_day']} |" for t in r["table"]]
        + ["", f"Warnings {w['hours_ahead']:g} hours ahead, with nobody moved: {w['warned_and_missed']} of {w['missed_cutoffs']} missed cut-offs "
           f"were announced, and {w['false_alarms']} warnings were false alarms.", "",
           "Volumes, speed, absence and breakdowns are drawn at random, and the days follow the same kind of flow the check "
           "assumes. It shows whether the moves make sense, not what your site would gain."])
    return r
