"""Volume forecast: day-of-week profile times recent level, on the days the site is open.

Deliberately simple and explainable. Swap in a better model once you can show
it beats this baseline in a backtest (see ``backtest``). Five rules sit around it:

- Closed days get zero. A day is closed when calendar.csv says so, or when the site
  worked on fewer than a quarter of the same weekdays in the window (weeks with no work at all are not counted).
- A department and SKU class with no orders on an open day counts as zero, not as missing.
- Promotions and holidays named in calendar.csv get their own factor, learned from how
  past days with that name compared with ordinary days of the same weekday.
- The last 2 weeks pull the forecast up or down only as far as that has helped lately.
- A day far outside the usual for its weekday (a tenfold typing error) is reported and
  left out until calendar.csv confirms it.

Only days before the target date are ever used.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

GROUP = ["department", "sku_class"]
FLOWS = ["inbound_units", "outbound_units"]
TASKS = {"inbound_tasks": "inbound_units", "outbound_tasks": "outbound_units"}  # optional: how many tasks the units came in

HIGH, LOW = 5.0, 0.1      # times the usual same-weekday volume that count as suspect
MIN_USUAL = 20            # below this many units a day, swings are normal
SPAN = 56                 # days either side used to judge what is usual
TREND_DAYS = 56           # days replayed to decide how far to follow the recent level
TRUST = (0.0, 0.25, 0.5, 0.75, 1.0)
DOW = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def read_calendar(cal: pd.DataFrame | None) -> dict[pd.Timestamp, dict]:
    """calendar.csv rows (date, optional closed yes/no, optional event) as {date: {closed, event}}."""
    if cal is None or cal.empty:
        return {}
    if "date" not in cal.columns:
        raise ValueError("calendar.csv needs a date column (and closed and/or event)")
    dates = pd.to_datetime(cal["date"], errors="coerce", format="mixed")
    if dates.isna().any():
        raise ValueError(f"calendar.csv has {int(dates.isna().sum())} unreadable dates")
    words = {"yes": True, "true": True, "1": True, "1.0": True, "no": False, "false": False, "0": False, "0.0": False, "": None}
    out: dict[pd.Timestamp, dict] = {}
    for i, d in enumerate(dates):
        text = {c: "" if c not in cal.columns or pd.isna(cal[c].iloc[i]) else str(cal[c].iloc[i]).strip()
                for c in ("closed", "event")}
        if text["closed"].lower() not in words:
            raise ValueError(f"calendar.csv: closed must be yes or no, got '{text['closed']}' on {d.date()}")
        if d.normalize() in out:
            raise ValueError(f"calendar.csv has two rows for {d.date()}; use one row per date")
        out[d.normalize()] = {"closed": words[text["closed"].lower()], "event": text["event"].lower() or None}
    return out


class History:
    """Volumes as (day x group) arrays, built once and reused for many target dates."""

    def __init__(self, volumes: pd.DataFrame, calendar: pd.DataFrame | None = None):
        self.tasks = [t for t in TASKS if t in volumes.columns and volumes[t].notna().all()]
        v = volumes[GROUP + FLOWS + self.tasks].assign(date=pd.to_datetime(volumes["date"]))
        if v.empty:
            raise ValueError("volumes.csv has no rows")
        self.calendar = read_calendar(calendar)
        self.days = pd.date_range(v["date"].min(), v["date"].max(), freq="D")
        g = v.groupby(["date"] + GROUP)[FLOWS + self.tasks].sum().reset_index()
        self.groups = g[GROUP].drop_duplicates().sort_values(GROUP).reset_index(drop=True)
        col = pd.MultiIndex.from_frame(self.groups).get_indexer(pd.MultiIndex.from_frame(g[GROUP]))
        row = (g["date"] - self.days[0]).dt.days.to_numpy()
        shape = (len(self.days), len(self.groups))
        self.units = {}
        for f in FLOWS + self.tasks:
            self.units[f] = np.zeros(shape)
            self.units[f][row, col] = g[f].to_numpy(float)
        self.first = np.full(shape[1], shape[0])
        np.minimum.at(self.first, col, row)
        cal = [self.calendar.get(d, {}) for d in self.days]
        self.event = np.array([c.get("event") or "" for c in cal], dtype=object)
        self.confirmed = np.array([bool(c.get("event")) or c.get("closed") is False for c in cal])
        self.open = (sum(self.units[f].sum(1) for f in FLOWS) > 0) & np.array([c.get("closed") is not True for c in cal])
        self.dow = self.days.day_of_week.to_numpy()
        self.dept = self.groups["department"].to_numpy()
        self.by_dept = {f: {d: self.units[f][:, self.dept == d].sum(1) for d in np.unique(self.dept)}
                        for f in FLOWS + self.tasks}

    def position(self, date) -> int:
        """How many days of history lie before `date`."""
        return int(np.clip((pd.Timestamp(date) - self.days[0]).days, 0, len(self.days)))

    def suspects(self, n: int | None = None, last_days: int = SPAN + 1) -> list[dict]:
        """Department-days in the last_days before position n that are far from their weekday's usual."""
        n = len(self.days) if n is None else n
        out = []
        for f in FLOWS:
            for dept, x in self.by_dept[f].items():
                for i in range(max(0, n - last_days), n):
                    if x[i] <= 0 or self.confirmed[i]:
                        continue
                    near = np.arange(i % 7, n, 7)
                    near = near[(np.abs(near - i) <= SPAN) & (near != i)]
                    near = near[self.open[near] & (x[near] > 0) & (self.event[near] == "")]
                    if len(near) < 4:
                        continue
                    usual = float(np.median(x[near]))
                    if usual >= MIN_USUAL and not LOW <= x[i] / usual <= HIGH:
                        out.append({"date": self.days[i].date().isoformat(), "department": dept, "flow": f,
                                    "units": float(x[i]), "usual": usual, "ratio": round(x[i] / usual, 2)})
        return out

    def _factor(self, x: np.ndarray, event: str, n: int) -> tuple[float | None, int]:
        """Median of (event day / usual same weekday just before it), and how many event days it rests on."""
        r = []
        for i in np.flatnonzero((self.event[:n] == event) & self.open[:n]):
            near = np.arange(i - 7, max(-1, i - SPAN - 1), -7)
            near = near[self.open[near] & (self.event[near] == "")] if len(near) else near
            base = float(np.median(x[near])) if len(near) >= 2 else 0.0
            if base > 0:
                r.append(x[i] / base)
        return (float(np.median(r)), len(r)) if r else (None, 0)

    def event_factors(self, event: str, f: str, n: int) -> tuple[np.ndarray | None, int]:
        """One factor per group: the department's own with 4 or more past days, else the whole site's."""
        site, days = self._factor(self.units[f].sum(1), event, n)
        if site is None:
            return None, 0
        out = np.full(len(self.dept), site)
        for d, x in self.by_dept[f].items():
            own, k = self._factor(x, event, n)
            if k >= 4:
                out[self.dept == d] = own
        return out, days


