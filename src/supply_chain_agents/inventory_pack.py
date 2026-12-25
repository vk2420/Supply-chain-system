"""Inventory replenishment pack: min-max, (s, Q), (R, S), EOQ, safety stock, backtest."""

from __future__ import annotations

import json
from dataclasses import fields

import numpy as np
import pandas as pd

from . import inventory_data, inventory_sim, replenishment as rp, workspace
from .inventory_sim import InventoryConfig
from .packs import Pack

INSTRUCTIONS = (
    "Inventory replenishment. Numbers come only from these tools: never estimate a reorder "
    "point, safety stock, min, max or order quantity yourself. With a sales history file: "
    "backtest_replenishment first (it trains on one year and tests on the next, so the user "
    "sees whether the policy really hits the fill-rate target), then plan_replenishment for "
    "today's min / max per SKU and, with a stock file, the order proposal. For one SKU with "
    "known numbers use single_sku_policy."
)


def config_from(**kw) -> InventoryConfig:
    names = {f.name for f in fields(InventoryConfig)}
    return InventoryConfig(**{k: v for k, v in kw.items() if k in names and v is not None})


def _load(sales_file: str, fmt: str, mapping_file: str | None, start: str | None, end: str | None):
    m, fmt = inventory_data.load(sales_file, fmt, mapping_file, start, end)
    return m, fmt


def run_backtest(sales_file: str, fmt: str = "auto", mapping_file: str | None = None,
                 start: str | None = None, end: str | None = None, **cfg) -> dict:
    m, fmt = _load(sales_file, fmt, mapping_file, start, end)
    if "lost_sales" not in cfg or cfg["lost_sales"] is None:
        cfg["lost_sales"] = fmt != "product-demand"      # B2B warehouse orders are backordered
    c = config_from(**cfg)
    r = inventory_sim.backtest(m, c)
    md = inventory_sim.report_markdown(r, f"Replenishment backtest: {sales_file.split('/')[-1]}")
    workspace.home().mkdir(parents=True, exist_ok=True)
    (workspace.path("inventory_backtest.md")).write_text(md)
    workspace.save(r["per_series"], "inventory_backtest_series.csv")
    return {"report_markdown": md, "format": fmt, "choice": r["choice"], "tuning_shift": r["tuning_shift"],
            "summary": r["summary"].round(4).to_dict("records"),
            "train_window": r["train_window"], "test_window": r["test_window"],
            "files": [str(workspace.path("inventory_backtest.md")), str(workspace.path("inventory_backtest_series.csv"))]}


def run_plan(sales_file: str, stock_file: str | None = None, fmt: str = "auto", mapping_file: str | None = None,
             start: str | None = None, end: str | None = None, missing_stock_is_zero: bool = False, **cfg) -> dict:
    m, fmt = _load(sales_file, fmt, mapping_file, start, end)
    if "lost_sales" not in cfg or cfg["lost_sales"] is None:
        cfg["lost_sales"] = fmt != "product-demand"
    c = config_from(**cfg)
    warnings = []
    try:
        trained = inventory_sim.train(m, c)
    except ValueError as e:
        trained = None
        warnings.append(f"not enough history to tune on a past year ({e}); using untuned min-max formulas")
    params = inventory_sim.current_parameters(m, c, trained)
    out = {"as_of": str(m.dates[-1].date()), "series": int(len(params)),
           "choice": trained["choice"] if trained else {"all": "minmax (untuned)"},
           "files": [str(workspace.save(params, "replenishment_params.csv"))], "warnings": warnings}
    if stock_file:
        stock = pd.read_csv(stock_file, dtype={"item": str, "location": str})
        orders = inventory_sim.propose_orders(params, stock, c, missing_stock_is_zero)
        warnings += orders.attrs["warnings"]
        out["files"].append(str(workspace.save(orders, "order_proposal.csv")))
        out["orders"] = int(len(orders))
        out["order_units"] = float(orders["order_qty"].sum())
        out["top_orders"] = orders.head(20).to_dict("records")
    out["preview"] = params.head(20).to_dict("records")
    return out


