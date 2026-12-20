"""Sales history in, a (series x day) demand matrix out.

Reads three shapes of file:

- ``generic``: any export with date, item, optional location and quantity,
  renamed with a mapping.json (same mechanism as the labour import).
- ``store-item``: the Kaggle "Store Item Demand Forecasting Challenge" train.csv
  (date, store, item, sales): 10 stores x 50 items x 5 years of daily retail sales.
- ``product-demand``: the Kaggle "Forecasts for Product Demand" file
  ``Historical Product Demand.csv`` (Product_Code, Warehouse, Product_Category,
  Date, Order_Demand): about 1M warehouse order lines, lumpy, returns in brackets.

No data ships with this package; download the Kaggle files yourself
(see docs/replenishment.md).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .core import Field, Schema, ValidationReport, apply_mapping, validate

SALES = Schema("sales_history", [
    Field("date", "date", description="day of the sale or order line", example="2026-03-01"),
    Field("item", description="SKU or product code", example="SKU-001"),
    Field("location", required=False, description="store, warehouse or dark store; default ALL", example="WH-1"),
    Field("qty", "float", min_value=0, description="units demanded (returns below 0 are dropped)", example="12"),
    Field("unit_cost", "float", required=False, min_value=0, description="optional cost per unit", example="4.5"),
])

FORMATS = {
    "store-item": {"date": "date", "item": "item", "location": "store", "qty": "sales"},
    "product-demand": {"date": "Date", "item": "Product_Code", "location": "Warehouse", "qty": "Order_Demand"},
}


@dataclass
class DemandMatrix:
    ids: pd.DataFrame           # one row per series: item, location (+ unit_cost if known)
    dates: pd.DatetimeIndex     # one entry per day, no gaps
    y: np.ndarray               # (series, days) units demanded, zero on days with no demand
    report: ValidationReport

    def slice_series(self, mask: np.ndarray) -> "DemandMatrix":
        return DemandMatrix(self.ids[mask].reset_index(drop=True), self.dates, self.y[mask], self.report)


def detect_format(columns) -> str:
    cols = set(columns)
    for name, m in FORMATS.items():
        if set(m.values()) <= cols:
            return name
    return "generic"


def _clean_qty(s: pd.Series) -> pd.Series:
    """'(100)' is a return in the Product Demand file: make it -100 so validation drops it."""
    s = s.astype("string").str.strip()
    neg = s.str.startswith("(") & s.str.endswith(")")
    s = s.str.strip("()")
    v = pd.to_numeric(s, errors="coerce")
    return v.where(~neg, -v)


def read_sales(path: str, fmt: str = "auto", mapping_file: str | None = None) -> tuple[pd.DataFrame, ValidationReport, str]:
    raw = pd.read_csv(path, dtype=str, low_memory=False)
    raw.columns = [c.strip() for c in raw.columns]
    if fmt == "auto":
        fmt = detect_format(raw.columns) if not mapping_file else "generic"
    if fmt in FORMATS:
        columns = FORMATS[fmt]
    elif mapping_file:
        columns = json.loads(open(mapping_file).read())["columns"]
    else:
        columns = {f.name: f.name for f in SALES.fields}
    df = apply_mapping(raw, columns)
    if "qty" in df.columns:
        df["qty"] = _clean_qty(df["qty"])
    if "date" in df.columns and fmt == "product-demand":
        df["date"] = pd.to_datetime(df["date"], format="%Y/%m/%d", errors="coerce")
    clean, rep = validate(df, SALES)
    return clean, rep, fmt


def to_matrix(sales: pd.DataFrame, report: ValidationReport, start: str | None = None,
              end: str | None = None) -> DemandMatrix:
    """Aggregate to one row per item x location x day and fill missing days with zero."""
    s = sales.copy()
    s["location"] = s["location"].fillna("ALL") if "location" in s.columns else "ALL"
    s["date"] = pd.to_datetime(s["date"])
    if start:
        s = s[s["date"] >= pd.Timestamp(start)]
    if end:
        s = s[s["date"] <= pd.Timestamp(end)]
    if s.empty:
        raise ValueError("no sales rows left in the chosen date range")
    dates = pd.date_range(s["date"].min(), s["date"].max(), freq="D")
    s["item"], s["location"] = s["item"].astype(str), s["location"].astype(str)
    g = s.groupby(["item", "location", "date"], observed=True)["qty"].sum().reset_index()
    ids = g[["item", "location"]].drop_duplicates().sort_values(["location", "item"]).reset_index(drop=True)
    ids["row"] = np.arange(len(ids))
    g = g.merge(ids, on=["item", "location"])
    y = np.zeros((len(ids), len(dates)))
    y[g["row"].to_numpy(), (g["date"] - dates[0]).dt.days.to_numpy()] = g["qty"].to_numpy(float)
    if "unit_cost" in s.columns and s["unit_cost"].notna().any():
        uc = s.groupby(["item", "location"])["unit_cost"].median().rename("unit_cost").reset_index()
        ids = ids.merge(uc, on=["item", "location"], how="left")
    return DemandMatrix(ids.drop(columns="row"), dates, y, report)


def load(path: str, fmt: str = "auto", mapping_file: str | None = None,
         start: str | None = None, end: str | None = None) -> tuple[DemandMatrix, str]:
    sales, rep, fmt = read_sales(path, fmt, mapping_file)
    if not rep.ok:
        raise ValueError("sales file could not be read:\n" + rep.markdown())
    return to_matrix(sales, rep, start, end), fmt