def trend_trust(total: np.ndarray, is_open: np.ndarray, last: int, weeks: int = 8) -> float:
    """How far to follow the last 2 weeks, 0 (ignore them) to 1 (fully).

    Replays the last TREND_DAYS days on the site total and keeps the strength with the smallest miss.
    On steady sites 2 weeks of recent orders are mostly noise; on growing ones they are signal.
    """
    real, base, ratio = [], [], []
    seen = total[is_open & (total > 0)]
    is_open = is_open & (total <= HIGH * np.median(seen)) if len(seen) else is_open  # old typing errors
    for i in range(max(0, last - TREND_DAYS + 1), last + 1):
        past = np.arange(max(0, i - 7 * weeks), i)
        past = past[is_open[past] & (total[past] > 0)]
        same, near = past[(i - past) % 7 == 0], past[past >= i - 14]
        if is_open[i] and total[i] > 0 and len(same) >= 4 and len(near):
            real.append(total[i])
            base.append(total[same].mean())
            ratio.append(np.clip(total[near].mean() / total[past].mean(), 0.7, 1.3))
    if len(real) < 14:
        return 1.0
    miss = [np.abs(np.array(base) * np.array(ratio) ** a - real).sum() for a in TRUST]
    return TRUST[int(np.argmin(miss))]