# ---------------------------------------------------------------- MCP tools
def backtest_replenishment(sales_file: str, fill_rate: float = 0.95, lead_time: int = 7,
                           review_period: int = 7, unit_cost: float = 10.0, order_cost: float = 20.0,
                           holding_rate: float = 0.25, lost_sale_cost: float = 3.0,
                           lost_sales: bool | None = None, file_format: str = "auto",
                           mapping_file: str | None = None) -> dict:
    """Train replenishment policies on one year of sales and test them on the next.

    Compares a days-of-cover rule of thumb with (s,Q), min-max (s,S) and periodic (R,S),
    each from formulas, tuned, and an auto pick per demand class. Returns fill rate,
    stock in days, orders and cost per policy, plus a markdown report.
    """
    return run_backtest(sales_file, file_format, mapping_file, fill_rate=fill_rate, lead_time=lead_time,
                        review_period=review_period, unit_cost=unit_cost, order_cost=order_cost,
                        holding_rate=holding_rate, lost_sale_cost=lost_sale_cost, lost_sales=lost_sales)


def plan_replenishment(sales_file: str, stock_file: str | None = None, fill_rate: float = 0.95,
                       lead_time: int = 7, review_period: int = 7, unit_cost: float = 10.0,
                       order_cost: float = 20.0, holding_rate: float = 0.25, pack_size: float = 1.0,
                       moq: float = 0.0, file_format: str = "auto", mapping_file: str | None = None,
                       missing_stock_is_zero: bool = False) -> dict:
    """Min, max, safety stock and EOQ per SKU and location as of the last sales day.

    With stock_file (item, location, on_hand, on_order) it also proposes orders for every
    SKU at or below its min. Writes replenishment_params.csv and order_proposal.csv.
    SKUs with missing, blank, negative or duplicate stock get no order and are listed in
    warnings: show those to the user. Set missing_stock_is_zero only if the user confirms
    that their export leaves out items with no stock.
    """
    return run_plan(sales_file, stock_file, file_format, mapping_file, fill_rate=fill_rate,
                    lead_time=lead_time, review_period=review_period, unit_cost=unit_cost,
                    order_cost=order_cost, holding_rate=holding_rate, pack_size=pack_size, moq=moq,
                    missing_stock_is_zero=missing_stock_is_zero)


def single_sku_policy(daily_demand: float, demand_sd: float, lead_time: float, fill_rate: float = 0.95,
                      lead_time_sd: float = 0.0, unit_cost: float = 10.0, order_cost: float = 20.0,
                      holding_rate: float = 0.25, review_period: float = 7.0, lost_sales: bool = True) -> dict:
    """Textbook parameters for one SKU: EOQ, safety stock, reorder point, min-max and order-up-to.

    demand_sd is the sd of daily demand (or daily forecast error). Normal demand assumed.
    """
    q = float(max(rp.eoq(daily_demand * 365, order_cost, unit_cost, holding_rate), 1.0))
    sig_l = float(rp.sigma_over_interval(demand_sd, daily_demand, lead_time, lead_time_sd))
    k = float(rp.k_for_fill_rate(fill_rate, q, sig_l, lost_sales))
    w = review_period + lead_time
    sig_w = float(rp.sigma_over_interval(demand_sd, daily_demand, w, lead_time_sd))
    kw = float(rp.k_for_fill_rate(fill_rate, max(daily_demand * review_period, 1e-9), sig_w, lost_sales))
    rop = daily_demand * lead_time + k * sig_l
    return {
        "eoq": round(q, 1), "eoq_days_of_demand": round(q / daily_demand, 1) if daily_demand else None,
        "orders_per_year": round(daily_demand * 365 / q, 1),
        "sigma_over_lead_time": round(sig_l, 2), "safety_factor_k": round(k, 3),
        "safety_stock": round(k * sig_l, 1), "reorder_point_min": round(rop, 1),
        "max_order_up_to": round(rop + q, 1),
        "periodic_order_up_to": round(daily_demand * w + kw * sig_w, 1),
        "cycle_service_level_implied": round(float(rp.ncdf(k)), 4),
        "annual_cost_order_plus_cycle_stock": round(float(rp.eoq_cost(q, daily_demand * 365, order_cost,
                                                                       unit_cost, holding_rate)), 2),
        "formulas": {
            "eoq": "sqrt(2 D K / (h c))",
            "sigma_L": "sqrt(L sd_d^2 + d^2 sd_L^2)",
            "k": "solve sigma_L G(k) = ESC, ESC = (1-beta)/beta Q (lost sales) or (1-beta) Q",
            "reorder_point": "d L + k sigma_L", "max": "reorder point + EOQ",
            "periodic": "d (R+L) + k sigma_(R+L)",
        },
    }


def pack() -> Pack:
    return Pack(
        name="inventory-replenishment",
        description="Min-max, (s,Q), (R,S), EOQ and fill-rate safety stock, trained and backtested on your sales",
        instructions=INSTRUCTIONS,
        tools=[backtest_replenishment, plan_replenishment, single_sku_policy],
    )
