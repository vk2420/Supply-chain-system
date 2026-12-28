"""The shift, hour by hour: will each step make its cut-off, and if not, who should move now?

The daily plan says how many people each activity needs. It does not know that a truck leaves at 15:00, that half
the team starts at 14:00, or that nobody can pack what has not been picked. This module adds those three facts and
runs the rest of the day forward in quarter hours, for every department and activity:

    work done in a slot = the smaller of  what the people there can do  and  what is waiting for them

People bring standard hours at the rate the daily plan uses. Work is waiting once it is released (first step of a
flow) or finished by the step before. The speed seen so far today adjusts the rate, but slowly: a short stretch of
evidence is pulled toward the plan, in the same way as the standards are.

A move is suggested only if it cuts the work that would miss a cut-off and makes no other cut-off worse.

Assumptions: work for the earliest cut-off is done first, breaks are staggered, and a department's steps move at the
same share of its units.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import workspace
from .core import Field, Schema, validate
from .planner import ShiftAssumptions

SLOT = 0.25            # hours
PRIOR_HOURS = 8.0      # standard hours of evidence at which today's speed counts for half
PACE_LIMITS = (0.5, 1.5)
MIN_GAIN = 1.0         # standard hours of late work a move must save
MAX_HARM = 0.1         # standard hours any other cut-off may lose
MAX_OVERTIME = 2.0     # hours one person may stay on
MAX_WHAT_IF = 10       # people more or fewer that the board tries
LOANS = (2.0, 4.0)     # hours a person can be lent for; the other choice is the rest of the shift
REST_AFTER_MOVE = 2.0  # hours before the same person may be asked to move again
SETUP_FILE, MOVES_FILE, PROGRESS_FILE = "floor_setup.json", "floor_moves.csv", "floor_progress.csv"
CELL = ["department", "activity"]

EXAMPLE_SETUP = {
    "example": True,
    "shifts": {"day": ["06:00", "15:00"], "evening": ["14:00", "23:00"]},
    "cutoffs": [
        {"name": "afternoon trucks", "flow": "outbound", "time": "15:00", "share": 0.4},
        {"name": "night trucks", "flow": "outbound", "time": "22:30", "share": 1.0},
        {"name": "receipts put away", "flow": "inbound", "time": "22:30", "share": 1.0},
    ],
    "release": {"outbound": {"06:00": 0.5, "16:00": 1.0}, "inbound": {"06:00": 0.25, "16:00": 1.0}},
    "step_gap_minutes": 30,
    "move_minutes": 10,
}

PROGRESS = Schema("floor progress", [
    Field("time", required=False, description="clock time of the count; default: the time you ask for", example="11:00"),
    Field("department", description="same names as the plan", example="Furniture"),
    Field("activity", description="same names as the plan", example="picking"),
    Field("sku_class", required=False, description="empty: the plan's mix", example="large"),
    Field("units_done", "float", min_value=0, description="units finished since the day started", example="310"),
    Field("units_waiting", "float", required=False, min_value=0,
          description="released and not done yet; used for the first step of a flow", example="140"),
])


def _hour(text: str) -> float:
    try:
        h, m = str(text).strip().split(":")[:2]
        value = int(h) + int(m) / 60
    except ValueError:
        value = -1.0
    if not 0 <= value <= 24:
        raise ValueError(f"'{text}' is not a clock time; write it like 14:30")
    return value


@dataclass
class Window:
    """A stretch of the day in which a share of a step's work has to be done."""

    activity: str
    cutoff: str
    share: float                  # of the day's hours for the step
    on_shift: dict[str, float]    # share of each shift that falls in the window
    overtime: dict[str, float]    # share of the overtime right after each shift that falls in it
    flex: float                   # share of a flex person's shift that falls in it
    flex_shift: tuple[float, float]