def forecast(volumes: pd.DataFrame | History, target_date: str, weeks: int = 8,
             calendar: pd.DataFrame | None = None) -> pd.DataFrame:
    """Units (and tasks, when volumes has them) per department and SKU class for one day. ``.attrs`` holds ``closed`` and ``notes``."""
    h = volumes if isinstance(volumes, History) else History(volumes, calendar)
    target = pd.Timestamp(target_date).normalize()
    n = h.position(target)
    if n == 0 or not h.open[:n].any():
        raise ValueError(f"No history before {target_date}")
    last = int(np.flatnonzero(h.open[:n])[-1])
    win = np.arange(max(0, last - 7 * weeks), last + 1)
    same = win[h.dow[win] == target.day_of_week]
    plan = h.calendar.get(target, {})
    name, notes, closed = DOW[target.day_of_week], [], False
    # a week with no work at all (a refit, a shutdown) says nothing about which weekdays are worked
    counted = [i for i in same if h.open[max(0, i - 3):min(n, i + 4)].any()]
    worked = int(h.open[same].sum())
    if plan.get("closed") is True:
        closed = True
        notes.append(f"{target.date()} is marked closed in calendar.csv, so nobody is planned")
    elif plan.get("closed") is None and len(counted) >= 4 and worked < len(counted) / 4:
        closed = True
        notes.append(f"the site worked on {worked} of the last {len(counted)} {name}s, so {target.date()} is planned as closed; "
                     "if it is open, add the date to calendar.csv with closed = no")

    # groups seen in the window; before a group's first day it is unknown, after it no row means zero
    active = np.flatnonzero((h.first <= last) & (sum(h.units[f][win].sum(0) for f in FLOWS) > 0))
    out = h.groups.iloc[active].reset_index(drop=True)
    out.insert(0, "date", target.date().isoformat())
    wopen = win[h.open[win]]
    sopen = same[h.open[same]]
    recent = wopen[wopen > last - 14]
    learn = np.arange(max(0, last - 7 * weeks - TREND_DAYS), last + 1)
    learn = learn[h.open[learn]]
    bad = [] if closed else h.suspects(n)
    event = plan.get("event")
    for f in FLOWS + h.tasks:
        if closed:
            out[f] = 0
            continue
        x = h.units[f][:n].copy()
        x[np.arange(n)[:, None] < h.first[None, :]] = np.nan
        for b in bad:
            if b["flow"] == TASKS.get(f, f):
                x[(pd.Timestamp(b["date"]) - h.days[0]).days, h.dept == b["department"]] = np.nan
        for e in {e for e in h.event[learn] if e}:   # bring event days back to an ordinary day first
            k, _ = h.event_factors(e, f, n)
            days = learn[h.event[learn] == e]
            x[days] = np.nan if k is None or (k < 0.05).any() else x[days] / k
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            level = np.nanmean(x[wopen], axis=0)
            day = np.nanmean(x[sopen], axis=0) if len(sopen) else np.full_like(level, np.nan)
            ratio = np.nanmean(x[recent], axis=0) / level
        if np.isnan(level).all():                    # every day in the window was an event or suspect
            level = h.units[f][wopen].mean(axis=0)
        day = np.where(np.isfinite(day), day, level)
        # Recent level: last 2 weeks vs whole window, to catch a trend, trusted as far as it has been right lately
        trust = trend_trust(np.nansum(x, axis=1), h.open[:n], last, weeks)
        y = np.nan_to_num(day) * np.clip(np.where(np.isfinite(ratio), ratio, 1.0), 0.7, 1.3) ** trust
        if event:
            k, days = h.event_factors(event, f, n)
            if k is not None:
                y = y * k
                total = np.nan_to_num(day)[active]
                if total.sum() > 0 and f in FLOWS:
                    notes.append(f"{event}: {f.split('_')[0]} x{np.average(k[active], weights=total):.2f} "
                                 f"on an ordinary {name}, learned from {days} past day(s)")
            elif h.units[f][win].any() and f in FLOWS:
                notes.append(f"no past '{event}' day with usable history, so {f.split('_')[0]} is planned as an ordinary {name}")
        out[f] = np.round(y[active]).astype(int)
    out.attrs.update({"closed": closed, "notes": notes})
    return out


def suspect_messages(suspects: list[dict]) -> list[str]:
    return [f"volumes.csv {s['date']}: {s['department']} {s['flow'].split('_')[0]} is {s['units']:,.0f} units, "
            f"{s['ratio']:g}x the usual {s['usual']:,.0f} for a {DOW[pd.Timestamp(s['date']).day_of_week]}. "
            "Left out of the forecast. Fix the number or, if it is real, name the day in calendar.csv"
            for s in suspects]


def backtest(volumes: pd.DataFrame, last_days: int = 21, calendar: pd.DataFrame | None = None) -> dict:
    """Walk forward over the last N days and report the daily error by flow."""
    h = History(volumes, calendar)
    dates = [d.date().isoformat() for d in h.days[h.open]][1:][-last_days:]  # the first day has no history
    errs = {f: [] for f in FLOWS}
    for d in dates:
        fc = forecast(h, d)
        for f in FLOWS:
            a = h.units[f][h.position(d)].sum()
            if a > 0:
                errs[f].append(abs(fc[f].sum() / a - 1))
    return {f"{f}_mape_pct": round(100 * float(np.mean(e)), 2) for f, e in errs.items() if e}
