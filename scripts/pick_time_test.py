"""Real pick times: do standards by SKU beat one average for the site? Rebuilds the table in docs/standards.md.

    git clone https://github.com/samrabehic/wms-picking-time-prediction-dataset-results
    python scripts/pick_time_test.py wms-picking-time-prediction-dataset-results/picking_items_data.csv

68,187 pick tasks from a real warehouse, 206 articles, no dates and no departments. So the test hides
one fifth of the tasks at a time, learns on the rest, and compares hours over blocks of up to 400
hidden tasks from 20 random articles: a morning with its own mix of goods. The data is not in this
repository.
"""

import sys

import numpy as np
import pandas as pd

from supply_chain_agents.standards_test import METHODS, predict

BLOCKS, ARTICLES, TASKS, FOLDS = 200, 20, 400, 5


def main(path: str, longest_min: float = 30.0) -> None:
    d = pd.read_csv(path)
    d = d[(d["quantity"] > 0) & (d["total_duration"] <= longest_min * 60)].reset_index(drop=True)
    t = pd.DataFrame({"activity": "picking", "department": "All", "sku_class": d["article"],
                      "units": d["quantity"], "minutes": d["total_duration"] / 60})
    # identical rows always land in the same fold, so none is learned and tested at once
    row_id = (pd.util.hash_pandas_object(d, index=False) % 100_003).to_numpy().astype(int)
    fold = np.random.default_rng(0).permutation(100_003)[row_id] % FOLDS
    rng = np.random.default_rng(1)
    gaps = []
    for f in range(FOLDS):
        test = t[fold == f].reset_index(drop=True)
        p = predict(t[fold != f], test)
        rows = test.groupby("sku_class").indices
        for _ in range(BLOCKS):
            some = np.concatenate([rows[a] for a in rng.choice(list(rows), ARTICLES, replace=False)])
            some = rng.choice(some, min(TASKS, len(some)), replace=False)
            gaps.append(p.iloc[some].sum() / test["minutes"].iloc[some].sum() - 1)
    g = pd.DataFrame(gaps).drop(columns="department")  # the data has one department
    print(f"{len(t):,} tasks up to {longest_min:g} min, {len(g):,} blocks\n")
    print("| how the standard is written | average miss on hours | blocks within 10% | bias |\n|---|---:|---:|---:|")
    for m in g:
        print(f"| {METHODS[m]} | {100 * g[m].abs().mean():.1f}% | {100 * (g[m].abs() <= 0.1).mean():.0f}% | {100 * g[m].mean():+.1f}% |")
    size = pd.cut(t["units"], [0, 6, 12, 24, 48, 96, np.inf], labels=["1-6", "7-12", "13-24", "25-48", "49-96", "97+"])
    print("\n| units in the pick | tasks | median seconds |\n|---|---:|---:|")
    for k, s in (t["minutes"] * 60).groupby(size, observed=True):
        print(f"| {k} | {len(s):,} | {s.median():.0f} |")


if __name__ == "__main__":
    main(sys.argv[1], *(float(x) for x in sys.argv[2:3]))