@dataclass
class Setup:
    """Shifts, cut-offs and how work is released. Hours count from midnight of the planned day; after midnight is 24+."""

    shifts: dict[str, tuple[float, float]]
    cutoffs: list[dict]
    release: dict[str, tuple[list[float], list[float]]]
    step_gap: float = 0.5
    move_time: float = 1 / 6
    example: bool = False
    start: float = 0.0
    end: float = 24.0

    @classmethod
    def from_dict(cls, d: dict) -> "Setup":
        if not d.get("shifts") or not d.get("cutoffs"):
            raise ValueError(f"{SETUP_FILE} needs shifts and cutoffs")
        start = min(_hour(s) for s, _ in d["shifts"].values())

        def at(text):
            h = _hour(text)
            return h + 24 if h < start else h

        shifts = {}
        for name, (s, e) in d["shifts"].items():
            s, e = at(s), _hour(e)
            while e <= s:
                e += 24
            shifts[str(name)] = (s, e)
        cutoffs = []
        for c in d["cutoffs"]:
            if c.get("flow") not in ("inbound", "outbound") or not 0 < float(c.get("share", 1)) <= 1:
                raise ValueError(f"cut-off {c.get('name')}: flow must be inbound or outbound, share above 0 and up to 1")
            cutoffs.append({"name": str(c["name"]), "flow": c["flow"], "time": at(c["time"]), "share": float(c.get("share", 1)),
                            "department": c.get("department")})
        release = {}
        for flow, curve in (d.get("release") or {}).items():
            pts = sorted((at(t), float(v)) for t, v in curve.items())
            hours, share = [p[0] for p in pts], [p[1] for p in pts]
            if share != sorted(share) or abs(share[-1] - 1) > 1e-9 or share[0] < 0:
                raise ValueError(f"release for {flow} must rise to 1.0, the whole day's work")
            release[flow] = (hours, share)
        end = max([e for _, e in shifts.values()] + [c["time"] for c in cutoffs])
        if end - start > 24:
            raise ValueError(f"the shifts and cut-offs in {SETUP_FILE} span more than 24 hours")
        return cls(shifts, sorted(cutoffs, key=lambda c: c["time"]), release, float(d.get("step_gap_minutes", 30)) / 60,
                   float(d.get("move_minutes", 10)) / 60, bool(d.get("example")), start, end)

    @classmethod
    def load(cls) -> "Setup":
        p = workspace.path(SETUP_FILE)
        if not p.exists():
            raise FileNotFoundError(f"{p} not found. It holds your shifts, cut-off times and when work is released. "
                                    "Write an example with `sca shift setup`, then put your own times in it.")
        return cls.from_dict(json.loads(p.read_text()))

    def hour(self, text: str) -> float:
        h = _hour(text)
        h = h + 24 if h < self.start else h
        if h > self.end:
            raise ValueError(f"{text} is outside the day, which runs {clock(self.start)} to {clock(self.end)}")
        return h

    def released(self, flow: str, hours: np.ndarray) -> np.ndarray:
        """Share of the day's work released by each hour. Without a curve, everything is there from the start."""
        if flow not in self.release:
            return np.ones(len(hours))
        h, s = self.release[flow]
        return np.interp(hours, h, s, left=0.0)

    def windows(self, steps: list[str], flow: str, department: str | None, overtime_share: float) -> list[Window]:
        """What the daily plan has to respect so that these steps, in order, can make their cut-offs.

        Work released after hour t and due by hour d can only be done between t and d, so the people there in that time
        must be able to do it. Both sides are straight lines between the hours where a shift or the release curve
        bends, so checking those hours checks every hour.
        """
        out = []
        mine = [c["time"] for c in self.cutoffs
                if c["flow"] == flow and not (c["department"] and department is not None and c["department"] != department)]
        for c in self.cutoffs:
            if c["flow"] != flow or (c["department"] and department is not None and c["department"] != department):
                continue
            for k, step in enumerate(steps):
                due, lag = c["time"] - self.step_gap * (len(steps) - 1 - k), self.step_gap * k
                come, go = self.flex_shift(mine[-1] - self.step_gap * (len(steps) - 1 - k))
                bends = {self.start, come} | {h + lag for h in self.release.get(flow, ([], []))[0]} | {h for w in self.shifts.values() for h in w}
                for t in sorted(h for h in bends if self.start <= h < due):
                    before = float(self.released(flow, np.array([t - lag]))[0]) if t > self.start else 0.0
                    if c["share"] - before <= 1e-9:
                        continue

                    def inside(s, e):
                        return max(min(e, due) - max(s, t), 0.0) / (e - s) if e > s else 0.0

                    out.append(Window(step, c["name"], c["share"] - before,
                                      {n: inside(s, e) for n, (s, e) in self.shifts.items()},
                                      {n: inside(e, e + overtime_share * (e - s)) for n, (s, e) in self.shifts.items()},
                                      inside(come, go), (come, go)))
        return out

    def flex_shift(self, last_due: float) -> tuple[float, float]:
        """Flex people are asked to come one shift before the step's last cut-off, when the plan is short most often."""
        return max(self.start, last_due - min(e - s for s, e in self.shifts.values())), last_due


