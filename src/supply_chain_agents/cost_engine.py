"""Cost-to-serve engine: what each order really costs, by activity-based costing.

    cost of a step = how much of it the order used x its rate

Steps: warehouse work, packaging, storage, money tied up in stock, delivery,
second person and assembly at the door, and failed deliveries. Lines are costed
one by one and added up by order, product, destination, area or store.

Sharing rules for a vehicle that is paid per day or trip:

- door:  by minutes. Each drop carries its own standing and assembly time, and
         the driving time is shared by distance. With hours or distances
         unknown, drops share the driving, or the whole van, equally
- store: unloading time is charged to that store; the rest is shared by space

With a ``route_id`` column the vehicles are counted from the file, so the parts
always add back up to what was paid. Without it, typed averages are used.

A cost whose rate or product fact is unknown is reported in ``missing`` and is
not in the total. The total is then a floor, not an estimate. No MCP or CLI
code here, and no language model.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import Field, Schema, ValidationReport, validate
from .cost_setup import SetupProfile
from .courier import Card

COMPONENTS = ["work", "packaging", "storage", "stock_money", "delivery", "second_person", "assembly", "failed"]
LABELS = {"work": "Warehouse work", "packaging": "Packaging", "storage": "Storage",
          "stock_money": "Money tied up in stock", "delivery": "Delivery", "second_person": "Second person",
          "assembly": "Assembly at home", "failed": "Failed deliveries"}
TRANSPORT = ["delivery", "second_person", "failed"]
WAREHOUSE = ["work", "storage"]

ORDERS = Schema("orders", [
    Field("order_id", description="one id per customer or store order", example="O-1001"),
    Field("date", "date", description="delivery day", example="2026-03-02"),
    Field("product", description="product code, as in the product file", example="LAMP-01"),
    Field("units", "float", min_value=0, description="units on this line", example="1"),
    Field("destination", required=False, allowed=["door", "store"], description="door or store", example="door"),
    Field("route_id", required=False, description="van or truck trip that carried it that day", example="VAN-3"),
    Field("store", required=False, description="store code, for store orders", example=""),
    Field("area", required=False, description="delivery area", example="North"),
    Field("distance_km", "float", required=False, min_value=0, description="warehouse to customer, for door orders",
          example="12"),
    Field("visits", "float", required=False, min_value=1, description="times the van went there, if a delivery failed",
          example="1"),
    Field("customer", required=False, description="customer code, not a name", example="C-77"),
    Field("revenue", "float", required=False, description="sale value of the line, without tax", example="60"),
])
PRODUCTS = Schema("products", [
    Field("product", description="product code", example="LAMP-01"),
    Field("unit_cost", "float", required=False, min_value=0, description="what one unit costs you", example="40"),
    Field("weight_kg", "float", required=False, min_value=0, description="weight of one unit, for courier prices",
          example="2.5"),
    Field("units_per_pallet", "float", required=False, min_value=0, description="units on a full pallet", example="50"),
    Field("days_in_stock", "float", required=False, min_value=0, description="average days from receipt to dispatch",
          example="20"),
    Field("door_share", "float", required=False, min_value=0, description="share of units sold to the door, 0 to 1",
          example="0.7"),
    Field("door_minutes", "float", required=False, min_value=0, description="warehouse minutes per unit, door orders",
          example="4"),
    Field("store_minutes", "float", required=False, min_value=0, description="warehouse minutes per unit, store orders",
          example="2"),
    Field("two_person", required=False, description="yes if two people must deliver it", example="no"),
    Field("assembly_minutes", "float", required=False, min_value=0, description="assembly at home per unit",
          example="0"),
    Field("department", required=False, description="only to look up labour standards", example="Home Goods"),
    Field("sku_class", required=False, description="only to look up labour standards", example="small"),
], key=["product"])

EXPERIMENTAL = ("Experimental. Use averages by product or area as a guide, and do not act on a single order's cost: "
                "on real parcel charges the error was 28% per order with a price card, and van sharing is tested on "
                "made-up data only.")
DISTANCE_PART = 0.5  # of the driving: out and back grows with distance, hops between drops do not
CLOSE_CALL = 0.15  # share of an order's cost; about the average error on a door order in the demo
YES, NO = {"yes", "y", "true", "1", "1.0"}, {"no", "n", "false", "0", "0.0"}


class _Missing:
    """Collects, per cost step, why it could not be worked out."""

    def __init__(self) -> None:
        self.why: dict[str, list[str]] = {}

    def add(self, step: str, reason: str) -> None:
        self.why.setdefault(step, [])
        if reason not in self.why[step]:
            self.why[step].append(reason)


def minutes_from_standards(products: pd.DataFrame, standards: pd.DataFrame) -> pd.DataFrame:
    """Fill door_minutes and store_minutes from the labour pack: receiving to loading, per department and class.

    Only blanks are filled; a product whose department and class have no standard stays blank.
    """
    out = products.copy()
    if not {"department", "sku_class"} <= set(out.columns):
        raise ValueError("the product file needs department and sku_class columns to use the labour standards")
    per_unit = standards.groupby(["department", "sku_class"])["min_per_unit"].sum()
    found = pd.Series([per_unit.get((d, c), np.nan) for d, c in zip(out["department"], out["sku_class"])],
                      index=out.index, dtype=float)
    for col in ("door_minutes", "store_minutes"):
        out[col] = out[col].fillna(found) if col in out.columns else found
    return out


def _prepare(orders: pd.DataFrame, products: pd.DataFrame, prof: SetupProfile
             ) -> tuple[pd.DataFrame, list[ValidationReport], list[str]]:
    warnings: list[str] = []
    dest, mix = prof.get("destinations"), prof.get("mix_source")
    orders = orders.copy()
    if dest == "both" and mix == "order_file":
        if "destination" not in orders.columns:
            raise ValueError("setup says the order file shows the destination, but it has no destination column")
        orders["destination"] = orders["destination"].astype("string").str.strip().str.lower()
        blank = orders["destination"].isna() | (orders["destination"] == "")
        if blank.any():
            warnings.append(f"{int(blank.sum())} order lines have no destination and were left out")
            orders = orders[~blank]
    elif "destination" in orders.columns:
        orders = orders.drop(columns="destination")  # the setup answer decides, not a stray column
    o, r1 = validate(orders, ORDERS)
    p, r2 = validate(products, PRODUCTS)
    for r in (r1, r2):
        if r.errors:
            raise ValueError(f"{r.table}: " + "; ".join(r.errors) + ". " +
                             "; ".join(f"{n} rows: {why}" for why, n in r.dropped.items() if n))
        warnings += [f"{r.table}: {n} rows dropped, {why}" for why, n in r.dropped.items() if n]
        warnings += [f"{r.table}: {w}" for w in r.warnings]
    zero = o["units"] <= 0
    if zero.any():
        warnings.append(f"{int(zero.sum())} order lines with zero units were left out")
        o = o[~zero]
    if o.empty:
        raise ValueError("no usable order lines")
    unknown = ~o["product"].isin(p["product"])
    if unknown.any():
        names = sorted(o.loc[unknown, "product"].unique())[:5]
        warnings.append(f"{int(unknown.sum())} order lines have a product that is not in the product file "
                        f"(e.g. {', '.join(names)}); costs that need product facts are missing for them")
    d = o.merge(p, on="product", how="left").reset_index(drop=True)
    for f in PRODUCTS.fields + ORDERS.fields:
        if f.name not in d.columns and f.name != "destination":
            d[f.name] = np.nan if f.kind == "float" else pd.NA
    for f in PRODUCTS.fields + ORDERS.fields:
        if f.kind == "float":
            d[f.name] = d[f.name].astype(float)

    d["share"] = 1.0  # part of the line that goes to this destination
    if dest != "both":
        d["destination"] = dest
    elif mix != "order_file":
        door = (pd.Series(prof.get("door_share"), index=d.index, dtype=float) if mix == "one_split" else d["door_share"])
        if door.isna().any():
            who = "the door_share answer" if mix == "one_split" else \
                "door_share for " + ", ".join(sorted(d.loc[door.isna(), "product"].unique())[:5])
            raise ValueError(f"cannot split orders between door and store without {who}")
        if (door > 1).any():
            raise ValueError("door_share in the product file must be between 0 and 1")
        parts = []
        for name, share in (("door", door), ("store", 1 - door)):
            part = d.assign(destination=name, share=share)
            parts.append(part[part["share"] > 0])
        d = pd.concat(parts, ignore_index=True)
        if d["route_id"].notna().any():
            warnings.append("route_id was ignored: with an estimated door and store split, a route cannot be "
                            "matched to a destination. Typed averages were used")
            d["route_id"] = pd.NA
    return d, [r1, r2], warnings


def cost_lines(orders: pd.DataFrame, products: pd.DataFrame, prof: SetupProfile, courier_card: Card | None = None
               ) -> dict:
    """Cost every order line. Returns the lines, what is missing, notes and the vehicle reconciliation."""
    todo = [q for q in prof.unanswered()]
    if todo:
        raise ValueError(f"the setup is not finished. Still to answer: {', '.join(todo)}")
    d, reports, warnings = _prepare(orders, products, prof)
    miss, notes = _Missing(), []
    n = len(d)
    incomplete = np.zeros(n, bool)
    door = (d["destination"] == "door").to_numpy()
    store = ~door
    units = (d["units"] * d["share"]).to_numpy()
    per_pallet = d["units_per_pallet"].where(d["units_per_pallet"] > 0).to_numpy()
    pallets = units / per_pallet
    cost = {c: np.zeros(n) for c in COMPONENTS}

    def put(step: str, mask: np.ndarray, value, needs: str = "") -> None:
        """Add a cost where it is known; mark the line and the reason where it is not."""
        v = np.broadcast_to(np.asarray(value, float), n)
        bad = mask & ~np.isfinite(v)
        if bad.any():
            incomplete[bad] = True
            miss.add(step, needs + ("" if bad[mask].all() else f" ({int(bad.sum())} of {int(mask.sum())} lines)"))
        ok = mask & ~bad
        cost[step][ok] += v[ok]

    def rate(qid: str) -> float:
        v = prof.get(qid)
        return np.nan if v is None else float(v)

    # each line's part of its order, by space when every product has it, else by units
    size = pallets if np.isfinite(pallets).all() else units
    okey = [d["order_id"], d["destination"]]
    in_order = size / pd.Series(size).groupby(okey).transform("sum").to_numpy()
    once = in_order * d["share"].to_numpy()  # adds up to one per order (times the split)

    # ---- warehouse
    if prof.get("warehouse_paid") == "own":
        wage = rate("wage_per_hour") / 60
        if np.isfinite(rate("productive_share")):
            wage /= rate("productive_share")  # paid minutes, not only the minutes spent on orders
        else:
            miss.add("work", "productive_share; paid time that is not work on an order is left out")
            incomplete[:] = True
        for mask, col, qid in ((door, "door_minutes", "door_minutes_per_unit"),
                               (store, "store_minutes", "store_minutes_per_unit")):
            if mask.any():
                minutes = d[col].fillna(rate(qid)).to_numpy()
                put("work", mask, minutes * units * wage, f"wage_per_hour or {qid}")
        if door.any():
            put("work", door, rate("door_minutes_per_order") * once * wage, "wage_per_hour or door_minutes_per_order")
    else:
        put("work", np.ones(n, bool), rate("operator_fee_per_order") * once, "operator_fee_per_order")
        put("work", np.ones(n, bool), rate("operator_fee_per_unit") * units, "operator_fee_per_unit")
    everywhere = np.ones(n, bool)
    days = d["days_in_stock"].to_numpy()
    put("storage", everywhere, pallets * days * rate("rent_per_pallet_day"),
        "rent_per_pallet_day, units_per_pallet or days_in_stock")
    put("stock_money", everywhere, d["unit_cost"].to_numpy() * units * rate("holding_rate") * days / 365,
        "holding_rate, unit_cost or days_in_stock")
    if door.any():
        put("packaging", door, rate("packaging_per_order") * once, "packaging_per_order")

    # ---- delivery
    routed = np.zeros(n, bool)
    vehicles = []
    by_vehicle = (door & (prof.get("door_delivery") == "own_van")) | (store & (prof.get("store_delivery") == "truck"))
    has_route = by_vehicle & d["route_id"].notna().to_numpy()
    if has_route.any():
        routed = has_route
        assembly = np.zeros(n)
        if prof.get("home_services") in ("assembly", "both"):
            assembly = d["assembly_minutes"].fillna(0).to_numpy() * units
        amount, vehicles, route_notes = _share_vehicles(d, has_route, pallets, units, size, assembly, rate)
        put("delivery", has_route, amount, "van_cost_per_day or truck_cost_per_trip")
        notes += route_notes
        left = int((by_vehicle & ~has_route).sum())
        if left:
            warnings.append(f"{left} order lines have no route_id; their delivery uses the typed averages")
    m = door & ~routed
    if m.any():
        mode = prof.get("door_delivery")
        if mode == "own_van":
            put("delivery", m, rate("van_cost_per_day") / rate("drops_per_van") * once, "van_cost_per_day or drops_per_van")
        elif mode == "courier" and prof.get("courier_pricing") == "card":
            if courier_card is None:
                raise ValueError("setup says the courier charges by weight and distance, but there is no courier_card.csv. "
                                 "Learn one with `sca cost courier CHARGES.csv`, or type it (see docs/cost-to-serve.md)")
            put("delivery", m, _courier(d, okey, once, courier_card, m, warnings), "weight_kg or distance_km")
        elif mode == "courier":
            put("delivery", m, rate("courier_per_parcel") * once, "courier_per_parcel")
        else:
            put("delivery", m, rate("app_fee_per_order") * once, "app_fee_per_order")
            share = rate("app_fee_share")
            kept = np.zeros(n) if share == 0 else share * (d["revenue"] * d["share"]).to_numpy()
            put("delivery", m, kept, "app_fee_share or a revenue column")
    m = store & ~routed
    if m.any():
        if prof.get("store_delivery") == "truck":
            put("delivery", m, rate("truck_cost_per_trip") / rate("pallets_per_trip") * pallets,
                "truck_cost_per_trip, pallets_per_trip or units_per_pallet")
        else:
            put("delivery", m, rate("cost_per_pallet") * pallets, "cost_per_pallet or units_per_pallet")

    # ---- work at the customer's door
    services = prof.get("home_services")
    if door.any() and services in ("two_person", "both"):
        flag = d["two_person"].astype("string").str.lower()
        need = np.where(flag.isin(YES), 1.0, np.where(flag.isin(NO), 0.0, np.nan))
        # one extra person per drop, however many heavy items: charged to the lines that need it
        heavy = pd.Series(np.where(np.isnan(need), 0, need) * size)
        total = heavy.groupby(okey).transform("sum").to_numpy()
        part = np.divide(heavy.to_numpy(), total, out=np.zeros(n), where=total > 0) * d["share"].to_numpy()
        extra = np.where(np.isnan(need), np.nan, np.where(part > 0, part * rate("two_person_cost_per_drop"), 0.0))
        put("second_person", door, extra, "two_person_cost_per_drop, or a two_person yes/no per product")
    if door.any() and services in ("assembly", "both"):
        mins = d["assembly_minutes"].to_numpy()
        hours = np.where(mins == 0, 0.0, mins * units / 60 * rate("assembly_cost_per_hour"))
        put("assembly", door, hours, "assembly_cost_per_hour, or assembly_minutes per product")

    # ---- failed deliveries
    for mask, qid in ((door, "door_failed_share"), (store, "store_failed_share")):
        if not mask.any() or qid not in {q.id for q in prof.active()}:
            continue
        # on counted routes the repeat trip is already one of the vehicles paid for
        repeat = np.where(routed, 0.0, cost["delivery"]) + cost["second_person"]
        put("failed", mask, np.where(repeat == 0, 0.0, repeat * rate(qid)), qid)
        if (routed & mask).any():
            notes.append(f"{'Door' if qid.startswith('door') else 'Store'} repeat trips are not added on counted "
                         "routes, because those vehicles are already in the total.")

    for c in COMPONENTS:
        d[c] = cost[c]
    d["total_cost"] = d[COMPONENTS].sum(axis=1)
    d["incomplete"] = incomplete
    d["units"] = units
    d["revenue"] = d["revenue"] * d["share"]
    d["margin"] = d["revenue"] - d["unit_cost"] * units
    d["contribution"] = d["margin"] - d["total_cost"]
    return {"lines": d, "missing": miss.why, "notes": list(dict.fromkeys(notes)), "warnings": warnings,
            "vehicles": vehicles, "reports": reports}


def _courier(d: pd.DataFrame, okey: list, once: np.ndarray, card: Card, mask: np.ndarray, warnings: list[str]
             ) -> np.ndarray:
    """Courier price per line from the card. One parcel is a unit or a whole order, as the card says."""
    km = d["distance_km"].groupby(okey).transform("max").to_numpy()
    if card.per == "unit":
        price, outside = card.price(d["weight_kg"], km)
        out = price * (d["units"] * d["share"]).to_numpy()
    else:
        kg = d["weight_kg"] * d["units"]
        whole = kg.groupby(okey).transform("sum").where(kg.notna().groupby(okey).transform("all"))
        price, outside = card.price(whole, km)
        out = price * once
    if (outside & mask).any():
        warnings.append(f"{int((outside & mask).sum())} order lines are heavier or farther than the courier card goes; "
                        "its last price was used, so they are probably too cheap")
    return out


def _share_vehicles(d: pd.DataFrame, use: np.ndarray, pallets: np.ndarray, units: np.ndarray, size: np.ndarray,
                    assembly: np.ndarray, rate) -> tuple[np.ndarray, list[dict], list[str]]:
    """Share each counted vehicle over its lines. Returns cost per line (NaN where not used).

    assembly: minutes of assembly per line (0 = none).
    """
    r = pd.DataFrame({"route": d["date"].astype(str) + "|" + d["route_id"].astype(str), "dest": d["destination"],
                      "order": d["order_id"].astype(str), "size": size, "extra": assembly, "km": d["distance_km"],
                      "visits": d["visits"].fillna(1.0),
                      "store": d["store"].astype("string").fillna(d["order_id"].astype("string"))})[use]
    notes = []
    space = pd.Series(pallets, index=d.index)[use]
    if space.isna().any():
        # keep the vehicle fully shared: use a typical product's space where it is unknown
        typical = float(np.nanmedian(pallets / units)) if np.isfinite(pallets).any() else 1.0
        space = space.fillna(pd.Series(units, index=d.index)[use] * typical)
        notes.append("Some products have no units_per_pallet; a typical product's space was used to share the truck.")
    r["space"] = space
    r["stop"] = np.where(r["dest"] == "door", r["order"], r["store"].astype(str))
    stops = r.drop_duplicates(["route", "dest", "stop"]).groupby(["route", "dest"]).size().unstack(fill_value=0)
    for c in ("door", "store"):
        if c not in stops:
            stops[c] = 0
    van, truck = rate("van_cost_per_day"), rate("truck_cost_per_trip")
    paid = pd.Series(np.where(stops["store"] > 0, truck, van), index=stops.index)
    both = (stops["door"] > 0) & (stops["store"] > 0)
    if both.any():
        notes.append(f"{int(both.sum())} routes served doors and stores; each was split by number of stops first.")
    r["paid"], r["n_door"], r["n_store"] = (r["route"].map(x) for x in (paid, stops["door"], stops["store"]))
    r["leg"] = r["paid"] * np.where(r["dest"] == "door", r["n_door"], r["n_store"]) / (r["n_door"] + r["n_store"])
    # door: each drop's own minutes, plus its part of the driving
    leg_of = [r["route"], r["dest"]]
    in_stop = r["size"] / r.groupby(["route", "dest", "stop"])["size"].transform("sum")
    stand, hours = rate("stop_minutes"), rate("van_hours")
    if (r["dest"] == "door").any() and np.isfinite(stand) and np.isfinite(hours):
        visits = r["visits"].groupby([r["route"], r["dest"], r["stop"]]).transform("max") * in_stop
        own = stand * visits + r["extra"]
        out_for = hours * 60 * r["n_door"] / (r["n_door"] + r["n_store"])
        driving = (out_for - own.groupby(leg_of).transform("sum")).clip(lower=0)
        far = r["km"].groupby([r["route"], r["dest"], r["stop"]]).transform("max") * in_stop
        known = r["km"].notna().groupby(leg_of).transform("all") & (far.groupby(leg_of).transform("sum") > 0)
        if not known[r["dest"] == "door"].all():
            notes.append("Some routes have no distance_km for every drop; their driving time was shared equally.")
        equally = visits / visits.groupby(leg_of).transform("sum")
        by_km = far / far.groupby(leg_of).transform("sum")
        part = np.where(known, DISTANCE_PART * by_km + (1 - DISTANCE_PART) * equally, equally)
        weight = own + driving * part
    else:
        weight = in_stop
        if (r["dest"] == "door").any():
            notes.append("van_hours or stop_minutes is unknown, so every drop on a route carries the same part of the van.")
    per_door = r["leg"] * weight / weight.groupby(leg_of).transform("sum")
    # store: unloading to the stop, the rest by space
    per_store = np.nan
    if (r["dest"] == "store").any():
        unload = rate("unload_minutes_per_stop") / (rate("trip_hours") * 60)
        if not np.isfinite(unload):
            unload = 0.0
            notes.append("Unloading time or trip length is unknown, so trucks were shared by space alone.")
        fixed = np.minimum(unload * r["n_store"], 1.0)  # share of the leg that is unloading
        space_part = r["space"] / r.groupby(["route", "dest"])["space"].transform("sum")
        in_store = r["space"] / r.groupby(["route", "dest", "stop"])["space"].transform("sum")
        per_store = r["leg"] * (fixed / r["n_store"].replace(0, np.nan) * in_store + (1 - fixed) * space_part)
    r["cost"] = np.where(r["dest"] == "door", per_door, per_store)
    out = np.full(len(d), np.nan)
    out[np.flatnonzero(use)] = r["cost"].to_numpy()
    vehicles = []
    for name, sel in (("vans", stops["store"] == 0), ("trucks", stops["store"] > 0)):
        if sel.any():
            shared = float(r.loc[r["route"].isin(stops.index[sel]), "cost"].sum())
            vehicles.append({"vehicle": name, "trips": int(sel.sum()), "paid": round(float(paid[sel].sum()), 2),
                             "shared_out": round(shared, 2),
                             "drops_per_trip": round(float((stops["door"] + stops["store"])[sel].mean()), 1)})
    return out, vehicles, notes


# ---------------------------------------------------------------- roll-ups
def roll_up(lines: pd.DataFrame, by: str | list[str]) -> pd.DataFrame:
    """Add the lines up. Costs per order and per unit, most expensive in total first."""
    keys = [by] if isinstance(by, str) else by
    d = lines.dropna(subset=keys)
    g = d.groupby(keys)
    out = g[["units"] + COMPONENTS + ["total_cost"]].sum()
    for c in ("revenue", "margin", "contribution"):  # a total with a gap in it is not a total
        out[c] = g[c].sum(min_count=1).where(g[c].apply(lambda s: s.notna().all()))
    out.insert(0, "orders", g["order_id"].nunique())
    out["incomplete"] = g["incomplete"].any()
    out["cost_per_order"] = out["total_cost"] / out["orders"]
    out["cost_per_unit"] = out["total_cost"] / out["units"]
    return out.sort_values("total_cost", ascending=False).reset_index()


def orders_table(lines: pd.DataFrame) -> pd.DataFrame:
    """One row per order, with a verdict: loses, earns, too close to call, or not sure because a cost is missing."""
    d = lines
    g = d.groupby("order_id", sort=False)
    out = g[["units"] + COMPONENTS + ["total_cost"]].sum()
    known = d["contribution"].notna().groupby(d["order_id"], sort=False).all()
    for c in ("revenue", "margin", "contribution"):
        out[c] = g[c].sum().where(known)
    out["incomplete"] = g["incomplete"].any()
    dest = g["destination"].agg(["first", "nunique"])
    out["destination"] = dest["first"].where(dest["nunique"] == 1, "both")
    out["area"] = g["area"].first()
    # Missing costs only push the total up, so a loss stays a loss but a profit is not certain.
    # A result nearer to zero than the usual error of one order's cost is called close, not a loss or a profit.
    near = out["contribution"].abs() < CLOSE_CALL * out["total_cost"]
    out["verdict"] = np.select([out["contribution"].isna(), near, out["contribution"] < 0, out["incomplete"]],
                               ["no margin data", "too close to call", "loses", "not sure"], "earns")
    return out.reset_index().sort_values("contribution", na_position="last").reset_index(drop=True)


def ten_percent(lines: pd.DataFrame, prof: SetupProfile) -> list[dict]:
    """What the same orders would have cost with each driver 10% better, one at a time."""
    door, store = lines["destination"] == "door", lines["destination"] == "store"
    fuller = 1 - 1 / 1.1
    out = []

    def add(key: str, what: str, saving: float) -> None:
        if saving > 0:
            out.append({"driver": key, "change": what, "saving": round(float(saving), 2)})

    dv, sv = lines.loc[door, "delivery"].sum(), lines.loc[store, "delivery"].sum()
    if prof.get("door_delivery") == "own_van":
        add("drops_per_van", "10% more drops per van", dv * fuller)
    elif prof.get("door_delivery"):
        add("door_price", "10% lower courier price or app fee", dv * 0.1)
    if prof.get("store_delivery") == "truck":
        add("truck_fill", "10% fuller trucks", sv * fuller)
    elif prof.get("store_delivery"):
        add("pallet_price", "10% lower price per pallet", sv * 0.1)
    add("warehouse_work", "10% less warehouse work or a 10% lower fee", lines["work"].sum() * 0.1)
    add("days_in_stock", "10% fewer days in stock", (lines["storage"].sum() + lines["stock_money"].sum()) * 0.1)
    add("failed", "10% fewer failed deliveries", lines["failed"].sum() * 0.1)
    return sorted(out, key=lambda x: -x["saving"])


def compare_bills(lines: pd.DataFrame, prof: SetupProfile, transport_bill: float | None, warehouse_bill: float | None,
                  wages_bill: float | None = None) -> list[dict]:
    """How much of the money really paid the engine explains. The main measure of trust.

    The wages bill also gives the productive_share to use next month.
    """
    out = []
    for name, bill, steps in (("wages", wages_bill, ["work"]), ("transport", transport_bill, TRANSPORT),
                              ("warehouse", warehouse_bill, WAREHOUSE)):
        if bill is None:
            continue
        if not bill > 0:
            raise ValueError(f"the {name} bill must be more than zero")
        got = float(lines[steps].sum().sum())
        out.append({"bill": name, "paid": round(float(bill), 2), "explained": round(got, 2),
                    "explained_pct": round(100 * got / bill, 1), "within_5_pct": abs(got / bill - 1) <= 0.05,
                    "steps": [LABELS[s] for s in steps]})
        if name == "wages" and prof.get("warehouse_paid") == "own" and got > 0:
            share = got * (prof.get("productive_share") or 1.0) / bill
            if share > 1:
                raise ValueError("the work on these orders costs more than the wages bill; check the minutes per unit, "
                                 "the wage and that the bill covers the same days")
            out[-1]["productive_share"] = round(share, 4)
    return out


def analyse(orders: pd.DataFrame, products: pd.DataFrame, prof: SetupProfile, use_examples: bool = False,
            transport_bill: float | None = None, warehouse_bill: float | None = None, wages_bill: float | None = None,
            courier_card: Card | None = None) -> dict:
    """Everything the report needs."""
    filled: list[str] = []
    if use_examples:
        prof, filled = prof.with_examples()
    r = cost_lines(orders, products, prof, courier_card)
    lines = r["lines"]
    r |= {"profile": prof, "example_rates": filled, "orders": orders_table(lines),
          "by_destination": roll_up(lines, "destination"), "by_product": roll_up(lines, "product"),
          "by_product_destination": roll_up(lines, ["product", "destination"]),
          "by_area": roll_up(lines, ["area", "destination"]), "by_store": roll_up(lines, "store"),
          "ten_percent": ten_percent(lines, prof),
          "bills": compare_bills(lines, prof, transport_bill, warehouse_bill, wages_bill)}
    return r


# ---------------------------------------------------------------- summary and report
def summary(r: dict) -> dict:
    lines, orders = r["lines"], r["orders"]
    total = float(lines["total_cost"].sum())
    verdicts = orders["verdict"].value_counts().to_dict()
    losing = orders[orders["verdict"] == "loses"]
    return {
        "status": EXPERIMENTAL,
        "currency": r["profile"].get("currency") or "money units",
        "goal": r["profile"].get("goal"),
        "orders": int(len(orders)), "units": round(float(lines["units"].sum()), 1),
        "total_cost": round(total, 2), "cost_per_order": round(total / len(orders), 2),
        "total_is_a_floor": bool(r["missing"]),
        "missing": r["missing"], "example_rates_used": r["example_rates"],
        "steps": [{"step": LABELS[c], "cost": round(float(lines[c].sum()), 2),
                   "share_pct": round(100 * float(lines[c].sum()) / total, 1) if total else None}
                  for c in sorted(COMPONENTS, key=lambda c: -lines[c].sum()) if lines[c].sum() > 0],
        "by_destination": r["by_destination"][["destination", "orders", "units", "total_cost", "cost_per_order",
                                               "cost_per_unit"]].round(2).to_dict("records"),
        "verdicts": verdicts,
        "money_lost_on_losing_orders": round(float(-losing["contribution"].sum()), 2),
        "ten_percent_better": r["ten_percent"], "vehicles": r["vehicles"], "bills": r["bills"],
        "warnings": r["warnings"], "notes": r["notes"],
    }


def _table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] + ["---:"] * (len(head) - 1)) + "|",
            *("| " + " | ".join(str(c) for c in row) + " |" for row in rows)]


def report_markdown(r: dict, title: str = "Cost to serve") -> str:
    s, cur = summary(r), None
    cur = s["currency"]
    out = [f"# {title}", "", f"> {EXPERIMENTAL}", ""]
    floor = "At least " if s["total_is_a_floor"] else ""
    out.append(f"**{floor}{s['cost_per_order']:,.2f} {cur} per order**, {s['total_cost']:,.0f} in total over "
               f"{s['orders']:,} orders.")
    if s["missing"]:
        out += ["", "**Not in the total, because something is unknown:**"]
        out += [f"- {LABELS[k]}: needs {'; '.join(v)}" for k, v in s["missing"].items()]
    if s["example_rates_used"]:
        out += ["", "**Example rates, not yours:** " + ", ".join(s["example_rates_used"]) +
                ". Replace them before you act on this."]
    out += [""] + [f"- warning: {w}" for w in s["warnings"]]

    def losing() -> list[str]:
        v = s["verdicts"]
        if v.get("no margin data", 0) == s["orders"]:
            return ["## Orders that lose money", "",
                    "Not worked out: this needs revenue in the order file and unit_cost in the product file."]
        txt = f"{v.get('loses', 0):,} of {s['orders']:,} orders lose money, {s['money_lost_on_losing_orders']:,.0f} {cur} in total."
        if v.get("too close to call"):
            txt += (f" Another {v['too close to call']:,} are too close to call: the result is smaller than the usual "
                    f"error, {CLOSE_CALL:.0%} of the order's cost.")
        if v.get("not sure"):
            txt += f" Another {v['not sure']:,} look fine but have a cost missing."
        if v.get("no margin data"):
            txt += f" {v['no margin data']:,} have no margin data."
        rows = [[o.order_id, o.destination, f"{o.margin:,.2f}", f"{o.total_cost:,.2f}", f"{o.contribution:,.2f}"]
                for o in r["orders"][r["orders"]["verdict"] == "loses"].head(10).itertuples()]
        return ["## Orders that lose money", "", txt, ""] + (
            _table(["order", "to", "margin", "cost to serve", "left"], rows) if rows else [])

    def better() -> list[str]:
        head = ["## What 10% better would save", "",
                "The same orders, one change at a time. It does not say how hard each change is.", ""]
        return head + _table(["change", f"saving ({cur})"], [[x["change"], f"{x['saving']:,.0f}"] for x in s["ten_percent_better"]])

    first, second = (losing, better) if s["goal"] == "losing_orders" else (better, losing)
    out += [""] + first()
    if s["goal"] == "delivery_frequency":
        out += ["", "Delivery frequency is not calculated yet: fewer trips need more stock, and this version does "
                    "not model that trade."]
    out += ["", "## Where the money goes", ""]
    out += _table(["step", f"cost ({cur})", "share"], [[x["step"], f"{x['cost']:,.0f}", f"{x['share_pct']}%"] for x in s["steps"]])
    out += ["", "## Door and store", ""]
    out += _table(["to", "orders", "units", "cost per order", "cost per unit"],
                  [[x["destination"], f"{x['orders']:,}", f"{x['units']:,.0f}", f"{x['cost_per_order']:,.2f}",
                    f"{x['cost_per_unit']:,.2f}"] for x in s["by_destination"]])
    if {x["destination"] for x in s["by_destination"]} == {"door", "store"}:
        out += ["", "Store costs leave out the shop's own rent and staff, so this does not prove stores are cheaper overall."]
    if len(r["by_area"]):
        out += ["", "## By area", ""]
        out += _table(["area", "to", "orders", "cost per order"],
                      [[a.area, a.destination, f"{a.orders:,}", f"{a.cost_per_order:,.2f}"]
                       for a in r["by_area"].sort_values("cost_per_order", ascending=False).head(10).itertuples()])
    if s["vehicles"]:
        out += ["", "## Do the vehicles add up?", ""]
        out += _table(["vehicle", "trips", "stops per trip", "paid", "shared out"],
                      [[v["vehicle"], v["trips"], v["drops_per_trip"], f"{v['paid']:,.0f}", f"{v['shared_out']:,.0f}"]
                       for v in s["vehicles"]])
    if s["bills"]:
        out += ["", "## Against the real bills", ""]
        out += _table(["bill", "paid", "explained", "share"],
                      [[b["bill"], f"{b['paid']:,.0f}", f"{b['explained']:,.0f}", f"{b['explained_pct']}%"] for b in s["bills"]])
        share = next((b["productive_share"] for b in s["bills"] if "productive_share" in b), None)
        if share is not None:
            out += ["", f"By this wages bill, {share:.0%} of paid warehouse time was work on these orders. To use it: "
                        f"`sca cost setup --answer productive_share={share}`."]
    if s["notes"]:
        out += ["", "## Notes", ""] + [f"- {x}" for x in s["notes"]]
    return "\n".join(out) + "\n"
