"""Build calendar.csv from a country's public holidays, and find quiet days nobody has named.

The forecast learns what a named day does to volume, but only if the day is named. A warehouse
that drops to a quarter of its orders on public holidays looks like noise until it is.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import forecast, workspace

QUIET = 0.6            # below this share of the usual same weekday, a day counts as quiet
COLUMNS = ["date", "closed", "event"]


def quiet_days(volumes: pd.DataFrame, calendar: pd.DataFrame | None = None, last_days: int = 365) -> list[dict]:
    """Days in the last `last_days` whose site total was far below their weekday's usual and that have no event."""
    h = forecast.History(volumes, calendar)
    total = sum(h.units[f].sum(1) for f in forecast.FLOWS)
    working = _working_weekdays(h, total)
    out = []
    for i in range(max(0, len(total) - last_days), len(total)):
        if h.dow[i] not in working or h.event[i] or h.confirmed[i] or h.calendar.get(h.days[i], {}).get("closed"):
            continue
        near = np.arange(i % 7, len(total), 7)
        near = near[(np.abs(near - i) <= forecast.SPAN) & (near != i)]
        near = near[h.open[near] & (h.event[near] == "")]
        usual = float(np.median(total[near])) if len(near) >= 4 else 0.0
        if usual >= forecast.MIN_USUAL and total[i] < QUIET * usual:
            out.append({"date": h.days[i].date().isoformat(), "units": float(total[i]), "usual": usual,
                        "share_of_usual": round(total[i] / usual, 2)})
    return out


def _working_weekdays(h: forecast.History, total: np.ndarray) -> set[int]:
    """Weekdays with a normal amount of work: a holiday on a day the site hardly runs teaches nothing."""
    med = {k: float(np.median(total[h.dow == k])) if (h.dow == k).any() else 0.0 for k in range(7)}
    return {k for k, m in med.items() if m > 0 and m >= 0.25 * max(med.values())}


def parse_period(text: str) -> tuple[str, tuple[int, int], tuple[int, int]]:
    """'year_end=12-29:01-03' as (name, (12, 29), (1, 3)). One day: 'inventory=06-30'."""
    name, eq, span = text.partition("=")
    a, _, b = span.partition(":")
    try:
        ends = [tuple(int(x) for x in p.split("-")) for p in (a, b or a)]
        for m, d in ends:
            pd.Timestamp(2024, m, d)          # a leap year, so 02-29 is allowed
    except (ValueError, TypeError):
        ends = []
    if not eq or not name.strip() or not ends:
        raise ValueError(f"write periods as name=MM-DD:MM-DD, for example year_end=12-29:01-03, not '{text}'")
    return name.strip().lower(), ends[0], ends[1]


def build(volumes: pd.DataFrame, country: str | None = None, periods: list[str] | None = None,
          month_start: bool = False, by_name: bool = False, days_ahead: int = 400,
          existing: pd.DataFrame | None = None) -> pd.DataFrame:
    """Calendar rows from the first day of history to `days_ahead` past the last. Existing rows always win."""
    h = forecast.History(volumes)
    working = _working_weekdays(h, sum(h.units[f].sum(1) for f in forecast.FLOWS))
    days = [d for d in pd.date_range(h.days[0], h.days[-1] + pd.Timedelta(days=days_ahead)) if d.day_of_week in working]
    names: dict[pd.Timestamp, str] = {}
    if country:
        import holidays
        try:
            hol = holidays.country_holidays(country.upper(), years=range(days[0].year, days[-1].year + 1), language="en_US")
        except NotImplementedError:
            raise ValueError(f"no public holidays known for '{country}'; use a two-letter code such as IN, JP or US") from None
        names = {d: (hol[d.date()].lower() if by_name else "public_holiday") for d in days if d.date() in hol}
    for name, a, b in (parse_period(p) for p in periods or []):
        for d in days:
            md = (d.month, d.day)
            if (a <= md <= b) if a <= b else (md >= a or md <= b):
                names[d] = name
    kept = existing if existing is not None else pd.DataFrame(columns=COLUMNS)
    kept = kept.reindex(columns=COLUMNS).fillna("")
    taken = set(forecast.read_calendar(kept))
    if month_start:
        seen = set()
        for d in days:
            month = (d.year, d.month)
            # the first month may start mid-month, so its first day in the data is not a month start
            if month not in seen and d not in names and d not in taken:
                seen.add(month)
                if d.day <= 14:
                    names[d] = "month_start"
    new = pd.DataFrame([{"date": d.date().isoformat(), "closed": "", "event": n}
                        for d, n in names.items() if d not in taken], columns=COLUMNS)
    out = pd.concat([kept, new], ignore_index=True)
    return out.iloc[pd.to_datetime(out["date"], format="mixed").argsort(kind="stable")].reset_index(drop=True)


def run(country: str | None = None, periods: list[str] | None = None, month_start: bool = False,
        by_name: bool = False) -> dict:
    """Add rows to the workspace calendar.csv and say what they explain. With no options, only reports."""
    volumes, before = workspace.load("volumes.csv"), workspace.calendar()
    after = before
    if country or periods or month_start:
        after = build(volumes, country, periods, month_start, by_name, existing=before)
        workspace.save(after, "calendar.csv")
    h = forecast.History(volumes, after)
    learned = []
    for e in sorted({e for e in h.event if e}):
        for f in forecast.FLOWS:
            k, n = h._factor(h.units[f].sum(1), e, len(h.days))
            if k is not None:
                learned.append({"event": e, "flow": f.split("_")[0], "times_ordinary_day": round(k, 2), "past_days": n})
    return {"quiet_days_without_a_name_before": len(quiet_days(volumes, before)),
            "quiet_days_without_a_name": quiet_days(volumes, after), "learned": learned,
            "rows_added": (0 if after is None else len(after)) - (0 if before is None else len(before)),
            "file": str(workspace.path("calendar.csv")) if after is not None else None}
