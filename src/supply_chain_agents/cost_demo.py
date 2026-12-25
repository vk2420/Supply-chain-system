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
    "drops_per_van": 30, "minutes_per_drop": 16, "truck_cost_per_trip": 600, "pallets_per_trip": 12, "trip_hours": 8,
    "unload_minutes_per_stop": 45, "two_person_cost_per_drop": 6, "assembly_cost_per_hour": 15,
    "door_failed_share": 0.05, "store_failed_share": 0.01, "goal": "losing_orders",
}
AREAS = {"Near": (7.0, 40.0), "Middle": (11.0, 70.0), "Far": (17.0, 110.0)}  # minutes between drops, minutes out and back
VAN_MINUTES = 540
SHIFT_USE = 0.85  # share of paid warehouse minutes that is work on orders


def profile() -> SetupProfile:
    p = SetupProfile()
    for k, v in ANSWERS.items():
        p.answer(k, v)
    return p


def generate(days: int = 30, seed: int = 5) -> dict:
    """Orders, products, the true cost per door order and the bills."""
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
    lines, truth = [], []
    vans = trucks = 0
    work_minutes = 0.0
    oid = 0
    for date in pd.date_range("2026-03-02", periods=days):
        waiting = {}
        for area, p in zip(AREAS, (0.5, 0.3, 0.2)):
            waiting[area] = int(rng.poisson(170 * p))
        for area, count in waiting.items():
            gap, out_back = AREAS[area]
            van_no, clock, on_van = 0, out_back, []

            def close() -> None:
                nonlocal vans
                if not on_van:
                    return
                vans += 1
                total = sum(x["minutes"] for x in on_van)  # out-and-back and idle time shared by drop time
                for x in on_van:
                    truth.append({"order_id": x["order_id"], "area": area, "work": x["work"],
                                  "delivery": ANSWERS["van_cost_per_day"] * x["minutes"] / total})

            for _ in range(count):
                oid += 1
                order = f"D{oid:05d}"
                n = 1 + int(rng.random() < 0.3)
                picks = rng.choice(len(prod), size=n, replace=False, p=weights)
                work = ANSWERS["door_minutes_per_order"] * rng.lognormal(0, 0.2)
                stop = gap * rng.lognormal(0, 0.25) + 5
                items = []
                for j in picks:
                    code, pr = prod.index[j], prod.iloc[j]
                    u = 1 + int(rng.random() < 0.2)
                    work += true_minutes[code] * u * rng.lognormal(0, 0.15)
                    stop += pr["assembly_minutes"] * u + (6 if pr["two_person"] == "yes" else 0)
                    items.append((code, u, round(pr["price"] * u, 2)))
                stop *= 1 + (rng.random() < ANSWERS["door_failed_share"])  # a second visit takes the time again
                if clock + stop > VAN_MINUTES and on_van:
                    close()
                    van_no, clock, on_van = van_no + 1, out_back, []
                clock += stop
                on_van.append({"order_id": order, "minutes": stop, "work": work * ANSWERS["wage_per_hour"] / 60})
                work_minutes += work
                for code, u, rev in items:
                    lines.append({"order_id": order, "date": date.date().isoformat(), "product": code, "units": u,
                                  "destination": "door", "route_id": f"{area}-{van_no + 1}", "store": "", "area": area,
                                  "revenue": rev})
            close()
        if date.weekday() in (0, 2, 4):  # stores are served three days a week by one truck
            trucks += 1
            for s in rng.choice(8, size=5, replace=False):
                oid += 1
                for j in rng.choice(len(prod), size=10, replace=False, p=weights):
                    code = prod.index[j]
                    u = int(max(1, rng.poisson(0.18 * prod.iloc[j]["units_per_pallet"])))
                    work_minutes += true_minutes[code] * 0.45 * u * rng.lognormal(0, 0.1)
                    lines.append({"order_id": f"S{oid:05d}", "date": date.date().isoformat(), "product": code, "units": u,
                                  "destination": "store", "route_id": "TRUCK-1", "store": f"Store {s + 1}", "area": "",
                                  "revenue": round(prod.iloc[j]["price"] * 0.8 * u, 2)})
    bills = {"vans_and_trucks": vans * ANSWERS["van_cost_per_day"] + trucks * ANSWERS["truck_cost_per_trip"],
             "warehouse_wages": work_minutes / SHIFT_USE * ANSWERS["wage_per_hour"] / 60}
    return {"orders": pd.DataFrame(lines), "products": prod.drop(columns="price").reset_index(),
            "truth": pd.DataFrame(truth), "bills": bills}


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

    def spotted(guess: pd.Series) -> dict:
        says = margin["margin"] - rest - guess < 0
        return {"really_lose": int(loses.sum()), "flagged": int(says.sum()), "flagged_and_right": int((says & loses).sum())}

    return {
        "bills": {k: {"paid": round(bills[k], 2), "explained_pct": round(100 * found[k] / bills[k], 1)} for k in bills},
        "door_order_error_pct": {"engine": round(100 * wrong(e), 1), "one_flat_cost": round(100 * wrong(flat), 1)},
        "door_cost_by_area": areas.round(2).reset_index().to_dict("records"),
        "losing_door_orders": {"engine": spotted(e), "one_flat_cost": spotted(pd.Series(flat, index=m.index))},
        "flat_cost_per_door_order": round(flat, 2),
    }


def run(days: int = 30, seed: int = 5) -> dict:
    demo = generate(days, seed)
    r = cost_engine.analyse(demo["orders"], demo["products"], profile())
    return {"result": r, "grade": grade(r, demo), "demo": demo}


def grade_markdown(g: dict) -> str:
    b, err, lose = g["bills"], g["door_order_error_pct"], g["losing_door_orders"]
    out = ["## Graded against the hidden truth", "",
           "| check | this engine | one flat cost per order |", "|---|---:|---:|",
           f"| average error on a door order (delivery and warehouse work) | {err['engine']}% | {err['one_flat_cost']}% |"]
    for key, name in (("flagged_and_right", "losing door orders found"), ("flagged", "door orders flagged as losing")):
        out.append(f"| {name}, of {lose['engine']['really_lose']} that really lose | {lose['engine'][key]} | "
                   f"{lose['one_flat_cost'][key]} |")
    out += ["", f"- Van and truck bill explained: {b['vans_and_trucks']['explained_pct']}%.",
            f"- Warehouse wage bill explained: {b['warehouse_wages']['explained_pct']}%. The gap is paid time that is "
            "not work on an order, such as waiting and breaks."]
    return "\n".join(out) + "\n"
