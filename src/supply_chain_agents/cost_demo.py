"""A fictional home-goods company whose true cost per order is known.

The company sells to homes and to stores. Its days are simulated minute by
minute: vans run out of time, not out of space, so a van to a far area makes
fewer drops. The engine only sees the order file, the product file and the
setup answers. The truth it is graded on is

- the bills: vans, trucks and paid warehouse hours
- the true cost of each door order: the minutes it really took of its van, and
  the warehouse minutes really worked on it

The usual shortcut, one flat cost per door order, is graded the same way. It is
given the true total, so it is as good as a flat cost can be.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import cost_engine
from .cost_setup import SetupProfile

ANSWERS = {
    "business": "warehouse", "destinations": "both", "mix_source": "order_file", "door_delivery": "own_van",
    "store_delivery": "truck", "home_services": "both", "warehouse_paid": "own", "currency": "money units",
    "wage_per_hour": 12, "door_minutes_per_unit": 6, "door_minutes_per_order": 4, "store_minutes_per_unit": 2.5,
    "rent_per_pallet_day": 0.5, "holding_rate": 0.25, "packaging_per_order": 0.8, "van_cost_per_day": 400,
    "drops_per_van": 30, "van_hours": 9, "stop_minutes": 5, "productive_share": 0.85,
    "truck_cost_per_trip": 600, "pallets_per_trip": 12, "trip_hours": 8, "unload_minutes_per_stop": 45, "two_person_cost_per_drop": 6, "assembly_cost_per_hour": 15,
    "door_failed_share": 0.05, "store_failed_share": 0.01, "goal": "losing_orders",
}
# minutes driving between drops, km from the warehouse
AREAS = {"Near": (7.0, (3, 12)), "Middle": (11.0, (12, 25)), "Far": (17.0, (25, 50))}
LOADING, PER_KM = 20.0, 1.8  # van minutes at the warehouse, and out and back per km of the farthest drop
VAN_MINUTES = 540
STOP_MINUTES = 5.0


def profile() -> SetupProfile:
    p = SetupProfile()
    for k, v in ANSWERS.items():
        p.answer(k, v)
    return p


def generate(days: int = 30, seed: int = 5, month: int = 1) -> dict:
    """Orders, products, the true cost per door order and the bills.

    The seed picks the company. ``month`` picks the orders, so two months of the same company can be made.
    """
    rng = np.random.default_rng(seed)
    kinds = [  # name, products, unit cost, markup, units per pallet, true minutes, two people, assembly minutes
        ("LAMP", 8, (20, 60), 1.9, (40, 80), (4, 7), "no", 0),
        ("KITCHEN", 10, (8, 35), 2.0, (80, 200), (3, 6), "no", 0),
        ("CHAIR", 6, (45, 110), 1.7, (8, 16), (6, 11), "no", 15),
        ("SOFA", 4, (250, 600), 1.6, (2, 3), (18, 30), "yes", 30),
    ]
    rows, true_minutes = [], {}
    for name, k, cost, markup, upp, mins, two, asm in kinds:
        for i in range(k):
            code = f"{name}-{i + 1:02d}"
            m = rng.uniform(*mins)
            true_minutes[code] = m
            c = round(rng.uniform(*cost), 2)
            rows.append({"product": code, "unit_cost": c, "price": round(c * markup, 2),
                         "units_per_pallet": int(rng.integers(upp[0], upp[1] + 1)),
                         "days_in_stock": int(rng.integers(8, 60)),
                         # the company's own time study: right on average, about 10% off per product
                         "door_minutes": round(m * rng.lognormal(0, 0.1), 2),
                         "store_minutes": round(m * 0.45 * rng.lognormal(0, 0.1), 2),
                         "two_person": two, "assembly_minutes": asm})
    prod = pd.DataFrame(rows).set_index("product")
    weights = np.array([5.0 if c.startswith("KITCHEN") else 3.0 if c.startswith("LAMP") else 1.5 if c.startswith("CHAIR")
                        else 0.8 for c in prod.index])
    weights /= weights.sum()
    rng = np.random.default_rng([seed, month])
    lines, truth = [], []
    vans = trucks = 0
    work_minutes = 0.0
    oid = 0

    def door_order(order: str, area: str, gap: float, km: tuple) -> tuple[dict, list[dict], float]:
        n = 1 + int(rng.random() < 0.3)
        work = ANSWERS["door_minutes_per_order"] * rng.lognormal(0, 0.2)
        stop = gap * rng.lognormal(0, 0.25) + STOP_MINUTES
        items = []
        distance = round(rng.uniform(*km), 1)
        for j in rng.choice(len(prod), size=n, replace=False, p=weights):
            code, pr = prod.index[j], prod.iloc[j]
            u = 1 + int(rng.random() < 0.2)
            work += true_minutes[code] * u * rng.lognormal(0, 0.15)
            stop += pr["assembly_minutes"] * u + (6 if pr["two_person"] == "yes" else 0)
            items.append({"order_id": order, "product": code, "units": u, "destination": "door", "store": "",
                          "area": area, "distance_km": distance, "revenue": round(pr["price"] * u, 2)})
        visits = 1 + int(rng.random() < ANSWERS["door_failed_share"])
        stop *= visits  # a second visit takes the time again
        items = [{**x, "visits": visits} for x in items]
        return ({"order_id": order, "area": area, "km": distance, "minutes": stop, "work": work * ANSWERS["wage_per_hour"] / 60},
                items, work)

    def fill(drops: list[dict]) -> list[list[dict]]:
        """Load vans in order until the day is full."""
        vans_today: list[list[dict]] = [[]]
        for x in drops:
            trial = [*vans_today[-1], x]
            if len(trial) > 1 and (LOADING + PER_KM * max(t["km"] for t in trial) +
                                   sum(t["minutes"] for t in trial)) > VAN_MINUTES:
                vans_today.append([x])
            else:
                vans_today[-1] = trial
        return vans_today

    def close(on_van: list[dict], route: str) -> None:
        """Share one paid van: each drop its own minutes, and the drive out only as far as it needed it."""
        nonlocal vans
        vans += 1
        own = np.array([x["minutes"] for x in on_van])
        own += LOADING / len(on_van)
        reach = np.array([x["km"] for x in on_van])
        done = 0.0
        for km in np.unique(reach):  # each stretch of road is shared by the drops at least that far out
            own += np.where(reach >= km, PER_KM * (km - done) / (reach >= km).sum(), 0.0)
            done = km
        for x, m in zip(on_van, own / own.sum()):
            truth.append({"order_id": x["order_id"], "area": x["area"], "mixed": route.startswith("Mixed"),
                          "work": x["work"], "delivery": ANSWERS["van_cost_per_day"] * m})
            routes[x["order_id"]] = route

    routes: dict[str, str] = {}
    for date in pd.date_range("2026-02-02", periods=30 * month + days)[30 * month:]:
        leftover = []
        for area, p in zip(AREAS, (0.5, 0.3, 0.2)):
            gap, km = AREAS[area]
            drops = []
            for _ in range(int(rng.poisson(170 * p))):
                oid += 1
                drop, items, worked = door_order(f"D{oid:05d}", area, gap, km)
                work_minutes += worked
                lines += [{**x, "date": date.date().isoformat()} for x in items]
                drops.append(drop)
            *full, last = fill(drops)
            for i, on_van in enumerate(full):
                close(on_van, f"{area}-{i + 1}")
            leftover += last
        # the last part-full vans of the day are combined: one van serves several areas
        for i, on_van in enumerate(fill(sorted(leftover, key=lambda x: -x["km"]))):
            if on_van:
                close(on_van, f"Mixed-{i + 1}")
        if date.weekday() in (0, 2, 4):  # stores are served three days a week by one truck
            trucks += 1
            for s in rng.choice(8, size=5, replace=False):
                oid += 1
                for j in rng.choice(len(prod), size=10, replace=False, p=weights):
                    code = prod.index[j]
                    u = int(max(1, rng.poisson(0.18 * prod.iloc[j]["units_per_pallet"])))
                    work_minutes += true_minutes[code] * 0.45 * u * rng.lognormal(0, 0.1)
                    lines.append({"order_id": f"S{oid:05d}", "date": date.date().isoformat(), "product": code, "units": u,
                                  "destination": "store", "store": f"Store {s + 1}", "area": "",
                                  "revenue": round(prod.iloc[j]["price"] * 0.8 * u, 2)})
    for x in lines:
        x["route_id"] = routes.get(x["order_id"], "TRUCK-1")
    use = float(np.clip(rng.normal(0.85, 0.03), 0.7, 1))  # share of paid minutes that is work on orders; moves by month
    truth = pd.DataFrame(truth)
    truth["work"] /= use  # the order's part of the wages really paid
    bills = {"vans_and_trucks": vans * ANSWERS["van_cost_per_day"] + trucks * ANSWERS["truck_cost_per_trip"],
             "warehouse_wages": work_minutes / use * ANSWERS["wage_per_hour"] / 60}
    return {"orders": pd.DataFrame(lines), "products": prod.drop(columns="price").reset_index(),
            "truth": truth, "bills": bills}


def grade(r: dict, demo: dict) -> dict:
    """Engine against the hidden truth, and against one flat cost per order."""
    lines = r["lines"]
    bills = demo["bills"]
    found = {"vans_and_trucks": float(lines["delivery"].sum()), "warehouse_wages": float(lines["work"].sum())}
    # steps the engine and the truth compute from the same rates are left out of the comparison
    est = lines[lines["destination"] == "door"].groupby("order_id")[["work", "delivery"]].sum()
    t = demo["truth"].set_index("order_id")
    m = est.join(t.rename(columns={"work": "work_true", "delivery": "delivery_true"}))
    e, true = m["work"] + m["delivery"], m["work_true"] + m["delivery_true"]
    flat = float(true.mean())  # the best a flat cost can do: the right total, spread evenly over door orders
    wrong = lambda x: float((x - true).abs().sum() / true.sum())  # noqa: E731
    areas = pd.DataFrame({"area": m["area"], "engine": e, "true": true}).groupby("area").mean()
    margin = r["orders"].set_index("order_id").reindex(m.index)
    rest = margin["total_cost"] - e
    loses = margin["margin"] - rest - true < 0
    lost = -(margin["margin"] - rest - true)

    def spotted(guess: pd.Series) -> dict:
        left = margin["margin"] - rest - guess
        close = left.abs() < cost_engine.CLOSE_CALL * (rest + guess)
        says = (left < 0) & ~close
        return {"really_lose": int(loses.sum()), "flagged": int(says.sum()), "flagged_and_right": int((says & loses).sum()),
                "too_close_to_call": int(close.sum()), "really_lose_among_close": int((close & loses).sum()),
                "missed": int((loses & ~says & ~close).sum()),
                "missed_money_pct": round(100 * float(lost[loses & ~says & ~close].sum() / lost[loses].sum()), 1)}

    return {
        "bills": {k: {"paid": round(bills[k], 2), "explained_pct": round(100 * found[k] / bills[k], 1)} for k in bills},
        "door_order_error_pct": {"engine": round(100 * wrong(e), 1), "one_flat_cost": round(100 * wrong(flat), 1)},
        "door_cost_by_area": areas.round(2).reset_index().to_dict("records"),
        "losing_door_orders": {"engine": spotted(e), "one_flat_cost": spotted(pd.Series(flat, index=m.index))},
        "flat_cost_per_door_order": round(flat, 2),
    }


def run(days: int = 30, seed: int = 5) -> dict:
    # last month's wages set the share of paid time that is work; this month is what gets graded
    prof, last = profile(), generate(days, seed, month=0)
    before = cost_engine.analyse(last["orders"], last["products"], prof, wages_bill=last["bills"]["warehouse_wages"])
    prof.answer("productive_share", before["bills"][0]["productive_share"])
    demo = generate(days, seed)
    r = cost_engine.analyse(demo["orders"], demo["products"], prof)
    return {"result": r, "grade": grade(r, demo), "demo": demo}


def grade_markdown(g: dict) -> str:
    b, err, lose = g["bills"], g["door_order_error_pct"], g["losing_door_orders"]
    e, f = lose["engine"], lose["one_flat_cost"]
    out = ["## Graded against the hidden truth", "",
           "| check | this engine | one flat cost per order |", "|---|---:|---:|",
           f"| average error on a door order (delivery and warehouse work) | {err['engine']}% | {err['one_flat_cost']}% |"]
    for name, key in (("orders called losing", "flagged"), ("of those, really losing", "flagged_and_right"),
                      ("too close to call", "too_close_to_call"), ("losing orders missed", "missed")):
        out.append(f"| {name} | {e[key]:,} | {f[key]:,} |")
    out += ["", f"- {e['really_lose']:,} door orders really lose money. The missed ones hold {e['missed_money_pct']}% of the loss.",
            f"- Van and truck bill explained: {b['vans_and_trucks']['explained_pct']}%, by construction.",
            f"- Warehouse wage bill explained: {b['warehouse_wages']['explained_pct']}%, with the share of productive time "
            "learned from the month before."]
    return "\n".join(out) + "\n"