def clock(hour: float) -> str:
    m = int(round(hour * 60)) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def write_example_setup(overwrite: bool = False) -> Path:
    p = workspace.path(SETUP_FILE)
    if overwrite or not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(EXAMPLE_SETUP, indent=2))
    return p


@dataclass
class Day:
    """One day's work and people, on a grid of quarter hours."""

    setup: Setup
    workload: pd.DataFrame       # planner.workload output
    assignments: pd.DataFrame    # worker_id, activity, department (department missing: site planned as one pool)
    roster: pd.DataFrame
    flows: dict[str, str]
    assumptions: ShiftAssumptions = field(default_factory=ShiftAssumptions)
    cross_efficiency: float = 0.85
    overtime: dict[tuple[str, str], float] = field(default_factory=dict)  # planned standard hours per cell
    flex: dict[tuple[str, str], float] = field(default_factory=dict)      # the same, from flex people
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self):
        s, wl = self.setup, self.workload.copy()
        self.pooled = "department" not in self.assignments.columns
        if self.pooled:
            wl["department"] = "All"
        self.mix = wl
        g = wl.groupby(CELL)[["units", "hours"]].sum()
        g = g[g["hours"] > 0]
        by_class = wl[wl["units"] > 0].groupby(CELL + ["sku_class"])[["units", "hours"]].sum()
        self.per_unit = {k: h / u for k, u, h in by_class.itertuples()}
        self.per_unit |= {k + (None,): h / max(u, 1e-9) for k, u, h in g.itertuples()}
        order = {a: i for i, a in enumerate(self.flows)}
        self.cells = sorted(g.index, key=lambda c: (c[0], order[c[1]]))
        if not self.cells:
            raise ValueError("the plan has no work for this day, so there is nothing to follow")
        self.idx = {c: i for i, c in enumerate(self.cells)}
        self.units = g["units"].reindex(self.cells).to_numpy(float)
        self.hours = g["hours"].reindex(self.cells).to_numpy(float)
        self.flow = [self.flows[a] for _, a in self.cells]
        self.up = np.full(len(self.cells), -1)
        for i, (d, _) in enumerate(self.cells):
            if i and self.cells[i - 1][0] == d and self.flow[i - 1] == self.flow[i]:
                self.up[i] = i - 1
        depth = np.zeros(len(self.cells), int)
        for i in range(len(self.cells)):
            depth[i] = depth[self.up[i]] + 1 if self.up[i] >= 0 else 0
        self.levels = [np.flatnonzero(depth == k) for k in range(depth.max() + 1)]
        self.first = self.levels[0]
        self.head = np.arange(len(self.cells))          # first step of each cell's chain
        for i in range(len(self.cells)):
            if self.up[i] >= 0:
                self.head[i] = self.head[self.up[i]]

        self.n = int(np.ceil((s.end - s.start) / SLOT - 1e-9))
        self.grid = s.start + SLOT * np.arange(self.n + 1)
        self.release = np.stack([s.released(f, self.grid) for f in self.flow], axis=1)
        self._people()
        self._dues(depth)
        self.flex_cap = np.zeros((self.n, len(self.cells)))
        for cell, h in self.flex.items():
            if cell in self.idx and h > 0:
                own = self.due_slot[self.due_cell == self.idx[cell]]
                come, go = s.flex_shift(float(self.grid[own.max()]) if len(own) else s.end)
                part = np.clip((go - self.grid[:-1]) / SLOT, 0, 1) - np.clip((come - self.grid[:-1]) / SLOT, 0, 1)
                self.flex_cap[:, self.idx[cell]] = h * part * SLOT / (go - come)

    def _people(self):
        s, r = self.setup, self.roster.copy()
        r["worker_id"] = r["worker_id"].astype(str)
        if "shift" not in r.columns:
            only = next(iter(s.shifts))
            if len(s.shifts) > 1:
                self.warnings.append(f"the roster has no shift column, so everyone is counted on the {only} shift")
            r["shift"] = only
        unknown = sorted(set(r["shift"].astype(str)) - set(s.shifts))
        if unknown:
            raise ValueError(f"the roster uses shifts {unknown} that are not in {SETUP_FILE} ({', '.join(s.shifts)})")
        self.workers = r["worker_id"].tolist()
        self.w = {w: i for i, w in enumerate(self.workers)}
        self.shift = r["shift"].astype(str).tolist()
        window = np.array([s.shifts[x] for x in self.shift])
        self.shift_start = window[:, 0]
        mid = self.grid[:-1] + SLOT / 2
        self.present = ((mid[None, :] > window[:, :1]) & (mid[None, :] < window[:, 1:])).astype(float)
        per_hour = self.assumptions.productive_hours / r["skill_factor"].to_numpy(float) / (window[:, 1] - window[:, 0])
        has_home = "home_department" in r.columns and not self.pooled
        homes = r["home_department"].astype(str).tolist() if has_home else [None] * len(r)
        deps = (r["departments"].astype(str).str.split(";").tolist() if has_home and "departments" in r.columns
                else [[h] for h in homes])
        skills = r["skills"].astype(str).str.split(";").tolist()
        self.trained = np.array([[a in skills[i] and (not has_home or d in deps[i]) for d, a in self.cells]
                                 for i in range(len(r))]).reshape(len(r), len(self.cells))
        slow = np.array([[has_home and d != homes[i] for d, _ in self.cells] for i in range(len(r))]).reshape(self.trained.shape)
        self.rate = per_hour[:, None] * np.where(slow, self.cross_efficiency, 1.0)
        # where everyone is, slot by slot; -1 is nowhere
        self.where = np.full((len(self.workers), self.n), -1)
        self.moved_at = np.full(len(self.workers), -np.inf)
        a = self.assignments
        dep = ["All"] * len(a) if self.pooled else a["department"].astype(str)
        for w, d, act in zip(a["worker_id"].astype(str), dep, a["activity"]):
            if w in self.w and (d, act) in self.idx:
                self.where[self.w[w]] = self.idx[d, act]
        self._overtime(window[:, 1])
        self.at_work = self.present.copy()

    def _overtime(self, shift_end: np.ndarray):
        """Planned overtime: people stay on after their shift. First those who go home before the last cut-off."""
        last = self.setup.cutoffs[-1]["time"]
        for cell, hours in self.overtime.items():
            if cell not in self.idx or hours <= 0:
                continue
            c = self.idx[cell]
            team = np.flatnonzero(self.where[:, 0] == c)
            team = team[shift_end[team] < last] if (shift_end[team] < last).any() else team
            if not len(team):
                self.warnings.append(f"{hours:.1f} h of overtime planned for {cell[1]} in {cell[0]}, but nobody works there")
                continue
            extra = min(hours / self.rate[team, c].sum(), MAX_OVERTIME)
            for w in team:
                stay = np.clip((shift_end[w] + extra - self.grid[:-1]) / SLOT, 0, 1)
                self.present[w] = np.where(self.grid[:-1] >= shift_end[w] - 1e-9, stay, self.present[w])

    def _dues(self, depth):
        last = {}
        for i in range(len(self.cells)):
            last[self.head[i]] = depth[i]
        rows = []
        for k, c in enumerate(self.setup.cutoffs):
            for i, (d, a) in enumerate(self.cells):
                if self.flow[i] != c["flow"] or (c["department"] and not self.pooled and c["department"] != d):
                    continue
                due = c["time"] - self.setup.step_gap * (last[self.head[i]] - depth[i])
                slot = int(np.floor((due - self.setup.start) / SLOT + 1e-9))
                if slot <= 0 or self.release[min(slot, self.n), i] < c["share"] - 1e-9:
                    raise ValueError(f"cut-off '{c['name']}': {a} would have to finish {c['share']:.0%} of the work by "
                                     f"{clock(due)}, before that much is released. Check cutoffs and release in {SETUP_FILE}")
                rows.append((i, slot, c["share"], k))
        if not rows:
            raise ValueError(f"no cut-off in {SETUP_FILE} matches the departments and flows in the plan")
        self.due_cell, self.due_slot, share, self.due_cut = (np.array(x) for x in zip(*rows))
        self.due_share = share.astype(float)

    # ---- people

    def slot(self, hour: float) -> int:
        return int(np.clip(np.floor((hour - self.setup.start) / SLOT + 1e-9), 0, self.n))

    def _lost(self, w: int, i0: int) -> float:
        """Share of the first slot lost by walking over; nothing if the person has not started yet."""
        on_floor = i0 > 0 and self.present[w, i0 - 1] > 0
        return min(self.setup.move_time / SLOT, 1.0) if on_floor else 0.0

    def move(self, worker: str, hour: float, cell: tuple[str, str] | None, until: float | None = None) -> None:
        """From this hour the person works in `cell`, and with `until` goes back after it. None: not here (absent, sent home)."""
        w, i0 = self.w[worker], self.slot(hour)
        i2 = self.n if until is None else self.slot(until)
        if i0 >= min(self.n, i2):
            return
        self.where[w, i0:i2] = -1 if cell is None else self.idx[cell]
        self.at_work[w, i0:] = self.present[w, i0:]
        if i2 < self.n:
            self.at_work[w, i2] *= 1 - self._lost(w, i2)
        if cell is not None:
            self.at_work[w, i0] *= 1 - self._lost(w, i0)
            if hour > self.setup.start:
                self.moved_at[w] = hour

    def capacity(self) -> np.ndarray:
        """Standard hours per slot and cell that the people there can do at planned speed."""
        out = self.flex_cap.copy()
        w, t = np.nonzero(self.where >= 0)
        c = self.where[w, t]
        np.add.at(out, (t, c), self.at_work[w, t] * self.rate[w, c] * SLOT)
        return out

    def people(self, i: int) -> np.ndarray:
        """People per cell in slot i."""
        i = min(i, self.n - 1)
        here = (self.where[:, i] >= 0) & (self.present[:, i] > 0)
        return np.bincount(self.where[here, i], minlength=len(self.cells))

    # ---- work

    def run(self, cap: np.ndarray, done: np.ndarray, i0: int, hours: np.ndarray, release: np.ndarray) -> np.ndarray:
        """Hours done at every grid point from i0. cap: (..., slots, cells), so many plans can run at once."""
        batch = cap.shape[:-2]
        out = np.empty(batch + (self.n + 1 - i0, len(self.cells)))
        d = np.broadcast_to(done, batch + done.shape).copy()
        out[..., 0, :] = d
        for t in range(i0, self.n):
            for k, lv in enumerate(self.levels):
                ready = (release[t, lv] if k == 0 else np.minimum(d[..., self.up[lv]] / hours[self.up[lv]], 1.0)) * hours[lv]
                d[..., lv] += np.minimum(cap[..., t, lv], np.maximum(ready - d[..., lv], 0.0))
            out[..., t + 1 - i0, :] = d
        return out

    def to_hours(self, counts: pd.DataFrame, column: str) -> np.ndarray:
        """Units of a count -> standard hours, so a sofa and a mug are not counted alike."""
        out = np.zeros(len(self.cells))
        for r in counts.itertuples(index=False):
            v = getattr(r, column, np.nan)
            if pd.isna(v):
                continue
            c = ("All" if self.pooled else r.department, r.activity)
            cls = getattr(r, "sku_class", None)
            out[self.idx[c]] += v * self.per_unit.get(c + (cls if isinstance(cls, str) else None,), self.per_unit[c + (None,)])
        return out


