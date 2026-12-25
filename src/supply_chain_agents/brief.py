"""The daily brief: one page, three answers, each with its reason.

    1. People   tomorrow's headcount per activity      (labour pack)
    2. Reorders what to order today and why            (inventory pack, on recovered demand)
    3. Risks    dark-store SKUs most likely to run out tomorrow (quick commerce pack)

It chains the packs in a fixed order and only shows what needs a decision,
the way a good shift handover does. Every line says which numbers produced
it, so a supervisor can disagree with a reason rather than with a black box.

Sources, from the workspace or from arguments:

- labour:   volumes.csv, task_log.csv, roster.csv (from `sca import` or `sca generate`)
- risks:    a quick commerce daily sales CSV with oos_hours; the list is the 5% of
            store x SKU pairs most likely to lose sales tomorrow (see docs/quick-commerce.md)
- reorders: a stock CSV (item, location, on_hand, on_order). Demand comes from the
            quick commerce file with stockout hours added back, so a SKU that sold
            little because it was empty is not under-ordered again.

`sca brief --demo` builds a fictional site and brand and runs all three.
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from . import inventory_sim, qcom, qcom_data, synthetic, workspace
from .agents import Coordinator
from .core import ValidationReport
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
        why = (f"{u:,} units {flow} forecast ({vs}) = {s['forecast_hours']:.0f} standard hours; "
               f"x{s['margin_uplift']:.2f} safety margin -> {s['workload_hours']:.0f} h / "
               f"{plan['productive_hours_per_person']:.1f} h per person")
        if s["cross_trained_moves"]:
            why += f"; {s['cross_trained_moves']} borrowed from another activity"
        if s.get("overtime_hours", 0) > 0:
            why += f"; {s['overtime_hours']:.0f} h overtime"
        if s.get("flex_hours", 0) > 0:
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


# ------------------------------------------------------- 2. risks (dark stores)
def risks(panel: qcom_data.Panel, top: int = 10, recent_days: int = 7,
          list_share: float = 0.05) -> tuple[dict, np.ndarray]:
    """Store x SKU pairs most likely to lose sales tomorrow, with a refill suggestion.

    The list is the top list_share of listed pairs by P(runs out tomorrow) x units
    lost if it does (qcom.stockout_risk). It used to hold every pair that ran out
    twice in a week, which on open dark-store data was 81% of everything.
    """
    demand = qcom.recover_demand(panel)
    sales = np.nan_to_num(panel.sales)
    listed = ~np.isnan(panel.sales)
    d = np.nan_to_num(demand)
    r = slice(-recent_days, None)
    lost7 = np.where(listed[:, r], d[:, r] - sales[:, r], 0).sum(1)
    last28 = slice(-28, None)
    ran_out = listed[:, last28] & (np.nan_to_num(panel.in_stock_share[:, last28], nan=1) < qcom.CLEAN)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        # On a day the shelf emptied, units sold = what was put on it: the refill actually used.
        refill = np.nanmedian(np.where(ran_out, sales[:, last28], np.nan), axis=1)
        need_p90 = np.nanquantile(np.where(listed[:, last28], d[:, last28], np.nan), 0.9, axis=1)
    risk = qcom.stockout_risk(panel, demand, list_share=list_share)
    total_lost = float(lost7.sum())
    rows = []
    for i, x in zip(risk.index[:top], risk.head(top).itertuples()):
        why = (f"ran out on {x.stockout_days_last7} of the last 7 days"
               f"{', including yesterday' if x.ran_out_yesterday else ''}; pairs like that ran out the next day "
               f"{x.p_out_tomorrow:.0%} of the time here; if it does, about {x.expected_lost_if_out:.1f} units are lost "
               f"({x.mean_daily_demand_last7:.1f} a day, {1 - x.in_stock_share_last7:.0%} of it in empty hours)")
        do = "check the shelf and the next delivery"
        if np.isfinite(refill[i]) and np.isfinite(need_p90[i]) and need_p90[i] > refill[i]:
            why += f"; on days it ran out it sold about {refill[i]:.0f} (the refill it gets), demand reaches {np.ceil(need_p90[i]):.0f} on 1 day in 10"
            do = f"raise the daily refill from about {refill[i]:.0f} to {np.ceil(need_p90[i]):.0f} units"
        rows.append({"store": x.store, "city": x.city, "product": x.product,
                     "p_out_tomorrow": round(float(x.p_out_tomorrow), 3),
                     "expected_lost_tomorrow": round(float(x.score), 1),
                     "lost_units_last7": round(float(lost7[i]), 1), "because": why, "do": do})
    out = {"source": panel.source, "series_at_risk": int(len(risk)), "series": int(panel.n),
           "list_share": list_share, "expected_lost_tomorrow": round(float(risk["score"].sum()), 1),
           "lost_units_last7": round(total_lost, 1),
           "lost_share_last7": round(total_lost / max(float(np.where(listed[:, r], d[:, r], 0).sum()), 1e-9), 4),
           "rows": rows,
           "method": ("rank = P(runs out tomorrow | stockout days in last 7, ran out yesterday, from this site's last 28 days) "
                      "x recovered demand x (1 - in-stock share), last 7 days (qcom.stockout_risk)")}
    return out, demand


# ----------------------------------------------------------------- 3. reorders
def demand_matrix(panel: qcom_data.Panel, demand: np.ndarray, level: str) -> DemandMatrix:
    """Recovered demand summed to item x location, where location is a city or a store."""
    k = panel.keys
    loc = k[level].astype(str).to_numpy()
    ids = pd.DataFrame({"item": k["product"].astype(str), "location": loc}).drop_duplicates()
    ids = ids.sort_values(["location", "item"]).reset_index(drop=True)
    idx = pd.MultiIndex.from_frame(ids).get_indexer(pd.MultiIndex.from_arrays([k["product"].astype(str), loc]))
    y = np.zeros((len(ids), len(panel.dates)))
    np.add.at(y, idx, np.nan_to_num(demand))
    return DemandMatrix(ids, panel.dates, y, ValidationReport("recovered_demand", len(ids), len(ids)))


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
                                 f"{o.daily_demand:.1f} a day (stockout hours added back), at or below the reorder point "
                                 f"{o.min_reorder_point:.0f} that covers the {cfg.lead_time}-day lead time at "
                                 f"{cfg.fill_rate:.0%} fill; order up to {o.max_order_up_to:.0f}")})
    urgent = orders[orders["days_of_cover"] < cfg.lead_time]
    return {"lines": int(len(orders)), "units": float(orders["order_qty"].sum()),
            "urgent_lines": int(len(urgent)), "lead_time_days": cfg.lead_time, "fill_rate": cfg.fill_rate,
            "rows": rows, "warnings": orders.attrs["warnings"], "file": str(workspace.path("brief_orders.csv")),
            "method": "min-max per item and location on recovered demand (inventory_sim.current_parameters)"}


# -------------------------------------------------------------------- the brief
def load_config() -> dict:
    p = workspace.path(CONFIG_FILE)
    return json.loads(p.read_text()) if p.exists() else {}


def build(date: str | None = None, qcom_sales: str | None = None, stock: str | None = None,
          stock_level: str | None = None, absent: list[str] | None = None,
          lead_time: int | None = None, fill_rate: float | None = None,
          missing_stock_is_zero: bool | None = None) -> dict:
    cfg = load_config()
    qcom_sales = qcom_sales or cfg.get("qcom_sales")
    stock = stock or cfg.get("stock")
    out: dict = {"sections": [], "skipped": {}}
    try:
        out["people"] = people(date, absent)
        out["sections"].append("people")
    except FileNotFoundError as e:
        out["skipped"]["people"] = f"no labour data ({e.args[0].split(' not found')[0]}); run `sca import` or `sca generate`"
    if qcom_sales:
        panel = qcom_data.load_csv(qcom_sales)
        out["risks"], demand = risks(panel)
        out["sections"].append("risks")
        if stock:
            st = pd.read_csv(stock, dtype={"item": str, "location": str})
            level = stock_level or cfg.get("stock_level") or _guess_level(panel, st)
            ic = InventoryConfig(lead_time=lead_time or cfg.get("lead_time", 3),
                                 review_period=1, fill_rate=fill_rate or cfg.get("fill_rate", 0.95))
            out["reorders"] = reorders(demand_matrix(panel, demand, level), st, ic,
                                      missing_is_zero=missing_stock_is_zero or cfg.get("missing_stock_is_zero", False))
            out["reorders"]["stock_level"] = level
            out["sections"].append("reorders")
        else:
            out["skipped"]["reorders"] = "no stock file (item, location, on_hand, on_order)"
    else:
        out["skipped"]["risks"] = "no quick commerce sales file (date, store, product, units, oos_hours)"
        out["skipped"]["reorders"] = "needs the quick commerce sales file and a stock file"
    out["warnings"] = [f"{s}: {w}" for s in ("people", "reorders") for w in out.get(s, {}).get("warnings", [])]
    out["report_markdown"] = markdown(out)
    workspace.home().mkdir(parents=True, exist_ok=True)
    workspace.path("brief.md").write_text(out["report_markdown"])
    out["files"] = [str(workspace.path("brief.md"))] + ([out["reorders"]["file"]] if "reorders" in out else [])
    return out


def _guess_level(panel: qcom_data.Panel, stock: pd.DataFrame) -> str:
    locs = set(stock["location"].astype(str))
    hits = {lvl: len(locs & set(panel.keys[lvl].astype(str))) for lvl in ("store", "city")}
    return max(hits, key=hits.get)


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
    if "risks" in b:
        k = b["risks"]
        head.append(f"**Stockout risks:** {k['series_at_risk']} store-SKUs most likely to lose sales tomorrow "
                    f"(top {k['list_share']:.0%}); {k['lost_units_last7']:,.0f} units ({k['lost_share_last7']:.0%} of demand) "
                    "lost this week.")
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
        L += [f"## 2. Reorders ({r['stock_level']} level, top {len(r['rows'])} of {r['lines']})", "",
              "| item | location | order | because |", "|---|---|---:|---|"]
        L += [f"| {x['item']} | {x['location']} | {x['order_qty']:,.0f} | {x['because']} |" for x in r["rows"]]
        L += ["", f"All lines: {r['file']}", ""]
    if "risks" in b:
        k = b["risks"]
        L += [f"## 3. Stockout risks (top {len(k['rows'])} of {k['series_at_risk']})", "",
              "| store | SKU | chance it runs out tomorrow | lost last 7 days | because | do |",
              "|---|---|---:|---:|---|---|"]
        L += [f"| {x['store']} | {x['product']} | {x['p_out_tomorrow']:.0%} | {x['lost_units_last7']:,.0f} | {x['because']} | {x['do']} |"
              for x in k["rows"]]
        L += [""]
    for sec, why in b["skipped"].items():
        L.append(f"- skipped {sec}: {why}")
    L += ["", "Every number above comes from the engines; the reasons show which inputs drove it. "
          "Disagree with a reason, not with the total: fix the input and re-run."]
    return "\n".join(L)


# ------------------------------------------------------------------------ demo
def demo(out_dir: Path | None = None, seed: int = 11) -> dict:
    """Fictional warehouse + fictional snack brand, then the brief. No data or keys needed."""
    home = workspace.home()
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig()), home)
    panel, _ = qcom_data.synthetic(seed=seed)
    k = panel.keys
    long = pd.DataFrame({
        "date": np.repeat(panel.dates.date.astype(str)[None, :], panel.n, 0).ravel(),
        "store": np.repeat(k["store"].to_numpy(), len(panel.dates)),
        "city": np.repeat(k["city"].to_numpy(), len(panel.dates)),
        "product": np.repeat(k["product"].to_numpy(), len(panel.dates)),
        "category": np.repeat(k["category"].to_numpy(), len(panel.dates)),
        "units": panel.sales.ravel(), "oos_hours": panel.oos_selling_hours.ravel()})
    long = long.dropna(subset=["units"])
    sales_path = workspace.save(long, "demo_qcom_sales.csv")
    # Brand stock held per city, somewhere between nearly empty and two weeks of sales.
    rng = np.random.default_rng(seed)
    city = long.groupby(["product", "city", "date"])["units"].sum().groupby(["product", "city"]).mean().reset_index()
    city["on_hand"] = np.round(city["units"] * rng.uniform(1, 20, len(city)))
    city["on_order"] = np.where(rng.random(len(city)) < 0.2, np.round(city["units"] * 3), 0)
    stock = city.rename(columns={"product": "item", "city": "location"})[["item", "location", "on_hand", "on_order"]]
    stock_path = workspace.save(stock, "demo_stock.csv")
    (home / CONFIG_FILE).write_text(json.dumps({"qcom_sales": str(sales_path), "stock": str(stock_path),
                                                "stock_level": "city", "lead_time": 3, "fill_rate": 0.95}, indent=2))
    return build()
