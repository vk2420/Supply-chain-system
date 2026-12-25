"""Courier price card: what a parcel costs by weight and distance.

The card is a small table (max_kg, max_km, price, per). Type it in from the
courier's price list, or learn it from past charges with ``fit``. ``per`` says
whether the courier counts each unit or each whole order as one parcel.

``fit`` tests itself first: it learns on the older charges, is scored on the
newest ones it has not seen, and only then learns from everything.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import Field, Schema, validate

FILE = "courier_card.csv"
WEIGHT_BANDS = (0.3, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30, 50, 100)
DISTANCE_BANDS = (10, 25, 50, 100, 200, 300, 500, 800, 1200, 1800, 2500, 4000)
MIN_CHARGES = 30  # a band with fewer past charges borrows from the bands around it

CARD = Schema("courier card", [
    Field("max_kg", "float", min_value=0, description="up to this weight", example="5"),
    Field("max_km", "float", min_value=0, description="up to this distance", example="300"),
    Field("price", "float", min_value=0, description="price of one parcel", example="6.5"),
    Field("per", required=False, allowed=["unit", "order"], description="is one parcel a unit or a whole order",
          example="order"),
], key=["max_kg", "max_km"])
CHARGES = Schema("courier charges", [
    Field("order_id", description="one id per order", example="O-1001"),
    Field("date", "date", description="day of the charge", example="2026-03-02"),
    Field("weight_kg", "float", min_value=0, description="weight of one unit on this line", example="1.2"),
    Field("units", "float", required=False, min_value=0, description="units on this line (default 1)", example="1"),
    Field("distance_km", "float", min_value=0, description="from warehouse to customer", example="140"),
    Field("charge", "float", min_value=0, description="what the courier charged for this line", example="6.10"),
])


class Card:
    """Looks up prices. Beyond the last band the last price is used and the parcel is counted as outside."""

    def __init__(self, table: pd.DataFrame):
        t, rep = validate(table, CARD)
        if rep.errors or t.empty:
            raise ValueError(f"courier card: {'; '.join(rep.errors) or 'it has no usable rows'}")
        lost = {why: n for why, n in rep.dropped.items() if n}
        if lost:  # a price list with a hole in it must not be used quietly
            raise ValueError("courier card: " + "; ".join(f"{n} rows {why}" for why, n in lost.items()))
        per = set(t["per"].dropna()) if "per" in t else set()
        if len(per) > 1:
            raise ValueError("courier card: 'per' must be the same on every row")
        self.per = per.pop() if per else "order"
        grid = t.pivot(index="max_kg", columns="max_km", values="price").sort_index().sort_index(axis=1)
        if grid.isna().any().any():
            raise ValueError("courier card: every max_kg needs a price for every max_km")
        self.kg, self.km = grid.index.to_numpy(float), grid.columns.to_numpy(float)
        self.grid = grid.to_numpy(float)

    def price(self, kg, km) -> tuple[np.ndarray, np.ndarray]:
        """Price per parcel, and which parcels are heavier or farther than the card goes. Unknown in, NaN out."""
        kg, km = np.asarray(kg, float), np.asarray(km, float)
        known = np.isfinite(kg) & np.isfinite(km)
        i = np.minimum(np.searchsorted(self.kg, np.where(known, kg, 0)), len(self.kg) - 1)
        j = np.minimum(np.searchsorted(self.km, np.where(known, km, 0)), len(self.km) - 1)
        return np.where(known, self.grid[i, j], np.nan), known & ((kg > self.kg[-1]) | (km > self.km[-1]))

    def table(self) -> pd.DataFrame:
        return pd.DataFrame([{"max_kg": k, "max_km": d, "price": round(float(self.grid[i, j]), 4), "per": self.per}
                             for i, k in enumerate(self.kg) for j, d in enumerate(self.km)])


def _edges(x: np.ndarray, bands: tuple) -> np.ndarray:
    """The bands the data reaches, ending at the first one that holds the largest value."""
    b = np.array(bands, float)
    top = float(x.max())
    if top > b[-1]:
        b = np.append(b, np.ceil(top))
    lo, hi = np.searchsorted(b, float(x.min())), np.searchsorted(b, top)
    return b[lo:hi + 1]


def _learn(d: pd.DataFrame, per: str) -> Card:
    """Median price per weight and distance band, scaled so the card adds up to the money charged."""
    p = _parcels(d, per)
    kg, km = _edges(p["kg"].to_numpy(), WEIGHT_BANDS), _edges(p["km"].to_numpy(), DISTANCE_BANDS)
    i, j = np.searchsorted(kg, p["kg"]), np.searchsorted(km, p["km"])
    n = np.zeros((len(kg), len(km)))
    np.add.at(n, (i, j), p["count"])
    cell = p["price"].groupby([i, j]).median()
    mid = np.zeros_like(n)
    for (a, b), v in cell.items():
        mid[a, b] = v
    # thin bands: overall level x weight effect x distance effect
    level = float(p["price"].median())
    by_kg = p["price"].groupby(i).median().reindex(range(len(kg))).interpolate(limit_direction="both").to_numpy()
    by_km = p["price"].groupby(j).median().reindex(range(len(km))).interpolate(limit_direction="both").to_numpy()
    around = by_kg[:, None] * by_km[None, :] / level if level > 0 else np.zeros_like(n)
    w = n / (n + MIN_CHARGES)
    grid = w * mid + (1 - w) * around
    # heavier or farther is never cheaper
    grid = np.maximum.accumulate(np.maximum.accumulate(grid, axis=0), axis=1)
    got = float((grid[i, j] * p["count"]).sum())
    grid *= float((p["price"] * p["count"]).sum()) / got if got > 0 else 1.0
    return Card(pd.DataFrame([{"max_kg": a, "max_km": b, "price": grid[x, y], "per": per}
                              for x, a in enumerate(kg) for y, b in enumerate(km)]))


def _parcels(d: pd.DataFrame, per: str) -> pd.DataFrame:
    if per == "unit":
        return pd.DataFrame({"order_id": d["order_id"], "kg": d["weight_kg"], "km": d["distance_km"],
                             "price": d["charge"] / d["units"], "count": d["units"]}).reset_index(drop=True)
    g = d.assign(kg=d["weight_kg"] * d["units"]).groupby("order_id", sort=False)
    return pd.DataFrame({"kg": g["kg"].sum(), "km": g["distance_km"].max(), "price": g["charge"].sum(),
                         "count": 1.0}).reset_index()


def score(card: Card, d: pd.DataFrame) -> dict:
    """Total absolute miss over total charged, per order, and how much of the money the card explains."""
    p = _parcels(d, card.per)
    guess = pd.Series(card.price(p["kg"], p["km"])[0] * p["count"]).groupby(p["order_id"]).sum()
    true = d.groupby("order_id")["charge"].sum()
    guess = guess.reindex(true.index)
    return {"error_pct": round(100 * float((guess - true).abs().sum() / true.sum()), 1),
            "explained_pct": round(100 * float(guess.sum() / true.sum()), 1)}


def fit(charges: pd.DataFrame, test_share: float = 0.2) -> dict:
    """Learn a card from past charges. The newest ``test_share`` of orders is used only to score it."""
    d, rep = validate(charges, CHARGES)
    if rep.errors:
        raise ValueError("courier charges: " + "; ".join(rep.errors))
    notes = [f"{n} rows dropped, {why}" for why, n in rep.dropped.items() if n]
    d["units"] = d["units"].fillna(1.0) if "units" in d else 1.0
    d = d[d["units"] > 0]
    if d.groupby("order_id")["charge"].sum().gt(0).sum() < 200:
        raise ValueError("courier charges: at least 200 orders with a charge are needed to learn a price card")
    first = d.groupby("order_id")["date"].transform("min")
    days = np.sort(first[~d["order_id"].duplicated()].astype(str).to_numpy())

    def before(share: float) -> str:
        return days[min(int(len(days) * share), len(days) - 1)]

    cut, inner = before(1 - test_share), before((1 - test_share) ** 2)
    old, new = d[first < cut], d[first >= cut]
    if old.empty or new.empty or d[first < inner].empty:
        raise ValueError("courier charges: they must cover several days, so the newest can be held back as a test")
    # is a parcel a unit or an order? decided inside the older charges only
    middle = d[(first >= inner) & (first < cut)]
    tried = {per: score(_learn(d[first < inner], per), middle)["error_pct"] for per in ("order", "unit")}
    per = min(tried, key=tried.get)
    tested = score(_learn(old, per), new)
    if abs(tested["explained_pct"] - 100) > 5:
        notes.append(f"the card explained {tested['explained_pct']}% of the newest charges, so prices have moved. "
                     "Learn it again every month, from recent charges")
    totals = old.groupby("order_id")["charge"].sum()
    t = new.groupby("order_id")["charge"].sum()
    flat = round(100 * float((t - totals.mean()).abs().sum() / t.sum()), 1)
    return {"card": _learn(d, per), "per": per, "test_from": cut, "test_orders": int(len(t)), "test": tested,
            "one_price_error_pct": flat, "notes": notes}