def read_progress(file: str | Path | pd.DataFrame, now: str, day: Day) -> pd.DataFrame:
    """Load and check a count of finished units. A row that cannot be used stops the check."""
    raw = file.copy() if isinstance(file, pd.DataFrame) else pd.read_csv(file, dtype={"time": str})
    raw.columns = [str(c).strip().lower() for c in raw.columns]
    df, rep = validate(raw, PROGRESS)
    problems = rep.errors + [f"{n} rows: {why}" for why, n in rep.dropped.items() if n] + rep.warnings
    df = df.reindex(columns=[f.name for f in PROGRESS.fields])
    names = set(day.mix["department"]) if not day.pooled else None
    unknown = sorted({f"{r.activity} in {r.department}" for r in df.itertuples()
                      if (r.activity not in {a for _, a in day.cells}) or (names is not None and (r.department, r.activity) not in day.idx)})
    if unknown:
        problems.append(f"not in today's plan: {', '.join(unknown[:5])}")
    df["time"] = df["time"].astype("string").fillna(now).map(lambda t: clock(day.setup.hour(t)))
    keys = ["time", "department", "activity", "sku_class"]
    if df.duplicated(keys).any():
        problems.append("the same time, department, activity and sku_class is there twice")
    if problems:
        raise ValueError("The progress count was not used. Fix it first: " + "; ".join(problems))
    return df


