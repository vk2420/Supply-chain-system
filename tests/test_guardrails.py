"""Try to break the guardrails: bad stock files, unknown ids, invented numbers."""

import asyncio

import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import brief, importer, inventory_sim, workspace
from supply_chain_agents.answer_check import Ledger


# ---------------------------------------------------------------- stock file
@pytest.fixture
def params():
    n = 6
    return pd.DataFrame({"item": [f"SKU-{i}" for i in range(n)], "location": "North", "abc": "A",
                         "daily_demand": 10.0, "min_reorder_point": 50.0, "max_order_up_to": 100.0})


def _stock(**changes):
    st = pd.DataFrame({"item": [f"SKU-{i}" for i in range(6)], "location": "North",
                       "on_hand": [20.0] * 6, "on_order": [0.0] * 6})
    for c, v in changes.items():
        st[c] = v
    return st


def _propose(params, stock, **kw):
    o = inventory_sim.propose_orders(params, stock, **kw)
    return list(o["item"]), " | ".join(o.attrs["warnings"])


def test_clean_stock_orders_everything_without_warnings(params):
    assert _propose(params, _stock()) == ([f"SKU-{i}" for i in range(6)], "")


def test_real_zero_stock_is_still_ordered(params):
    items, warnings = _propose(params, _stock(on_hand=0))
    assert len(items) == 6 and not warnings


def test_missing_stock_is_unknown_not_zero(params):
    items, warnings = _propose(params, _stock().head(2))
    assert items == ["SKU-0", "SKU-1"]
    assert "4 of 6" in warnings and "SKU-2 at North" in warnings
    items, warnings = _propose(params, _stock().head(2), missing_is_zero=True)
    assert len(items) == 6 and "read as zero stock" in warnings


@pytest.mark.parametrize("value, reason", [(-500.0, "negative"), (np.nan, "blank"), ("n/a", "blank"), (np.inf, "blank")])
def test_bad_quantity_gets_no_order_even_when_missing_is_zero(params, value, reason):
    st = _stock().astype({"on_hand": object})
    st.loc[0, "on_hand"] = value
    items, warnings = _propose(params, st, missing_is_zero=True)
    assert "SKU-0" not in items and len(items) == 5
    assert reason in warnings and "SKU-0" in warnings


def test_duplicate_and_unmatched_rows_are_reported(params):
    st = pd.concat([_stock(), _stock().head(1), _stock().head(1).assign(item="TYPO")])
    items, warnings = _propose(params, st)
    assert "SKU-0" not in items and len(items) == len(set(items)) == 5
    assert "more than one stock row" in warnings and "1 stock rows match nothing" in warnings


def test_stock_file_without_needed_columns_is_refused(params):
    with pytest.raises(ValueError, match="on_hand"):
        inventory_sim.propose_orders(params, _stock().drop(columns="on_hand"))
    assert "no on_order column" in _propose(params, _stock().drop(columns="on_order"))[1]


# ------------------------------------------------------- warnings in the brief
@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setenv("SCA_HOME", str(tmp_path_factory.mktemp("brief")))
    yield brief.demo()
    mp.undo()


def test_clean_demo_has_no_warnings(demo):
    assert demo["warnings"] == [] and "Check before you act" not in demo["report_markdown"]


def test_partial_stock_file_does_not_inflate_the_brief(demo):
    few = workspace.path("few.csv")
    pd.read_csv(workspace.path("demo_stock.csv")).head(5).to_csv(few, index=False)
    out = brief.build(stock=str(few))
    assert out["reorders"]["lines"] <= 5
    top = out["report_markdown"].split("## 1.")[0]
    assert "Check before you act" in top and "not in the stock file" in top


