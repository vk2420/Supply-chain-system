"""Do slow-seller ("cut") rules pick SKUs that stay slow? A check on FreshRetailNet-50K.

    python scripts/qcom_cut_rules.py train.parquet eval.parquet

For two origins (day 34 and day 62), every rule looks only at the days before the
origin; the outcome is the next 28 days of recovered demand per SKU. A cut call
is only useful if the SKUs it flags stay slow. On this data none of the rules
did: most flagged SKUs grew, more often than SKUs in general, which is why the
quick commerce scorecard has no cut call (see docs/quick-commerce.md).
"""

from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from supply_chain_agents import qcom, qcom_data
from supply_chain_agents.qcom_data import Panel

warnings.simplefilter("ignore")


def window(p: Panel, a: int, b: int) -> Panel:
    return Panel(p.keys, p.dates[a:b], p.sales[:, a:b], p.in_stock_share[:, a:b], p.oos_selling_hours[:, a:b],
                 p.discount[:, a:b], p.holiday[a:b], p.activity[:, a:b], p.hourly, p.source)


def per_product(p: Panel, x: np.ndarray, listed: np.ndarray) -> tuple[pd.Series, pd.Series]:
    g = pd.DataFrame({"p": p.keys["product"].to_numpy(), "x": np.where(listed, x, 0).sum(1),
                      "n": listed.sum(1)}).groupby("p").sum()
    return g["x"], g["n"]


def check(p: Panel, t: int) -> pd.DataFrame:
    hist, last, fut = window(p, 0, t), window(p, t - 28, t), window(p, t, t + 28)
    dh, dl, df_ = qcom.recover_demand(hist), qcom.recover_demand(last), qcom.recover_demand(fut)
    Lh, Ll, Lf = ~np.isnan(hist.sales), ~np.isnan(last.sales), ~np.isnan(fut.sales)
    x28, n28 = per_product(last, np.nan_to_num(dl), Ll)
    s28, _ = per_product(last, np.nan_to_num(last.sales), Ll)
    xall, nall = per_product(hist, np.nan_to_num(dh), Lh)
    xf, nf = per_product(fut, np.nan_to_num(df_), Lf)
    oos, _ = per_product(last, last.oos_selling_hours, Ll)
    in_stock = 1 - oos / (16 * n28)
    v28, vall, vf = x28 / n28, xall / nall, xf / nf.replace(0, np.nan)
    grew, stays = xf > x28, vf <= vf.quantile(0.2)
    rules = {
        "slowest 20% and bottom 30% of demand (close to the old cut call)": ((v28 <= v28.quantile(0.2)) & (x28.rank(pct=True) <= 0.3)),
        "slowest 20% by sales, last 28 days": (s28 / n28) <= (s28 / n28).quantile(0.2),
        "slowest 20% by recovered demand, last 28 days": v28 <= v28.quantile(0.2),
        "slowest 20% by recovered demand, all history": vall <= vall.quantile(0.2),
        "slowest 20%, all history, in stock 90%+": (vall <= vall.quantile(0.2)) & (in_stock >= 0.9),
        "slowest 10%, all history, in stock 90%+": (vall <= vall.quantile(0.1)) & (in_stock >= 0.9),
    }
    rows = [{"rule": "all SKUs", "skus": len(v28), "grew_next_28d": grew.mean(), "still_slowest_20pct": stays.mean()}]
    for name, m in rules.items():
        m = m.fillna(False).astype(bool)
        rows.append({"rule": name, "skus": int(m.sum()), "grew_next_28d": grew[m].mean(),
                     "still_slowest_20pct": stays[m].mean()})
    return pd.DataFrame(rows).round(3)


def main(paths: list[str]) -> None:
    p = qcom_data.load_freshretailnet(*paths)
    for t in (34, 62):
        print(f"\nOrigin {p.dates[t].date()} (rules see the days before, outcome = the next 28 days)")
        print(check(p, t).to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1:])