@dataclass
class State:
    """What is known at a moment of the day."""

    i0: int
    done: np.ndarray
    pace: np.ndarray
    hours: np.ndarray
    release: np.ndarray
    expected: np.ndarray
    notes: list[str] = field(default_factory=list)


def state(day: Day, now: float, progress: pd.DataFrame | None = None, prior: float = PRIOR_HOURS) -> State:
    """Put the counts so far next to what the people there should have done with the work that was waiting."""
    i0 = day.slot(now)
    zero = np.zeros(len(day.cells))
    hours, release = day.hours.copy(), day.release.copy()
    if progress is None or progress.empty or i0 == 0:
        if i0 > 0:
            raise ValueError(f"it is {clock(now)}: pass the units done so far, or ask for the plan from {clock(day.setup.start)}")
        return State(0, zero, np.ones(len(day.cells)), hours, release, zero)
    p = progress.reindex(columns=[f.name for f in PROGRESS.fields])
    p = p.assign(slot=[day.slot(day.setup.hour(t)) for t in p["time"]])
    p = p[p["slot"] <= i0]
    if p.empty or p["slot"].max() < i0:
        raise ValueError(f"there is no count for {clock(now)}; the newest one is "
                         f"{clock(day.grid[p['slot'].max()]) if len(p) else 'missing'}")
    latest = p[p["slot"] == i0]
    missing = sorted({f"{a} in {d}" for d, a in day.cells}
                     - {f"{r.activity} in {'All' if day.pooled else r.department}" for r in latest.itertuples()})
    notes = [f"no count for {', '.join(missing)}: read as nothing done"] if missing else []

    # work that turned out bigger than planned, and what is really released
    done = day.to_hours(latest, "units_done")
    waiting = day.to_hours(latest, "units_waiting")
    counted = {("All" if day.pooled else r.department, r.activity) for r in latest.itertuples() if not pd.isna(r.units_waiting)}
    for i in day.first:
        chain = np.flatnonzero(day.head == i)
        seen = done[i] + (waiting[i] if day.cells[i] in counted else 0.0)
        if seen > hours[i] * 1.001:
            grow = seen / hours[i]
            hours[chain] *= grow
            if grow > 1.02:
                notes.append(f"{day.cells[i][0]} {day.flow[i]}: {grow - 1:.0%} more work than planned has already arrived")
        if day.cells[i] in counted:
            r0, now_share = day.release[i0, i], seen / hours[i]
            left = (day.release[:, i] - r0) / (1 - r0) if r0 < 1 else np.ones(day.n + 1)
            release[:, i] = np.where(np.arange(day.n + 1) <= i0, now_share, now_share + (1 - now_share) * left)
    hours = np.maximum(hours, done)

    # today's speed: done against what was possible, count by count
    cap, expected = day.capacity(), np.zeros(len(day.cells))
    prev_done, prev_slot = zero, 0
    for s, g in p.groupby("slot"):
        if s == 0:
            continue
        here = np.maximum(day.to_hours(g, "units_done"), prev_done)
        ready = day.release[s] * hours
        if s == i0:
            ready = np.where(day.up < 0, np.maximum(release[s] * hours, here), ready)
        ready = np.where(day.up >= 0, np.minimum(here[day.up] / hours[day.up], 1) * hours, ready)
        expected += np.minimum(cap[prev_slot:s].sum(axis=0), np.maximum(ready - prev_done, 0))
        prev_done, prev_slot = here, s
    pace = np.clip((done + prior) / (expected + prior), *PACE_LIMITS)
    return State(i0, done, pace, hours, release, expected, notes)