def test_absences_unknown_ids_and_shortages_are_visible(demo):
    ids = workspace.load("roster.csv")["worker_id"].tolist()
    out = brief.build(absent=["NOBODY"])
    assert out["people"]["absent"] == 0 and "NOBODY" in out["report_markdown"].split("## 1.")[0]
    assert out["people"]["headcount"] + out["people"]["spare"] == len(ids)      # nobody was taken off
    out = brief.build(absent=ids[:45])
    assert out["people"]["absent"] == 45 and out["people"]["headcount"] <= len(ids) - 45
    assert "SHORT by" in out["report_markdown"]


def test_junk_import_is_refused_and_keeps_old_data(demo, tmp_path):
    before = workspace.path("task_log.csv").read_bytes()
    junk = tmp_path / "junk.csv"
    pd.DataFrame({"a": [1], "b": ["x"]}).to_csv(junk, index=False)
    assert not importer.import_history(str(junk))["ok"]
    assert workspace.path("task_log.csv").read_bytes() == before


# --------------------------------------------------------- invented numbers
@pytest.fixture
def ledger(demo):
    led = Ledger()
    led.record("daily_brief", {"demo": True}, demo)
    return led


def test_true_answers_pass(ledger, demo):
    p, r, k = demo["people"], demo["reorders"], demo["risks"]
    row, order = p["rows"][2], r["rows"][0]
    good = [demo["report_markdown"], row["because"],
            f"You need {p['headcount']} people on {p['date']}, with {p['spare']} spare.",
            f"1. {row['activity'].title()}: {row['headcount']} people.",
            f"Order {order['order_qty']:,.0f} of {order['item']} for {order['location']}.",
            f"About {k['lost_share_last7']:.0%} of demand was lost.", "Nothing needs a decision today."]
    for text in good:
        res = ledger.check(text)
        assert res["ok"], (text[:80], res["unsupported"][:3], res["misplaced"][:3])


def test_invented_values_are_caught(ledger, demo):
    p = demo["people"]
    bad = [f"You need {p['headcount'] * 7 + 0.37} people.", "Order 98,765 units today.", "SNK-999 is out of stock.",
           "The plan is for 2031-01-01.", "Lost demand was 63.21%.", "Agency cost is 4321.5 a day."]
    for text in bad:
        res = ledger.check(text)
        assert not res["ok"] and res["unsupported"], text


def test_another_items_number_is_misplaced(ledger, demo):
    rows = {r["activity"]: r["headcount"] for r in demo["people"]["rows"]}
    assert ledger.check(f"Picking needs {rows['picking']}, packing needs {rows['packing']}.")["ok"]
    res = ledger.check(f"Picking needs {rows['packing']}, packing needs {rows['picking']}.")
    assert not res["ok"] and len(res["misplaced"]) == 2


def test_inputs_are_labelled_and_an_empty_ledger_supports_nothing():
    led = Ledger()
    assert not led.check("You need 40 people.")["ok"]
    led.record("single_sku_policy", {"daily_demand": 41.0}, {"eoq": 383.2})
    res = led.check("At 41 a day, order 383.")
    assert res["ok"] and [x["value"] for x in res["from_inputs"]] == ["41"]


def test_small_numbers_are_not_rounded_into_existence():
    led = Ledger()
    led.record("t", {}, {"share": 0.8, "hours": 260.41})
    assert led.check("260 hours, 260.4 hours, 80%")["ok"]
    assert not led.check("1 person")["ok"] and not led.check("260.5 hours")["ok"]


def test_server_records_tools_and_checks_answers():
    from supply_chain_agents.mcp_server import build_server
    server = build_server()

    async def go():
        tools = {t.name: t for t in await server.list_tools()}
        assert "daily_demand" in str(tools["single_sku_policy"])           # wrapping keeps the signature
        await server.call_tool("single_sku_policy", {"daily_demand": 40, "demand_sd": 12, "lead_time": 5})
        good = await server.call_tool("check_answer", {"answer": "Reorder at 777777 units."})
        return tools, str(good)

    tools, res = asyncio.run(go())
    assert "check_answer" in tools and "777777" in res and "Do not send" in res
    assert "check_answer" in server.instructions
