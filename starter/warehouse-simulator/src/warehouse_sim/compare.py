"""Plays the same days with every manager and compares them day by day.

    uv run sim-compare                       # 10 practice days, a quick look
    uv run sim-compare --days test           # the 30 test days: once, when nothing will be changed any more
    uv run sim-compare --days test --ai ai-1 ai-2 ai-3    # adds the AI's saved runs
"""

from __future__ import annotations

import argparse
import json

import numpy as np

from . import Simulator, managers, scenarios
from .contract import play
from .tools import MAX_ACTIONS, STEP, run_folder

TUNING_DAYS = [f"practice-{i:03d}" for i in range(101, 131)]      # not the days the quick look uses


def on_time(r: dict) -> float:
    return r["orders_on_time"] / r["orders_arrived"]


def _play(names: list[str], decide, robots: int, people: int) -> list[dict]:
    return [play(Simulator(), scenarios.get(n, robots, people), decide, STEP, MAX_ACTIONS) for n in names]


def gap(a: list[float], b: list[float]) -> dict:
    """Average daily gap a - b and its 95% range, from resampling whole days."""
    d = np.asarray(a) - np.asarray(b)
    means = np.random.default_rng(0).choice(d, (4000, len(d))).mean(axis=1)
    low, high = np.percentile(means, [2.5, 97.5])
    return {"gap": float(d.mean()), "low": float(low), "high": float(high),
            "verdict": "better" if low > 0 else "worse" if high < 0 else "no clear difference"}


def _ai(names: list[str], runs: list[str]) -> tuple[list[dict], float]:
    """Each day's average over the AI's runs of that day, and the average spread between runs of one day.

    The first run must hold every day. Others may hold only some: they show how much the AI's answers vary."""
    rows, spread = [], []
    for n in names:
        got = [json.loads(p.read_text())["result"] for r in runs if (p := run_folder(r) / f"{n}.json").exists()]
        if not (run_folder(runs[0]) / f"{n}.json").exists():
            raise SystemExit(f"run {runs[0]} has no finished {n}. Play it first: uv run sim-play-ai --run {runs[0]} {n}")
        shares = [on_time(r) for r in got]
        if len(got) > 1:
            spread.append(max(shares) - min(shares))
        keys = ("wait_minutes_median", "wait_minutes_slowest_5pct", "cost_total", "orders_completed", "orders_arrived", "orders_on_time", "actions")
        rows.append({k: float(np.mean([r[k] for r in got])) for k in keys})
    return rows, float(np.mean(spread)) if spread else float("nan")


def run(names: list[str], ai: list[str] | None = None, robots: int = 8, people: int = 3, tries: int = 30) -> dict:
    settings, _ = managers.learn(lambda s: float(np.mean([on_time(r) for r in _play(TUNING_DAYS, managers.trial_and_error(s), robots, people)])), tries)
    table = {"1 fixed rules": _play(names, managers.fixed, robots, people),
             "2 trial and error": _play(names, managers.trial_and_error(settings), robots, people),
             "3 tools on autopilot": _play(names, managers.autopilot, robots, people)}
    spread = None
    if ai:
        table["4 AI manager"], spread = _ai(names, ai)
        arrived = [[r["orders_arrived"] for r in rows] for rows in (table["1 fixed rules"], table["4 AI manager"])]
        if arrived[0] != arrived[1]:
            raise SystemExit("the AI's saved days had other orders: the simulator, robots or people changed since. Play them again.")
    share = {k: [on_time(r) for r in rows] for k, rows in table.items()}
    pairs = [("2 trial and error", "1 fixed rules"), ("3 tools on autopilot", "1 fixed rules")]
    if ai:
        pairs += [("4 AI manager", "1 fixed rules"), ("4 AI manager", "2 trial and error"), ("4 AI manager", "3 tools on autopilot")]
    return {"days": len(names), "settings": settings, "ai_spread": spread, "share": share,
            "rows": {k: {"on_time": float(np.mean(share[k])), **{c: float(np.mean([r[c] for r in rows])) for c in
                     ("wait_minutes_median", "wait_minutes_slowest_5pct", "actions")},
                     "cost_per_order": sum(r["cost_total"] for r in rows) / max(sum(r["orders_completed"] for r in rows), 1)}
                     for k, rows in table.items()},
            "gaps": [{"a": a, "b": b, **gap(share[a], share[b])} for a, b in pairs]}


def report(r: dict) -> str:
    out = [f"# {r['days']} days, simulator: {Simulator.__name__}", ""]
    if Simulator.__name__ == "ToyWarehouse":
        out += ["**This is the stand-in, not a warehouse. Its numbers show that the kit works and nothing else.**", ""]
    out += ["| manager | orders on time | usual wait (min) | slowest 5% (min) | cost per order | actions a day |", "|---|---:|---:|---:|---:|---:|"]
    for k, v in r["rows"].items():
        out.append(f"| {k} | {v['on_time']:.1%} | {v['wait_minutes_median']:.0f} | {v['wait_minutes_slowest_5pct']:.0f} | {v['cost_per_order']:.2f} | {v['actions']:.1f} |")
    out += ["", "| orders on time, day by day | average gap | 95% range | verdict |", "|---|---:|---:|---|"]
    for g in r["gaps"]:
        out.append(f"| {g['a']} against {g['b']} | {100 * g['gap']:+.1f} points | {100 * g['low']:+.1f} to {100 * g['high']:+.1f} | {g['verdict']} |")
    out += ["", f"Trial and error chose {r['settings']} on practice days 101 to 130."]
    if r["ai_spread"] is not None:
        out.append("The AI played every day once, so its spread is unknown." if np.isnan(r["ai_spread"]) else
                   f"On days the AI played more than once, its best and worst run differ by {100 * r['ai_spread']:.1f} points on average.")
        out.append("AI usage is not in the cost column: see ai_usage.jsonl in each run folder.")
    return "\n".join(out)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--days", choices=["practice", "test"], default="practice")
    p.add_argument("--n", type=int, help="how many days (default: 10 practice days, all 30 test days)")
    p.add_argument("--ai", nargs="+", metavar="RUN", help="saved runs of the AI manager; the first must hold every day")
    p.add_argument("--robots", type=int, default=8)
    p.add_argument("--people", type=int, default=3, help="0 for robots only")
    a = p.parse_args()
    print(report(run(scenarios.days(a.days, a.n or (10 if a.days == "practice" else 30)), a.ai, a.robots, a.people)))


if __name__ == "__main__":
    main()