def late_hours(day: Day, path: np.ndarray, st: State) -> np.ndarray:
    """Standard hours not finished at each due point still ahead. path: (..., grid points from i0, cells)."""
    want = day.due_share * st.hours[day.due_cell]
    at = path[..., np.maximum(day.due_slot - st.i0, 0), day.due_cell]
    return np.where(day.due_slot > st.i0, np.maximum(want - at, 0.0), 0.0)


def suggest_moves(day: Day, st: State, max_moves: int = 3, min_gain: float = MIN_GAIN) -> list[dict]:
    """Best move first, then the next best given that one. Each is tried on the whole rest of the day.

    The moves are applied to `day`; use a copy to keep the original.
    """
    now, moves = day.grid[st.i0], []
    cap = day.capacity()
    late = late_hours(day, day.run(cap * st.pace, st.done, st.i0, st.hours, st.release), st)
    while len(moves) < max_moves and late.sum() >= min_gain and st.i0 < day.n:
        # one candidate per from, to, start and length: the person who loses least by moving, then the fastest
        cand: dict[tuple, tuple] = {}
        for w in range(len(day.workers)):
            left = np.flatnonzero(day.present[w, st.i0:] > 0)
            if not len(left) or now - day.moved_at[w] < REST_AFTER_MOVE:
                continue
            i1 = st.i0 + int(left[0])
            src = int(day.where[w, i1])
            if src == -1 or (day.where[w, i1:] != src).any():  # away, or already lent
                continue
            ends = [i1 + int(h / SLOT) for h in LOANS if i1 + int(h / SLOT) < st.i0 + left[-1]] + [day.n]
            for c in np.flatnonzero(day.trained[w]):
                if c != src:
                    fit = (day.rate[w, c] / day.rate[w, src], day.rate[w, c])
                    for i2 in ends:
                        if (src, c, i1, i2) not in cand or fit > cand[src, c, i1, i2][0]:
                            cand[src, c, i1, i2] = (fit, w)
        if not cand:
            break
        keys = list(cand)
        trial = np.repeat(cap[None], len(keys), axis=0)
        for b, (src, c, i1, i2) in enumerate(keys):
            w = cand[keys[b]][1]
            before, there = day.at_work[w, i1:i2] * SLOT, day.present[w, i1:i2] * SLOT
            there[0] *= 1 - day._lost(w, i1)
            trial[b, i1:i2, src] -= before * day.rate[w, src]
            trial[b, i1:i2, c] += there * day.rate[w, c]
            if i2 < day.n:
                trial[b, i2, src] -= day.at_work[w, i2] * day._lost(w, i2) * SLOT * day.rate[w, src]
        after = late_hours(day, day.run(np.maximum(trial, 0) * st.pace, st.done, st.i0, st.hours, st.release), st)
        gain = late.sum() - after.sum(axis=1)
        gain[(after > late + MAX_HARM).any(axis=1)] = -np.inf
        b = int(np.argmax(gain))
        if gain[b] < min_gain:
            break
        (src, c, i1, i2), w = keys[b], cand[keys[b]][1]
        helped = int(np.argmax(late - after[b]))
        when, until = day.grid[i1], day.grid[i2] if i2 < day.n else None
        day.move(day.workers[w], when, day.cells[c], until)
        cap, late = day.capacity(), after[b]
        moves.append({"worker_id": day.workers[w], "shift": day.shift[w], "from_department": day.cells[src][0],
                      "from_activity": day.cells[src][1], "to_department": day.cells[c][0], "to_activity": day.cells[c][1],
                      "at": clock(when), "until": clock(until) if until is not None else None,
                      "late_hours_saved": round(float(gain[b]), 1),
                      "helps_cutoff": day.setup.cutoffs[day.due_cut[helped]]["name"]})
    return moves


