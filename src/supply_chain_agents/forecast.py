"""Volume forecast: day-of-week profile times recent level.

Deliberately simple and explainable. Swap in a better model once you can show
it beats this baseline in a backtest (see ``backtest``).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

GROUP = ["department", "sku_class"]
FLOWS = ["inbound_units", "outbound_units"]


def forecast(volumes: pd.DataFrame, target_date: str, weeks: int = 8) -> pd.DataFrame:
    v = volumes.copy()
    v["date"] = pd.to_datetime(v["date"])
    target = pd.Timestamp(target_date)
    hist = v[v["date"] < target]
    if hist.empty:
        raise ValueError(f"No history before {target_date}")
    hist = hist[hist["date"] >= hist["date"].max() - pd.Timedelta(weeks=weeks)]
    hist = hist.assign(dow=hist["date"].dt.day_of_week)
    same_day = hist[hist["dow"] == target.day_of_week]
    # Short or gappy history: fall back to the plain average of the window.
    dow_mean = (same_day if not same_day.empty else hist).groupby(GROUP)[FLOWS].mean()
    # Recent level: last 2 weeks vs whole window, to catch a trend.
    recent = hist[hist["date"] > hist["date"].max() - pd.Timedelta(days=14)]
    ratio = (recent.groupby(GROUP)[FLOWS].mean() / hist.groupby(GROUP)[FLOWS].mean()).clip(0.7, 1.3)
    out = (dow_mean * ratio.reindex(dow_mean.index).fillna(1.0)).round().astype(int).reset_index()
    out.insert(0, "date", target.date().isoformat())
    return out


def backtest(volumes: pd.DataFrame, last_days: int = 21) -> dict:
    """Walk forward over the last N days and report the daily error by flow."""
    all_dates = sorted(pd.to_datetime(volumes["date"]).dt.date.unique())
    dates = all_dates[1:][-last_days:]  # the first day has no history to forecast from
    errs = {f: [] for f in FLOWS}
    for d in dates:
        fc = forecast(volumes, d.isoformat()).set_index(GROUP)
        act = volumes[volumes["date"] == d.isoformat()].set_index(GROUP)
        for f in FLOWS:
            a, p = act[f].sum(), fc[f].reindex(act.index).fillna(0).sum()
            if a > 0:
                errs[f].append(abs(p / a - 1))
    return {f"{f}_mape_pct": round(100 * float(np.mean(e)), 2) for f, e in errs.items() if e}
