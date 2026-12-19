"""Standards engine: minutes per unit by activity, department and SKU class.

Raw cell averages are noisy when a cell has few tasks (for example "bulky"
items in "Home Goods"). This module uses partial pooling: each cell estimate
is pulled toward its parent (the same activity and SKU class across all
departments) by an amount that depends on how much data the cell has.

    estimate = w * cell_rate + (1 - w) * parent_rate,   w = n / (n + k)

k is estimated from the data (within-cell noise divided by between-cell
spread), so cells with plenty of tasks keep their own rate and sparse cells
borrow strength from their neighbours.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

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
    sigma2 = float(np.nanmedian(m["log_var"]))
    dev = np.log(m["rate"] / m["parent_rate"])
    tau2 = max(float(np.var(dev)) - float(np.mean(sigma2 / m["tasks"])), 1e-4)
    return float(np.clip(sigma2 / tau2, 1.0, 500.0))


def estimate_standards(tasks: pd.DataFrame, k: float | None = None) -> pd.DataFrame:
    """Return one row per (activity, department, sku_class) with a pooled rate."""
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
    m["source"] = np.where(m["weight"] >= 0.8, "own data", "pooled with other departments")
    m["k"] = k
    cols = KEYS + ["tasks", "units", "rate", "parent_rate", "weight", "min_per_unit", "source", "k"]
    return m[cols].rename(columns={"rate": "raw_min_per_unit"}).round(4)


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