def _what_if(day: Day, st: State, cap: np.ndarray, late: np.ndarray, i: int, j: int) -> tuple[int | None, bool, int]:
    """More people cell i needs for due point j (None: they would not help), whether the step before it holds it back too,
    and how many people it can lend for the next LOANS[0] hours."""
    k = np.arange(1, MAX_WHAT_IF + 1)
    trial = np.repeat(cap[None], len(k), axis=0)
    people = np.array([day.people(t)[i] for t in range(st.i0, day.n)])
    if late[j] > 0:
        fit = day.trained[:, i]
        one = float(np.median(day.rate[fit if fit.any() else slice(None), i])) * SLOT * st.pace[i]
        trial[:, st.i0:day.due_slot[j], i] += k[:, None] * one
        after = late_hours(day, day.run(trial, st.done, st.i0, st.hours, st.release), st)
        best = after[-1, j]
        held = bool(best > MAX_HARM and day.up[i] >= 0)
        if late[j] - best < 0.2 * late[j]:
            return None, held, 0
        return int(k[np.flatnonzero(after[:, j] <= best + MAX_HARM)[0]]), held, 0
    keep = np.clip(1 - k[:, None] / np.maximum(people, 1), 0, 1)
    span = min(int(LOANS[0] / SLOT), day.n - st.i0)
    trial[:, st.i0:st.i0 + span, i] *= keep[:, :span]
    after = late_hours(day, day.run(trial, st.done, st.i0, st.hours, st.release), st)
    ok = (after <= late + MAX_HARM).all(axis=1) & (k <= people[0])
    return 0, False, int(np.argmin(ok)) if not ok.all() else len(k)


