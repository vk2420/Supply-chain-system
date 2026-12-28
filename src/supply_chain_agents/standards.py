"""Standards engine: minutes per unit by activity, department and SKU class.

Raw cell averages are noisy when a cell has few tasks (for example "bulky"
items in "Home Goods"). This module uses partial pooling: each cell estimate
is pulled toward its parent (the same activity and SKU class across all
departments) by an amount that depends on how much data the cell has.

    estimate = w * cell_rate + (1 - w) * parent_rate,   w = n / (n + k)

k is estimated from the data (within-cell noise divided by between-cell
spread), so cells with plenty of tasks keep their own rate and sparse cells
borrow strength from their neighbours.

Two ways of writing the same standard
-------------------------------------
Walking to a location, scanning and confirming take about the same time for 6
units as for 24. So each cell also gets a two-part standard:

    minutes = min_per_task x tasks + min_per_extra_unit x units

The planner uses it whenever volumes.csv says how many tasks (order lines,
pallets) the units come in, and `min_per_unit` when it does not. If handling
really is proportional to units, min_per_task comes out near zero and the two
agree. See docs/standards.md for the test on real pick times.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import worklog

KEYS = ["activity", "department", "sku_class"]
PARENT = ["activity", "sku_class"]


def _cell_stats(tasks: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    t = tasks[(tasks["units"] > 0) & (tasks["minutes"] > 0)].copy()
    t["log_rate"] = np.log(t["minutes"] / t["units"])
    g = t.groupby(keys)
    out = g.agg(
        tasks=("units", "size"),
        units=("units", "sum"),
        minutes=("minutes", "sum"),
        log_var=("log_rate", "var"),
    ).reset_index()
    out["rate"] = out["minutes"] / out["units"]
    return out


def estimate_k(cells: pd.DataFrame, parents: pd.DataFrame) -> float:
    """Method-of-moments ratio sigma^2 / tau^2, floored to stay sensible."""
    m = cells.merge(parents[PARENT + ["rate"]].rename(columns={"rate": "parent_rate"}), on=PARENT)
    if m["log_var"].isna().all():  # no cell has two tasks, so nothing to estimate the noise from
        return 20.0
    sigma2 = float(np.nanmedian(m["log_var"]))
    dev = np.log(m["rate"] / m["parent_rate"])
    tau2 = max(float(np.var(dev)) - float(np.mean(sigma2 / m["tasks"])), 1e-4)
    return float(np.clip(sigma2 / tau2, 1.0, 500.0))


def _line(count: np.ndarray, units: np.ndarray, minutes: np.ndarray, scale: np.ndarray) -> tuple[float, float]:
    """Least squares for minutes = scale x (a x tasks + b x units), a and b not below zero.

    Rows are weighted by 1 / units, so a few very large tasks do not decide the line."""
    w = 1.0 / np.maximum(units, 1.0)
    x1, x2 = scale * count, scale * units
    s11, s12, s22 = (w * x1 * x1).sum(), (w * x1 * x2).sum(), (w * x2 * x2).sum()
    t1, t2 = (w * x1 * minutes).sum(), (w * x2 * minutes).sum()
    det = s11 * s22 - s12 * s12
    a, b = ((s22 * t1 - s12 * t2) / det, (s11 * t2 - s12 * t1) / det) if det > 1e-9 * s11 * s22 else (0.0, t2 / s22)
    if a < 0:
        a, b = 0.0, t2 / s22
    if b < 0:
        a, b = t1 / s11, 0.0
    return float(a), float(b)


def two_part(tasks: pd.DataFrame, k: float) -> pd.DataFrame:
    """min_per_task and min_per_extra_unit per cell: one line per activity, times how slow the cell is.

    The cell's multiplier is pooled like min_per_unit: toward the same SKU class in other departments,
    and that one toward the whole activity. Totals are kept: over the log, each activity's standard
    minutes add up to the minutes worked.
    """
    t = tasks.assign(count=worklog.counts(tasks))
    t = t.loc[(t["units"] > 0) & (t["minutes"] > 0), KEYS + ["count", "units", "minutes"]]
    rows = []
    for _, g in t.groupby("activity"):
        cell = g.groupby(KEYS).ngroup().to_numpy()
        cells = g[KEYS].drop_duplicates().sort_values(KEYS)
        parent = pd.factorize(cells["sku_class"])[0]
        c, u, y = (g[x].to_numpy(float) for x in ("count", "units", "minutes"))
        n = np.bincount(cell)
        worked, n_parent = np.bincount(cell, y), np.bincount(parent, n)
        m = np.ones(len(cells))
        for _ in range(8):
            a, b = _line(c, u, y, m[cell])
            base = np.bincount(cell, a * c + b * u)
            top = np.bincount(parent, worked) / np.bincount(parent, base)
            overall = worked.sum() / base.sum()
            # how far to trust a SKU class against the whole activity: noise within / spread between
            noise = float(np.var(y / (a * c + b * u) / top[parent][cell]))
            spread = max(float(np.var(top / overall)) - noise * float(np.mean(1 / n_parent)), 1e-4)
            k_top = np.clip(noise / spread, 1.0, 500.0)
            top = (n_parent * top + k_top * overall) / (n_parent + k_top)
            m = (n * worked / base + k * top[parent]) / (n + k)
            m *= worked.sum() / (m * base).sum()
        rows.append(cells.assign(min_per_task=a * m, min_per_extra_unit=b * m))
    return pd.concat(rows, ignore_index=True)


def estimate_standards(tasks: pd.DataFrame, k: float | None = None,
                       flows: dict[str, str] | None = None) -> pd.DataFrame:
    """Return one row per (activity, department, sku_class) with a pooled rate.

    flows: pass it only when the log holds every task (worklog.is_complete). Then each cell also says
    how many of its flow's units and tasks the activity handles."""
    cells = _cell_stats(tasks, KEYS)
    parents = _cell_stats(tasks, PARENT)
    if k is None:
        k = estimate_k(cells, parents)
    m = cells.merge(
        parents[PARENT + ["rate", "tasks"]].rename(
            columns={"rate": "parent_rate", "tasks": "parent_tasks"}
        ),
        on=PARENT,
    )
    m["weight"] = m["tasks"] / (m["tasks"] + k)
    m["min_per_unit"] = m["weight"] * m["rate"] + (1 - m["weight"]) * m["parent_rate"]
    m["source"] = np.where((m["weight"] >= 0.8) | (m["tasks"] == m["parent_tasks"]), "own data", "pooled with other departments")
    m["k"] = k
    m = m.merge(two_part(tasks, k), on=KEYS)
    cols = KEYS + ["tasks", "units", "rate", "parent_rate", "weight", "min_per_unit", "source", "k",
                   "min_per_task", "min_per_extra_unit"]
    if flows:
        m = m.merge(worklog.flow_shares(tasks, flows), on=KEYS, how="left")
        cols += ["units_per_flow_unit", "tasks_per_flow_task"]
    return m[cols].rename(columns={"rate": "raw_min_per_unit"}).round(dict.fromkeys(["min_per_task", "min_per_extra_unit"], 6)
                                                                | dict.fromkeys(["rate", "raw_min_per_unit", "parent_rate", "weight", "min_per_unit",
                                                                                 "k", "units_per_flow_unit", "tasks_per_flow_task"], 4))


def grade(standards: pd.DataFrame, truth: pd.DataFrame) -> dict:
    """Compare raw and pooled estimates with the hidden truth (synthetic data only)."""
    m = standards.merge(truth, on=KEYS)
    raw_err = (m["raw_min_per_unit"] / m["true_min_per_unit"] - 1).abs()
    pooled_err = (m["min_per_unit"] / m["true_min_per_unit"] - 1).abs()
    sparse = m["tasks"] < 100
    return {
        "cells": int(len(m)),
        "raw_mape_pct": round(100 * float(raw_err.mean()), 2),
        "pooled_mape_pct": round(100 * float(pooled_err.mean()), 2),
        "sparse_cells": int(sparse.sum()),
        "sparse_raw_mape_pct": round(100 * float(raw_err[sparse].mean()), 2) if sparse.any() else None,
        "sparse_pooled_mape_pct": round(100 * float(pooled_err[sparse].mean()), 2) if sparse.any() else None,
        "worst_cells": m.assign(err_pct=(100 * pooled_err).round(1))
        .sort_values("err_pct", ascending=False)
        .head(5)[KEYS + ["tasks", "min_per_unit", "true_min_per_unit", "err_pct"]]
        .to_dict("records"),
    }
