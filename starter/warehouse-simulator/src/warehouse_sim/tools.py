"""The six tools an AI manager uses. They hold one day at a time and never show the seed or the score early.

A test day can be played once per run (``SIM_RUN``), so an AI cannot replay a day it has already seen.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from supply_chain_agents.packs import Pack

from . import Simulator, scenarios

INSTRUCTIONS = (
    "Simulated warehouse. You are the warehouse manager for one day. Call sim_start, then repeat until the day is over: "
    "sim_state, sim_options, at most three sim_act calls that you think help, sim_advance with 60 minutes. Then sim_result. "
    "The goal is the largest share of orders out by their cut-off; waiting time and cost come second. "
    "orders_gained_estimate is worked out by code from average demand and can be wrong; doing nothing is allowed. "
    "Give a short reason with every action. Never invent a number."
)
MAX_ACTIONS = 3          # per stretch of the clock, the same limit as every other manager
STEP = 60                # minutes, the same rhythm as every other manager
_day: dict = {}


def run_folder(run: str | None = None) -> Path:
    run = run or os.environ.get("SIM_RUN", "by-hand")
    if not re.fullmatch(r"[\w-]+", run):
        raise ValueError("SIM_RUN may hold letters, digits, - and _ only")
    return Path(os.environ.get("SIM_RUNS_DIR", "runs")) / run


def _sim():
    if not _day:
        raise ValueError("no day is running: call sim_start first")
    return _day["sim"]


def sim_start(day: str = "practice-001") -> dict:
    """Start a day: practice-001 to practice-200, or test-001 to test-030. A test day can be started once per run."""
    people = int(os.environ.get("SIM_PEOPLE", "3"))
    s = scenarios.get(day, int(os.environ.get("SIM_ROBOTS", "8")), people)
    if day.startswith("test"):
        mark = run_folder() / f"{day}.started"
        mark.parent.mkdir(parents=True, exist_ok=True)
        try:
            mark.touch(exist_ok=False)
        except FileExistsError:
            raise ValueError(f"{day} was already started in this run; a test day is played once") from None
    sim = Simulator()
    sim.reset(s)
    _day.clear()
    _day.update(sim=sim, day=day, left=MAX_ACTIONS, log=[])
    return {"day": day, "state": sim.state()}


def sim_state() -> dict:
    """What is happening now: orders waiting, robots and people by area, time left, next cut-off."""
    return _sim().state()


def sim_options() -> dict:
    """The actions allowed now, each with an estimated effect worked out by code from average demand."""
    return {"options": _sim().options(), "actions_left_this_hour": _day["left"]}


def sim_act(option_id: str, reason: str) -> dict:
    """Carry out one option from sim_options, by id, with a short reason. At most three between two sim_advance calls."""
    sim = _sim()
    if _day["left"] == 0:
        return {"applied": False, "reason": "no actions left until the clock moves"}
    found = [o["action"] for o in sim.options() if o["id"] == option_id]
    out = sim.act(found[0]) if found else {"applied": False, "reason": f"{option_id} is not in sim_options now"}
    _day["log"].append({"minute": sim.state()["minute"], "option": option_id, "why": reason, **out})
    _day["left"] -= out["applied"]
    return out


def sim_advance(minutes: int = STEP) -> dict:
    """Move the clock forward by 60 minutes, or by any multiple of 60 to leave things as they are for longer."""
    if minutes <= 0 or minutes % STEP:
        raise ValueError(f"minutes must be a multiple of {STEP}")
    sim = _sim()
    sim.advance(minutes)
    _day["left"] = MAX_ACTIONS
    return {"day_over": sim.over, "state": sim.state()}


def sim_result() -> dict:
    """The final scores. Only after the day is over."""
    sim = _sim()
    if not sim.over:
        raise ValueError("the day is not over yet")
    out = sim.result() | {"actions": sum(x["applied"] for x in _day["log"])}
    folder = run_folder()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{_day['day']}.json").write_text(json.dumps({"day": _day["day"], "result": out, "decisions": _day["log"]}, indent=1))
    return out


def pack() -> Pack:
    return Pack(name="warehouse-sim", description="A simulated warehouse day to manage, hour by hour", instructions=INSTRUCTIONS,
                tools=[sim_start, sim_state, sim_options, sim_act, sim_advance, sim_result])
