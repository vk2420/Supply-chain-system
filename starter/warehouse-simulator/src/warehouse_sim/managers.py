"""The managers that are plain code. The AI manager plays through the MCP tools instead, see play_ai.py."""

from __future__ import annotations

import numpy as np


def fixed(state: dict, options: list[dict]) -> None:
    """Run 1. Nobody intervenes; the simulator's own rules (earliest cut-off first, a fixed split of robots) do the work."""
    return None


def autopilot(state: dict, options: list[dict]) -> str | None:
    """Run 3. Always the option our code thinks is best, as long as it gains at least one order."""
    best = max(options, key=lambda o: o["orders_gained_estimate"], default=None)
    return best["id"] if best and best["orders_gained_estimate"] >= 1 else None


def trial_and_error(settings: dict):
    """Run 2. The same options, but with its own settings, found by trying them on practice days."""
    def decide(state, options):
        ok = [o for o in options if o["orders_gained_estimate"] >= settings["min_gain"]
              and state["minutes_left"] >= settings["stop_before_end"]]
        return max(ok, key=lambda o: o["orders_gained_estimate"])["id"] if ok else None
    return decide


def learn(score, tries: int = 30, seed: int = 0) -> tuple[dict, float]:
    """Random search. ``score(settings)`` is the share of orders on time over the practice days."""
    rng = np.random.default_rng(seed)
    best = ({}, -1.0)
    for _ in range(tries):
        s = {"min_gain": round(float(rng.uniform(0, 20)), 1), "stop_before_end": int(rng.integers(0, 5)) * 60}
        v = score(s)
        if v > best[1]:
            best = (s, v)
    return best
