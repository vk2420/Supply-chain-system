"""What a simulator must offer, and checks that catch the faults that would ruin the comparison.

Run ``uv run sim-check``. A simulator is a class with these methods:

    reset(scenario)   start the day (scenarios.Scenario: seed, robots, people)
    state()           what a manager may see now, as a dict
    options()         allowed actions now: [{"id", "action", "orders_gained_estimate", "cost"}, ...]
    act(action)       {"applied": bool, "reason": str}; a refused action changes nothing
    advance(minutes)  run the clock; stops at the end of the day
    over              True when the day has ended
    result()          final scores, see RESULT_KEYS
"""

from __future__ import annotations

import copy
import json
import math
from dataclasses import replace

from . import scenarios

RESULT_KEYS = {"orders_arrived", "orders_completed", "orders_unfinished", "orders_on_time",
               "wait_minutes_median", "wait_minutes_slowest_5pct", "cost", "cost_total"}


def play(sim, scenario, decide=None, every: int = 60, max_actions: int = 3) -> dict:
    """One day. ``decide(state, options)`` returns an option id, or None to do nothing; asked up to max_actions times an hour."""
    sim.reset(scenario)
    used = 0
    while not sim.over:
        for _ in range(max_actions if decide else 0):
            opts = sim.options()
            pick = decide(sim.state(), opts)
            if pick is None:
                break
            if not sim.act(next(o["action"] for o in opts if o["id"] == pick))["applied"]:
                raise RuntimeError(f"the simulator offered {pick} and then refused it")
            used += 1
        sim.advance(every)
    return sim.result() | {"actions": used}


def check(make, names=("practice-001", "practice-002", "practice-003"), robots: int = 8, people: int = 3) -> list[dict]:
    rows = []

    def row(name, ok, why):
        rows.append({"check": name, "ok": bool(ok), "why": why})

    days = [scenarios.get(n, robots, people) for n in names]
    first = lambda state, opts: opts[0]["id"] if opts else None
    res = [play(make(), d, first) for d in days]
    row("result has every score", all(RESULT_KEYS <= set(r) for r in res), "the comparison reads these names")
    row("no order is lost or counted twice", all(r["orders_arrived"] == r["orders_completed"] + r["orders_unfinished"]
        and 0 <= r["orders_on_time"] <= r["orders_completed"] for r in res), "arrived = completed + unfinished")
    row("the same day twice gives the same result", res == [play(make(), d, first) for d in days], "otherwise luck decides who wins")
    row("different days differ", len({json.dumps(r, sort_keys=True) for r in res}) > 1, "the seed must be used")
    idle = [play(make(), d) for d in days]
    row("every manager gets the same orders", [r["orders_arrived"] for r in res] == [r["orders_arrived"] for r in idle],
        "decisions must not change what customers order")
    row("looking often changes nothing", idle == [play(make(), d, every=15) for d in days], "15-minute and 60-minute steps must agree")

    sims = []
    for d in days:
        s = make()
        s.reset(d)
        s.advance(180)
        sims.append(s)
    ok = True
    for s in sims:
        before = json.dumps([s.state(), s.options()], sort_keys=True)
        answer = s.act({"type": "no such action"})
        ok &= not answer["applied"] and bool(answer["reason"]) and before == json.dumps([s.state(), s.options()], sort_keys=True)
    row("a wrong action is refused and changes nothing", ok, "an AI will try things that do not exist")
    row("every option offered is accepted", all(copy.deepcopy(s).act(o["action"])["applied"] for s in sims for o in s.options()),
        "options() and act() must agree")
    shown = json.dumps([[s.state(), s.options()] for s in sims]).lower()
    row("the seed is never shown", "seed" not in shown, "with the seed, the whole day can be worked out")

    same, differs = True, False
    for d in days:
        a, b = make(), make()
        a.reset(d)
        b.reset(replace(d, other_future_after=300))
        for _ in range(5):
            a.advance(60), b.advance(60)
            same &= a.state() == b.state() and a.options() == b.options()
        a.advance(10_000), b.advance(10_000)
        differs |= a.result() != b.result()
    row("the future is hidden", same and differs, "two days that differ only after minute 300 must look the same until then"
        + ("" if differs else "; other_future_after is not used, so this was not really tested"))
    return rows


def mmc_wait(arrivals: float, served: float, servers: int) -> float:
    """Textbook average wait in the queue (M/M/c): random arrivals, random service times, ``servers`` in parallel.

    Rates are per the same unit of time as the answer. Use it to test your queue: run one station alone for a long time
    and compare. arrivals must be below served * servers, or the queue never stops growing."""
    load = arrivals / served
    if load >= servers:
        raise ValueError("more work arrives than can be done")
    top = load ** servers / math.factorial(servers) * servers / (servers - load)
    p_wait = top / (sum(load ** k / math.factorial(k) for k in range(servers)) + top)
    return p_wait / (servers * served - arrivals)


def main() -> None:
    from . import Simulator
    bad = 0
    for label, people in (("robots and people", 3), ("robots only", 0)):
        print(f"{Simulator.__name__}, {label}")
        for r in check(Simulator, people=people):
            bad += not r["ok"]
            print(f"  {'pass' if r['ok'] else 'FAIL'}  {r['check']}" + ("" if r["ok"] else f"  ({r['why']})"))
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
