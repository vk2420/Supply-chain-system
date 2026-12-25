"""Cost to serve: setup questions, hand-worked sums, sharing rules and missing data."""

import json

import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import cost_demo, cost_engine, cost_pack, courier
from supply_chain_agents.cli import main
from supply_chain_agents.cost_setup import QUESTIONS, STRUCTURAL, SetupProfile


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path / "home"))
    return tmp_path


def setup(**changes):
    a = {**cost_demo.ANSWERS, "home_services": "none", "door_minutes_per_unit": 7, "door_minutes_per_order": 0,
         "store_minutes_per_unit": 2, "drops_per_van": 40, "productive_share": 1, **changes}
    p = SetupProfile()
    while (q := p.next_question()) is not None:
        p.answer(q.id, a[q.id] if q.id in a else q.example)
    return p


def orders(*rows):
    cols = ["order_id", "product", "units", "destination", "route_id", "store", "revenue"]
    d = pd.DataFrame([dict(zip(cols, r)) for r in rows])
    d["date"] = "2026-03-02"
    return d


LAMP = {"product": "LAMP", "unit_cost": 40, "units_per_pallet": 50, "days_in_stock": 20}


def products(*rows):
    return pd.DataFrame(rows or [LAMP])


# ---------------------------------------------------------------- setup
def test_store_only_user_is_never_asked_about_the_door():
    asked = {q.id for q in setup(destinations="store").active()}
    assert not {i for i in asked if "door" in i or "van" in i or "courier" in i or "assembly" in i}
    assert "truck_cost_per_trip" in asked and "mix_source" not in asked


def test_answers_are_checked():
    p = SetupProfile()
    for qid, bad, why in [("business", "about 12 maybe", "Choose one of"), ("destinations", "unknown", "needs one of"),
                          ("wage_per_hour", "5", "does not apply"), ("nope", "1", "unknown question")]:
        with pytest.raises(ValueError, match=why):
            p.answer(qid, bad)
    p = setup()
    for qid, bad in [("wage_per_hour", "-1"), ("wage_per_hour", "about 12"), ("wage_per_hour", "nan"), ("wage_per_hour", "5%"),
                     ("door_failed_share", "5"), ("drops_per_van", "0"), ("wage_per_hour", True)]:
        with pytest.raises(ValueError):
            p.answer(qid, bad)
    assert p.answer("door_failed_share", "5%") == 0.05
    assert p.answer("wage_per_hour", "1,200") == 1200
    assert p.answer("destinations", "To stores") == "store"


def test_every_structural_question_is_a_choice_and_every_rate_has_an_example():
    for q in QUESTIONS:
        assert (q.kind == "choice") == (q.id in STRUCTURAL)
        assert q.kind == "choice" or q.example is not None


def test_changing_an_answer_drops_what_no_longer_applies():
    p = setup()
    p.answer("destinations", "store")
    assert p.get("van_cost_per_day") is None and "door_delivery" not in {q.id for q in p.active()}


def test_hand_edited_setup_file_is_checked_too():
    f = setup().save()
    f.write_text(json.dumps({**json.loads(f.read_text()), "wage_per_hour": -5}))
    with pytest.raises(ValueError, match="wage_per_hour"):
        SetupProfile.load()


# ---------------------------------------------------------------- the example in the spec
def test_the_lamp_example():
    p = setup()
    r = cost_engine.cost_lines(orders(("D1", "LAMP", 1, "door")), products(), p)["lines"].iloc[0]
    assert r["work"] == pytest.approx(1.40) and r["storage"] == pytest.approx(0.20)
    assert r["stock_money"] == pytest.approx(0.548, abs=1e-3) and r["delivery"] == pytest.approx(10)
    assert r["failed"] == pytest.approx(0.5) and r["total_cost"] == pytest.approx(13.45, abs=0.005)
    p.answer("drops_per_van", 80)
    assert cost_engine.cost_lines(orders(("D1", "LAMP", 1, "door")), products(), p)["lines"]["total_cost"].iloc[0] == \
        pytest.approx(8.20, abs=0.005)
    p = setup(pallets_per_trip=24, store_failed_share=0)
    s = cost_engine.cost_lines(orders(("S1", "LAMP", 1, "store")), products(), p)["lines"]
    assert s["total_cost"].iloc[0] == pytest.approx(1.65, abs=0.005)


def test_mix_per_product_is_the_weighted_average():
    p = setup(mix_source="per_product", pallets_per_trip=24, store_failed_share=0)
    r = cost_engine.analyse(orders(("X1", "LAMP", 1)).drop(columns="destination", errors="ignore"),
                            products({**LAMP, "door_share": 0.7}), p)
    assert r["lines"]["total_cost"].sum() == pytest.approx(9.91, abs=0.005)
    assert len(r["orders"]) == 1 and r["orders"]["units"].iloc[0] == pytest.approx(1)


