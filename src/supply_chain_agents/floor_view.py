"""The supervisor's screen: one HTML file with every check of the day. No server, no internet, no other files."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

from . import shift_day, workspace

FILE = "supervisor.html"


def payload(d: dict, results: dict | None = None) -> dict:
    """Only what the screen shows."""
    day = shift_day.build(d)
    dues = [[] for _ in day.cells]
    for c, slot, share, cut in zip(day.due_cell, day.due_slot, day.due_share, day.due_cut):
        dues[c].append({"hour": float(day.grid[slot]), "share": float(share), "name": day.setup.cutoffs[cut]["name"]})
    return {"date": d["date"], "start": day.setup.start, "end": float(day.grid[-1]), "dues": dues, "checks": d["checks"],
            "hours": [float(day.grid[day.slot(day.setup.hour(c["time"]))]) for c in d["checks"]],
            "example": day.setup.example, "results": results,
            "steps": [a for a in d["flows"] if a in {c[1] for c in day.cells}]}


def html(data: dict) -> str:
    page = resources.files("supply_chain_agents").joinpath("floor_view.html").read_text(encoding="utf-8")
    # "<" cannot end the script block or open a tag when it is written as an escape
    return page.replace("/*DATA*/null", json.dumps(data).replace("<", "\\u003c"))


def write(d: dict | None = None, results: dict | None = None) -> Path:
    p = workspace.path(FILE)
    p.write_text(html(payload(d or shift_day._load(), results)), encoding="utf-8")
    return p
