"""Intraday pace check: are we on track this hour, and if not, who moves?"""

from __future__ import annotations

import pandas as pd


def pace(summary: pd.DataFrame, done_hours: dict[str, float], hour: float, shift_hours: float = 8.0) -> pd.DataFrame:
    """Compare standard hours of work done so far with a straight-line plan.

    done_hours: standard hours completed per activity (units done x min/unit / 60).
    hour: hours elapsed in the shift.
    """
    frac = min(max(hour / shift_hours, 0.0), 1.0)
    rows = []
    for r in summary.itertuples(index=False):
        expected = r.workload_hours * frac
        done = float(done_hours.get(r.activity, 0.0))
        rate = done / hour if hour > 0 else 0.0
        projected = done + rate * (shift_hours - hour)
        gap = projected - r.workload_hours
        rows.append({"activity": r.activity, "expected_hours": round(expected, 2),
                     "done_hours": round(done, 2),
                     "pace_pct": round(100 * done / expected, 1) if expected else None,
                     "projected_gap_hours": round(gap, 2),
                     "people_on_it": r.headcount})
    return pd.DataFrame(rows)


def suggest_moves(p: pd.DataFrame, assignments: pd.DataFrame, roster: pd.DataFrame,
                  hours_left: float, threshold_hours: float = 1.0) -> list[dict]:
    """Move trained people from activities that will finish early to ones that will not."""
    skills = dict(zip(roster["worker_id"], roster["skills"].str.split(";")))
    ahead = p[p["projected_gap_hours"] > threshold_hours].sort_values("projected_gap_hours", ascending=False)
    behind = p[p["projected_gap_hours"] < -threshold_hours].sort_values("projected_gap_hours")
    moves, moved = [], set()
    for b in behind.itertuples(index=False):
        need = -b.projected_gap_hours
        for a in ahead.itertuples(index=False):
            spare = a.projected_gap_hours
            for w in assignments[assignments["activity"] == a.activity].itertuples(index=False):
                if need <= 0 or spare <= 0:
                    break
                if w.worker_id in moved or b.activity not in skills[w.worker_id]:
                    continue
                gain = hours_left * 0.85
                moves.append({"worker_id": w.worker_id, "from": a.activity, "to": b.activity,
                              "reason": f"{a.activity} projected {spare:.1f}h ahead, "
                                        f"{b.activity} projected {need:.1f}h behind"})
                moved.add(w.worker_id)
                need -= gain
                spare -= gain
    return moves
