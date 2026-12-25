"""Cost-to-serve pack: asks how a business works, then costs every order.

    setup questions (code)  ->  saved profile  ->  cost engine  ->  report
             ^
             assistant asks and explains; it never fills in an answer or a cost
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from . import cost_demo as demo_company
from . import cost_engine as engine
from . import courier, workspace
from .core import apply_mapping
from .cost_setup import FILE, SetupProfile, describe
from .packs import Pack

INSTRUCTIONS = (
    "Cost to serve (experimental): an estimate of what each order costs, and which orders may lose money. Always pass "
    "on the status line of the result, and do not recommend action on a single order from its cost alone. Orders marked "
    "'too close to call' are neither losing nor earning: say so. Start with cost_setup_next and ask "
    "the user the question it returns, one at a time, in plain words. If their reply is vague, say which allowed "
    "answer you think it means and wait for them to confirm before calling cost_setup_answer. Never answer a setup "
    "question for the user and never suggest a rate as if it were theirs; 'unknown' is a valid answer. When setup is "
    "done, run cost_to_serve on their order and product files. Every cost comes from these tools. If a courier charges by weight and distance, learn the price "
    "card from past charges with cost_courier_card first. If total_is_a_floor "
    "is true, say 'at least' and name what is missing. If example_rates_used is not empty, say so before any figure."
)


# ---------------------------------------------------------------- shared by CLI and MCP
def _read(path: str, table: str, mapping: str | None) -> pd.DataFrame:
    raw = pd.read_csv(path, dtype={"order_id": str, "product": str, "route_id": str, "store": str, "customer": str})
    if not mapping:
        return raw
    m = json.loads(Path(mapping).read_text()).get(table)
    if not m:
        return raw
    # codes stay text, so 007 does not become 7
    raw = pd.read_csv(path, dtype={src: str for col, src in m["columns"].items()
                                   if src and col in ("order_id", "product", "route_id", "store", "customer")})
    return apply_mapping(raw, m["columns"], m.get("values"))


def run(orders_file: str, products_file: str, mapping: str | None = None, use_examples: bool = False,
        use_labour_standards: bool = False, transport_bill: float | None = None,
        warehouse_bill: float | None = None, wages_bill: float | None = None) -> dict:
    products = _read(products_file, "products", mapping)
    if use_labour_standards:
        products = engine.minutes_from_standards(products, workspace.load("standards.csv"))
    r = engine.analyse(_read(orders_file, "orders", mapping), products, SetupProfile.load(), use_examples,
                       transport_bill, warehouse_bill, wages_bill, load_card())
    return _write(r, "Cost to serve", "cost")


def load_card() -> courier.Card | None:
    p = workspace.path(courier.FILE)
    return courier.Card(pd.read_csv(p)) if p.exists() else None


def learn_card(charges_file: str) -> dict:
    """Learn the courier card from past charges, save it, and report how it did on the newest orders."""
    r = courier.fit(pd.read_csv(charges_file, dtype={"order_id": str}))
    f = workspace.save(r.pop("card").table(), courier.FILE)
    return {**r, "file": str(f)}


def run_demo(days: int = 30, seed: int = 5) -> dict:
    x = demo_company.run(days, seed)
    out = _write(x["result"], "Cost to serve demo: a fictional home-goods company", "cost_demo",
                 demo_company.grade_markdown(x["grade"]))
    out["summary"]["grade_vs_hidden_truth"] = x["grade"]
    return out


def _write(r: dict, title: str, prefix: str, extra: str = "") -> dict:
    md = engine.report_markdown(r, title) + ("\n" + extra if extra else "")
    home = workspace.home()
    home.mkdir(parents=True, exist_ok=True)
    (home / f"{prefix}_report.md").write_text(md)
    files = [str(home / f"{prefix}_report.md")]
    for name in ("orders", "by_product", "by_product_destination", "by_area", "by_store"):
        if len(r[name]):
            files.append(str(workspace.save(r[name].round(4), f"{prefix}_{name}.csv")))
    return {"report_markdown": md, "summary": engine.summary(r), "files": files}


def write_templates(out_dir: str) -> list[str]:
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for schema in (engine.ORDERS, engine.PRODUCTS, courier.CHARGES, courier.CARD):
        p = out / f"{schema.name.replace(' ', '_')}_template.csv"
        schema.template().to_csv(p, index=False)
        files.append(str(p))
    m = {s.name: {"columns": {f.name: f.name for f in s.fields}, "values": {}} for s in (engine.ORDERS, engine.PRODUCTS)}
    p = out / "cost_mapping.json"
    p.write_text(json.dumps(m, indent=2))
    return [*files, str(p)]


# ---------------------------------------------------------------- MCP tools
def cost_setup_next() -> dict:
    """The next setup question to ask the user, with its allowed answers, or done=true when setup is complete."""
    p = SetupProfile.load()
    q = p.next_question()
    left = len(p.unanswered())
    if q is None:
        return {"done": True, "unknown": p.unknown(), "next_step": "run cost_to_serve"}
    return {"done": False, "questions_left_for_now": left, "ask": describe(q)}


def cost_setup_answer(question_id: str, answer: str) -> dict:
    """Save the user's own answer to one setup question. Rejects anything outside the allowed answers.

    answer: one of the allowed answers, a number, a percentage such as 5%, or 'unknown'.
    An earlier answer can be changed the same way at any time.
    """
    p = SetupProfile.load()
    try:
        saved = p.answer(question_id, answer)
    except ValueError as e:
        return {"saved": False, "problem": str(e)}
    p.save()
    return {"saved": True, "question_id": question_id, "saved_as": saved, "next": cost_setup_next()}


def cost_setup_review() -> dict:
    """Every setup answer saved so far, what is still unanswered and what the user said they do not know."""
    p = SetupProfile.load()
    active = p.active()
    return {"answers": {q.id: p.answers[q.id] for q in active if q.id in p.answers},
            "unanswered": p.unanswered(), "unknown": p.unknown(), "file": str(workspace.path(FILE))}


def cost_to_serve(orders_file: str, products_file: str, mapping_file: str | None = None,
                  use_example_rates: bool = False, use_labour_standards: bool = False,
                  transport_bill: float | None = None, warehouse_bill: float | None = None,
                  wages_bill: float | None = None) -> dict:
    """Experimental. What each order costs, by the saved setup: orders that lose money, cost by step, product, area and store.

    orders_file: CSV with order_id, date, product, units (optional destination, route_id, store, area,
    distance_km, visits, revenue).
    products_file: CSV with product and any of unit_cost, units_per_pallet, days_in_stock, weight_kg,
    two_person, assembly_minutes.
    use_example_rates: fill unknown rates with labelled examples; only when the user asks for it.
    use_labour_standards: warehouse minutes from the labour pack, by department and sku_class.
    transport_bill, warehouse_bill, wages_bill: what was really paid for the same orders, to check the engine against.
    wages_bill also returns the productive_share to save for next month.
    """
    out = run(orders_file, products_file, mapping_file, use_example_rates, use_labour_standards, transport_bill,
              warehouse_bill, wages_bill)
    return {"summary": out["summary"], "files": out["files"]}


def cost_courier_card(charges_file: str) -> dict:
    """Learn the courier's price card by weight and distance from past charges, and save it for cost_to_serve.

    charges_file: CSV with order_id, date, weight_kg (per unit), distance_km, charge and optional units.
    The result says how far off the card was on the newest orders, which it had not seen, against one flat price.
    """
    return learn_card(charges_file)


def cost_demo(seed: int = 5) -> dict:
    """Cost to serve on a fictional home-goods company, graded against its hidden true costs. Needs no data or setup."""
    out = run_demo(seed=seed)
    return {"summary": out["summary"], "files": out["files"]}


def cost_templates(out_dir: str) -> dict:
    """Write example order and product files and a column mapping to a folder."""
    return {"files": write_templates(out_dir)}


def pack() -> Pack:
    return Pack(name="cost-to-serve",
                description="Setup questions, then the real cost of each order across warehouse, stock and delivery",
                instructions=INSTRUCTIONS,
                tools=[cost_setup_next, cost_setup_answer, cost_setup_review, cost_to_serve, cost_courier_card,
                       cost_demo, cost_templates])