# ---------------------------------------------------------------- vehicles
def test_vehicles_add_up_whatever_is_on_them():
    rng = np.random.default_rng(0)
    rows = []
    for i in range(300):
        dest = "door" if rng.random() < 0.6 else "store"
        for _ in range(rng.integers(1, 4)):
            rows.append((f"O{i}", rng.choice(["LAMP", "SOFA"]), int(rng.integers(1, 9)), dest, f"R{i % 11}",
                         f"S{i % 5}" if dest == "store" else None, 50))
    sofa = {"product": "SOFA", "unit_cost": 300, "units_per_pallet": 2, "days_in_stock": 30, "assembly_minutes": 30,
            "two_person": "yes"}
    r = cost_engine.cost_lines(orders(*rows), products({**LAMP, "assembly_minutes": 0, "two_person": "no"}, sofa),
                               setup(home_services="both"))
    assert not r["missing"]
    paid = sum(v["paid"] for v in r["vehicles"])
    assert r["lines"]["delivery"].sum() == pytest.approx(paid) and paid >= 11 * 400
    assert any("doors and stores" in n for n in r["notes"])


def test_equal_share_per_drop_and_not_per_line():
    r = cost_engine.cost_lines(orders(("A", "LAMP", 1, "door", "V1"), ("A", "LAMP", 9, "door", "V1"),
                                      ("B", "LAMP", 1, "door", "V1")), products(), setup())["lines"]
    assert r.groupby("order_id")["delivery"].sum().tolist() == pytest.approx([200, 200])
    assert r["failed"].sum() == 0  # the repeat trip is already one of the counted vans


def test_store_pays_for_its_unloading_and_its_space():
    r = cost_engine.cost_lines(orders(("A", "LAMP", 50, "store", "T1", "S1"), ("B", "LAMP", 150, "store", "T1", "S2")),
                               products(), setup(unload_minutes_per_stop=48))["lines"]
    # 48 of 480 minutes = 60 each; the other 480 split 1 to 3
    assert r["delivery"].tolist() == pytest.approx([60 + 120, 60 + 360])


def test_assembly_and_second_person_only_where_needed():
    sofa = {"product": "SOFA", "unit_cost": 300, "units_per_pallet": 2, "days_in_stock": 30, "assembly_minutes": 30,
            "two_person": "yes"}
    r = cost_engine.cost_lines(orders(("A", "SOFA", 2, "door"), ("A", "LAMP", 1, "door"), ("B", "LAMP", 1, "door")),
                               products({**LAMP, "assembly_minutes": 0, "two_person": "no"}, sofa), setup(home_services="both"))
    d = r["lines"]
    assert d["second_person"].tolist() == pytest.approx([6, 0, 0])  # once per drop, on the sofa
    assert d["assembly"].tolist() == pytest.approx([15, 0, 0])  # 2 x 30 min x 15 an hour


def door_van(km, visits, **changes):
    d = orders(*((f"O{i}", "LAMP", 1, "door", "V1") for i in range(len(km)))).assign(distance_km=km, visits=visits)
    return cost_engine.cost_lines(d, products(), setup(van_hours=10, stop_minutes=30, **changes))


def test_far_drops_and_second_visits_carry_more_of_the_van():
    # 600 minutes: 4 visits x 30 standing, 480 driving, half by km and half per visit
    r = door_van([10, 10, 60], [1, 2, 1])
    got = r["lines"]["delivery"]
    assert got.sum() == pytest.approx(400) and got[2] > got[1] > got[0]
    assert got[0] == pytest.approx(400 * (30 + 240 * 10 / 80 + 240 / 4) / 600)
    # a missing distance falls back to equal driving, and says so
    r = door_van([10, None, 60], [1, 1, 1])
    assert r["lines"]["delivery"].tolist() == pytest.approx([400 / 3] * 3) and r["notes"]