def board(day: Day, st: State) -> list[dict]:
    """One row per department and activity: where it stands, and whether it will make its next cut-off."""
    cap = day.capacity() * st.pace
    path = day.run(cap, st.done, st.i0, st.hours, st.release)
    late = late_hours(day, path, st)
    people = day.people(st.i0)
    plan = day.run(day.capacity(), np.zeros(len(day.cells)), 0, day.hours, day.release)[st.i0]
    per_unit = day.hours / np.maximum(day.units, 1)  # standard hours per unit, at the plan's mix
    rows = []
    for i, (d, a) in enumerate(day.cells):
        row = {"department": d, "activity": a, "flow": day.flow[i], "people": int(people[i]),
               "units_done": int(round(st.done[i] / per_unit[i])), "units_day": int(round(st.hours[i] / per_unit[i])),
               "done_pct": round(100 * float(st.done[i] / st.hours[i]), 1), "plan_pct": round(100 * float(plan[i] / day.hours[i]), 1),
               "pace_pct": round(100 * float(st.pace[i])) if st.expected[i] > 0 else None,
               "status": "done" if st.done[i] >= st.hours[i] * 0.999 else "no cut-off left", "cutoff": None, "due": None,
               "expected_finish": None, "late_units": 0, "extra_people_needed": 0, "can_lend": 0, "waiting_for": None}
        open_ = [j for j in np.flatnonzero((day.due_cell == i) & (day.due_slot > st.i0))
                 if st.done[i] < day.due_share[j] * st.hours[i] - 1e-6]
        if open_:
            # the first cut-off that will be missed, else the one with least time to spare
            finish = {}
            for j in open_:
                hit = np.flatnonzero(path[:, i] >= day.due_share[j] * st.hours[i] - 1e-6)
                finish[j] = float(day.grid[st.i0 + hit[0]]) if len(hit) else None
            slack = {j: day.grid[day.due_slot[j]] - finish[j] if finish[j] is not None else -99.0 for j in open_}
            bad = [j for j in open_ if late[j] > max(0.5, 0.02 * day.due_share[j] * st.hours[i])]
            j = bad[0] if bad else min(open_, key=lambda j: slack[j])
            extra, held, spare = _what_if(day, st, cap, late, i, j)
            row |= {"status": "late" if bad else "tight" if slack[j] < 0.5 else "on track",
                    "cutoff": day.setup.cutoffs[day.due_cut[j]]["name"], "due": clock(day.grid[day.due_slot[j]]),
                    "expected_finish": clock(finish[j]) if finish[j] is not None else None,
                    "late_units": int(round(late[j] / per_unit[i])) if bad else 0,
                    "extra_people_needed": extra if bad else 0, "can_lend": spare}
            if bad and held:
                row["waiting_for"] = day.cells[day.up[i]][1]
        elif st.done[i] >= st.hours[i] * 0.999:
            row["can_lend"] = int(people[i])
        rows.append(row)
    return rows


def hourly_plan(day: Day) -> pd.DataFrame:
    """People and cumulative target units per hour, department and activity, for the day as it is staffed."""
    path = day.run(day.capacity(), np.zeros(len(day.cells)), 0, day.hours, day.release)
    rows = []
    for t in range(0, day.n, int(1 / SLOT)):
        end = min(t + int(1 / SLOT), day.n)
        now = day.people(t)
        for i, (d, a) in enumerate(day.cells):
            rows.append({"hour": clock(day.grid[t]), "department": d, "activity": a, "people": int(now[i]),
                         "units_this_hour": int(round((path[end, i] - path[t, i]) / day.hours[i] * day.units[i])),
                         "units_by_end_of_hour": int(round(path[end, i] / day.hours[i] * day.units[i]))})
    return pd.DataFrame(rows)
