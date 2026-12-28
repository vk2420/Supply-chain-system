"""The daily brief: one page, two answers, each with its reason.

    1. People   tomorrow's headcount per activity      (labour pack)
    2. Reorders what to order today and why            (inventory pack)

It chains the packs in a fixed order and only shows what needs a decision,
the way a good shift handover does. Every line says which numbers produced
it, so a supervisor can disagree with a reason rather than with a black box.

Sources, from the workspace or from arguments:

- labour:   volumes.csv, task_log.csv, roster.csv (from `sca import` or `sca generate`)
- reorders: a sales history CSV (date, item, qty, optional location) and a stock
            CSV (item, location, on_hand, on_order)

`sca brief --demo` builds a fictional site and runs both. Stockout risks for
dark stores moved to https://github.com/vk2420/Quick-commerce-for-all.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import inventory_data, inventory_sim, synthetic, workspace
from .agents import Coordinator
from .inventory_data import DemandMatrix
from .inventory_sim import InventoryConfig

CONFIG_FILE = "brief.json"


# ------------------------------------------------------------------- 1. people
def people(date: str | None = None, absent: list[str] | None = None) -> dict:
    vol = workspace.load("volumes.csv")
    date = date or (pd.Timestamp(vol["date"].max()) + pd.Timedelta(days=1)).date().isoformat()
    run = Coordinator().run_day(date, absent)
    res = {r["agent"]: r for r in run["results"]}
    if "planning" not in res:
        return {"date": date, "error": run["report"]}
    plan = res["planning"]["data"]
    flows = workspace.activity_flows()
    fc = workspace.load("forecast.csv")
    v = vol.copy()
    v["date"] = pd.to_datetime(v["date"])
    t = pd.Timestamp(date)
    same = v[(v["date"] < t) & (v["date"] >= t - pd.Timedelta(days=28)) & (v["date"].dt.day_of_week == t.day_of_week)]
    usual = {"inbound": same.groupby("date")["inbound_units"].sum().mean(),
             "outbound": same.groupby("date")["outbound_units"].sum().mean()}
    units = {"inbound": int(fc["inbound_units"].sum()), "outbound": int(fc["outbound_units"].sum())}
    rows = []
    for s in plan["summary"]:
        flow = flows.get(s["activity"], "outbound")
        u, base = units[flow], usual[flow]
        vs = f"{u / base - 1:+.0%} on the usual {t.day_name()}" if base and np.isfinite(base) else "no same-weekday history"
        known = s.get("known_hours", 0)
        why = (f"{u:,} units {flow} forecast ({vs}){', less what is booked' if known else ''} = {s['forecast_hours']:.0f} standard hours; "
               f"x{s['margin_uplift']:.2f} safety margin{f'; +{known:.0f} h booked or backlog' if known else ''} -> {s['workload_hours']:.0f} h / "
               f"{plan['productive_hours_per_person']:.1f} h per person")
        if s["cross_trained_moves"]:
            why += f"; {s['cross_trained_moves']} borrowed from another activity"
        if s.get("overtime_hours", 0) > 0:
            why += f"; {s['overtime_hours']:.0f} h overtime"
        if s.get("flex_hours", 0) >= 0.5:
            why += f"; {s['flex_hours']:.0f} h from flex/temp staff"
        if s["shortfall_hours"] > 0:
            why += f"; SHORT by {s['shortfall_hours']:.0f} h even with everyone on"
        if plan.get("site_closed"):
            why = "site closed or no work forecast"
        rows.append({"activity": s["activity"], "headcount": int(s["headcount"]), "because": why})
    return {"date": date, "headcount": int(sum(r["headcount"] for r in rows)),
            "spare": len(plan["spare_workers"]), "absent": plan["absent"],
            "target_coverage": plan["safety_margin"]["target_coverage"],
            "core_coverage_pct": plan.get("core_coverage_pct"),
            "rows": rows, "warnings": [w for r in run["results"] for w in r["warnings"]]}


# ----------------------------------------------------------------- 2. reorders
def reorders(m: DemandMatrix, stock: pd.DataFrame, cfg: InventoryConfig | None = None, top: int = 15,
             missing_is_zero: bool = False) -> dict:
    cfg = cfg or InventoryConfig()
    params = inventory_sim.current_parameters(m, cfg, None)
    orders = inventory_sim.propose_orders(params, stock, cfg, missing_is_zero)
    workspace.save(orders, "brief_orders.csv")
    rows = []
    for o in orders.head(top).itertuples():
        rows.append({"item": o.item, "location": o.location, "order_qty": float(o.order_qty),
                     "because": (f"stock + on order {o.position:.0f} = {o.days_of_cover:.1f} days of cover at "
                                 f"{o.daily_demand:.1f} a day, at or below the reorder point "
                                 f"{o.min_reorder_point:.0f} that covers the {cfg.lead_time}-day lead time at "
                                 f"{cfg.fill_rate:.0%} fill; order up to {o.max_order_up_to:.0f}")})
    urgent = orders[orders["days_of_cover"] < cfg.lead_time]
    return {"lines": int(len(orders)), "units": float(orders["order_qty"].sum()),
            "urgent_lines": int(len(urgent)), "lead_time_days": cfg.lead_time, "fill_rate": cfg.fill_rate,
            "rows": rows, "warnings": orders.attrs["warnings"], "file": str(workspace.path("brief_orders.csv")),
            "method": "min-max per item and location on sales history (inventory_sim.current_parameters)"}


# -------------------------------------------------------------------- the brief
def load_config() -> dict:
    p = workspace.path(CONFIG_FILE)
    return json.loads(p.read_text()) if p.exists() else {}


def build(date: str | None = None, sales: str | None = None, stock: str | None = None,
          absent: list[str] | None = None, lead_time: int | None = None, fill_rate: float | None = None,
          missing_stock_is_zero: bool | None = None) -> dict:
    cfg = load_config()
    sales = sales or cfg.get("sales")
    stock = stock or cfg.get("stock")
    out: dict = {"sections": [], "skipped": {}}
    try:
        out["people"] = people(date, absent)
        out["sections"].append("people")
    except FileNotFoundError as e:
        out["skipped"]["people"] = f"no labour data ({e.args[0].split(' not found')[0]}); run `sca import` or `sca generate`"
    if sales and stock:
        m, _ = inventory_data.load(sales)
        st = pd.read_csv(stock, dtype={"item": str, "location": str})
        ic = InventoryConfig(lead_time=lead_time or cfg.get("lead_time", 3),
                             review_period=1, fill_rate=fill_rate or cfg.get("fill_rate", 0.95))
        out["reorders"] = reorders(m, st, ic, missing_is_zero=missing_stock_is_zero or cfg.get("missing_stock_is_zero", False))
        out["sections"].append("reorders")
    elif sales:
        out["skipped"]["reorders"] = "no stock file (item, location, on_hand, on_order)"
    else:
        out["skipped"]["reorders"] = "needs a sales history file (date, item, qty, optional location) and a stock file"
    if cfg.get("qcom_sales"):
        out["skipped"]["stockout risks"] = ("brief.json has qcom_sales; dark-store briefs moved to `qcom brief` in "
                                            "https://github.com/vk2420/Quick-commerce-for-all")
    out["warnings"] = [f"{s}: {w}" for s in ("people", "reorders") for w in out.get(s, {}).get("warnings", [])]
    out["report_markdown"] = markdown(out)
    workspace.home().mkdir(parents=True, exist_ok=True)
    workspace.path("brief.md").write_text(out["report_markdown"])
    out["files"] = [str(workspace.path("brief.md"))] + ([out["reorders"]["file"]] if "reorders" in out else [])
    return out


def markdown(b: dict) -> str:
    L = ["# Daily brief", ""]
    head = []
    if "people" in b:
        p = b["people"]
        head.append(f"**People:** {p['headcount']} on shift for {p['date']} "
                    f"(planned to cover {p['target_coverage']:.0%} of days), {p['spare']} spare.")
    if "reorders" in b:
        r = b["reorders"]
        head.append(f"**Reorders:** {r['lines']} lines, {r['units']:,.0f} units; {r['urgent_lines']} have less cover than "
                    f"the {r['lead_time_days']}-day lead time.")
    L += [f"- {h}" for h in head] + [""]
    if b.get("warnings"):
        L += ["**Check before you act:**", ""] + [f"- {w}" for w in b["warnings"]] + [""]
    if "people" in b:
        p = b["people"]
        L += [f"## 1. Headcount for {p['date']}", "", "| activity | people | because |", "|---|---:|---|"]
        L += [f"| {r['activity']} | {r['headcount']} | {r['because']} |" for r in p["rows"]]
        L += [""]
    if "reorders" in b:
        r = b["reorders"]
        L += [f"## 2. Reorders (top {len(r['rows'])} of {r['lines']})", "",
              "| item | location | order | because |", "|---|---|---:|---|"]
        L += [f"| {x['item']} | {x['location']} | {x['order_qty']:,.0f} | {x['because']} |" for x in r["rows"]]
        L += ["", f"All lines: {r['file']}", ""]
    for sec, why in b["skipped"].items():
        L.append(f"- skipped {sec}: {why}")
    L += ["", "Every number above comes from the engines; the reasons show which inputs drove it. "
          "Disagree with a reason, not with the total: fix the input and re-run."]
    return "\n".join(L)


# ------------------------------------------------------------------------ demo
def demo(seed: int = 11) -> dict:
    """Fictional warehouse with its SKU sales and stock, then the brief. No data or keys needed."""
    home = workspace.home()
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig()), home)
    sales, stock = synthetic.sku_sales(seed=seed)
    sales_path = workspace.save(sales, "demo_sales.csv")
    stock_path = workspace.save(stock, "demo_stock.csv")
    (home / CONFIG_FILE).write_text(json.dumps({"sales": str(sales_path), "stock": str(stock_path),
                                                "lead_time": 3, "fill_rate": 0.95}, indent=2))
    return build()