# ---------------------------------------------------------------- courier card
def charges(n=3000, per="unit", seed=0):
    rng = np.random.default_rng(seed)
    d = pd.DataFrame({"order_id": [f"C{i}" for i in range(n)], "weight_kg": rng.uniform(0.2, 20, n).round(2),
                      "units": rng.integers(1, 4, n), "distance_km": rng.uniform(5, 900, n).round(1),
                      "date": pd.date_range("2026-01-01", periods=60).repeat(n // 60).strftime("%Y-%m-%d")})
    price = lambda kg: 3 + 0.4 * kg + 0.01 * d["distance_km"]  # noqa: E731
    d["charge"] = price(d["weight_kg"]) * d["units"] if per == "unit" else price(d["weight_kg"] * d["units"])
    d["charge"] *= rng.lognormal(0, 0.05, n)
    return d


@pytest.mark.parametrize("per", ["unit", "order"])
def test_card_is_learned_and_tested_on_newer_charges(per):
    r = courier.fit(charges(per=per))
    assert r["per"] == per and r["test"]["error_pct"] < 15 < r["one_price_error_pct"]
    assert (np.diff(r["card"].grid, axis=0) >= 0).all() and (np.diff(r["card"].grid, axis=1) >= 0).all()


def test_the_newest_charges_do_not_help_their_own_test():
    d = charges()
    d.loc[d["date"] >= "2026-02-20", "charge"] *= 2
    r = courier.fit(d)
    assert r["test"]["explained_pct"] < 60 and any("prices have moved" in n for n in r["notes"])


def test_courier_card_prices_units_or_whole_orders():
    table = [(1, 100, 5), (1, 500, 8), (10, 100, 9), (10, 500, 14)]
    p = setup(destinations="door", door_delivery="courier", courier_pricing="card", door_failed_share=0)
    d = orders(("A", "LAMP", 3), ("B", "LAMP", 1), ("C", "LAMP", 30))
    d["distance_km"] = [80, 300, 80]
    want = {"unit": [15, 8, 150], "order": [9, 8, 9]}
    for per, price in want.items():
        card = courier.Card(pd.DataFrame(table, columns=["max_kg", "max_km", "price"]).assign(per=per))
        r = cost_engine.cost_lines(d, products({**LAMP, "weight_kg": 0.9}), p, card)
        assert r["lines"]["delivery"].tolist() == pytest.approx(price)
        assert any("heavier or farther" in w for w in r["warnings"]) == (per == "order")
    assert "delivery" in cost_engine.cost_lines(d, products(), p, card)["missing"]  # no weight, no price
    with pytest.raises(ValueError, match="courier_card.csv"):
        cost_engine.cost_lines(d, products(), p)
    with pytest.raises(ValueError, match="every max_km"):
        courier.Card(pd.DataFrame(table[:3], columns=["max_kg", "max_km", "price"]))


# ---------------------------------------------------------------- paid time and close calls
def test_productive_share_comes_from_the_wages_bill():
    one = orders(("A", "LAMP", 1, "door"))
    r = cost_engine.analyse(one, products(), setup(), wages_bill=2.0)
    share = r["bills"][0]["productive_share"]
    assert share == pytest.approx(0.70)  # 7 minutes of work at 12 an hour is 1.40
    r = cost_engine.analyse(one, products(), setup(productive_share=share), wages_bill=2.0)
    assert r["bills"][0]["explained_pct"] == 100.0 and r["bills"][0]["productive_share"] == pytest.approx(share)
    with pytest.raises(ValueError, match="more than the wages bill"):
        cost_engine.analyse(one, products(), setup(), wages_bill=1.0)
    assert "work" in cost_engine.cost_lines(one, products(), setup(productive_share="unknown"))["missing"]


def test_a_result_smaller_than_the_usual_error_is_not_called():
    # cost 13.45 and unit cost 40: 53.45 breaks even
    r = cost_engine.analyse(orders(*((n, "LAMP", 1, "door", None, None, v) for n, v in
                                     (("A", 50), ("B", 53), ("C", 55), ("D", 60)))), products(), setup())
    assert r["orders"].set_index("order_id")["verdict"].to_dict() == {
        "A": "loses", "B": "too close to call", "C": "too close to call", "D": "earns"}


# ---------------------------------------------------------------- unknowns
def test_unknown_rate_is_reported_and_total_is_a_floor():
    r = cost_engine.analyse(orders(("A", "LAMP", 1, "door", None, None, 100), ("B", "LAMP", 1, "door", None, None, 41)),
                            products(), setup(rent_per_pallet_day="unknown"))
    s = cost_engine.summary(r)
    assert s["total_is_a_floor"] and list(s["missing"]) == ["storage"]
    # a loss is certain even with a cost missing; a profit is not
    assert s["verdicts"] == {"loses": 1, "not sure": 1}
    assert "At least" in cost_engine.report_markdown(r)


def test_example_rates_are_named():
    r = cost_engine.analyse(orders(("A", "LAMP", 1, "door")), products(), setup(rent_per_pallet_day="unknown"), use_examples=True)
    s = cost_engine.summary(r)
    assert s["example_rates_used"] == ["rent_per_pallet_day"] and not s["total_is_a_floor"]
    assert "Example rates, not yours" in cost_engine.report_markdown(r)


def test_unknown_product_and_missing_facts_do_not_become_zero_cost():
    r = cost_engine.analyse(orders(("A", "GHOST", 1, "door", None, None, 100), ("B", "LAMP", 1, "door", None, None, 100)),
                            products(), setup())
    by = r["orders"].set_index("order_id")
    assert by.loc["A", "incomplete"] and by.loc["A", "verdict"] == "no margin data"
    assert by.loc["B", "verdict"] == "earns"
    assert "1 of 2 lines" in r["missing"]["storage"][0]
    assert any("GHOST" in w for w in r["warnings"])


def test_bad_input_is_refused():
    with pytest.raises(ValueError, match="not finished"):
        cost_engine.cost_lines(orders(("A", "LAMP", 1, "door")), products(), SetupProfile())
    with pytest.raises(ValueError, match="no destination column"):
        cost_engine.cost_lines(orders(("A", "LAMP", 1)), products(), setup())
    with pytest.raises(ValueError, match="door_share"):
        cost_engine.cost_lines(orders(("A", "LAMP", 1)), products(), setup(mix_source="per_product"))


def test_app_fee_needs_revenue():
    p = setup(destinations="door", door_delivery="app_fee", app_fee_per_order=2, app_fee_share="20%")
    r = cost_engine.cost_lines(orders(("A", "LAMP", 1, None, None, None, 100)), products(), p)
    assert r["lines"]["delivery"].iloc[0] == pytest.approx(22) and not r["missing"]
    assert "delivery" in cost_engine.cost_lines(orders(("A", "LAMP", 1)), products(), p)["missing"]


def test_labour_standards_fill_blanks_only():
    std = pd.DataFrame({"activity": ["picking", "packing"], "department": "Home", "sku_class": "small", "min_per_unit": [1.5, 1.0]})
    p = pd.DataFrame([{**LAMP, "department": "Home", "sku_class": "small", "door_minutes": 9},
                      {**LAMP, "product": "CUP", "department": "Home", "sku_class": "small", "door_minutes": None},
                      {**LAMP, "product": "BED", "department": "Bulky", "sku_class": "large", "door_minutes": None}])
    out = cost_engine.minutes_from_standards(p, std)["door_minutes"].tolist()
    assert out[:2] == [9, 2.5] and np.isnan(out[2])


# ---------------------------------------------------------------- demo, tools, commands
@pytest.mark.parametrize("seed", [5, 1, 2])
def test_demo_beats_one_flat_cost(seed):
    x = cost_demo.run(days=15, seed=seed)
    g = x["grade"]
    assert not x["result"]["missing"]
    assert g["bills"]["vans_and_trucks"]["explained_pct"] == 100.0
    assert 88 < g["bills"]["warehouse_wages"]["explained_pct"] < 112  # the share comes from the month before
    lose = g["losing_door_orders"]["engine"]
    assert lose["missed"] < 0.1 * lose["really_lose"] and lose["flagged_and_right"] > 0.85 * lose["flagged"]
    assert g["door_order_error_pct"]["engine"] < 15 < 38 < g["door_order_error_pct"]["one_flat_cost"]


def test_every_result_says_it_is_experimental():
    out = cost_pack.run_demo(days=3)
    assert out["summary"]["status"].startswith("Experimental") and "> Experimental" in out["report_markdown"]


def test_same_answers_same_result():
    a, b = (cost_engine.summary(cost_demo.run(days=5)["result"]) for _ in range(2))
    assert a == b


def test_assistant_flow():
    assert cost_pack.cost_setup_next()["ask"]["id"] == "business"
    bad = cost_pack.cost_setup_answer("business", "a bit of everything")
    assert not bad["saved"] and "Choose one of" in bad["problem"]
    good = cost_pack.cost_setup_answer("business", "warehouse")
    assert good["saved"] and good["next"]["ask"]["id"] == "destinations"
    cost_pack.cost_setup_answer("currency", "unknown")
    assert cost_pack.cost_setup_review()["unknown"] == ["currency"]


def test_commands_end_to_end(home, capsys):
    main(["cost", "template", "--out", str(home / "t")])
    main(["cost", "setup", "--reset", "--answer", *(f"{k}={v}" for k, v in cost_demo.ANSWERS.items())])
    assert "Setup is complete" in capsys.readouterr().out
    t = home / "t"
    main(["cost", "run", str(t / "orders_template.csv"), str(t / "products_template.csv"),
          "--mapping", str(t / "cost_mapping.json"), "--transport-bill", "410", "--json"])
    s = json.loads(capsys.readouterr().out)
    assert s["orders"] == 1 and s["bills"][0]["paid"] == 410 and not s["missing"]
    charges().to_csv(home / "charges.csv", index=False)
    main(["cost", "courier", str(home / "charges.csv")])
    assert "one price" in capsys.readouterr().out and cost_pack.load_card().per == "unit"
    main(["cost", "demo", "--days", "3"])
    assert "Graded against the hidden truth" in capsys.readouterr().out
    # the demo must not touch the user's own setup or results
    assert SetupProfile.load().get("wage_per_hour") == 12 and (home / "home" / "cost_report.md").exists()
