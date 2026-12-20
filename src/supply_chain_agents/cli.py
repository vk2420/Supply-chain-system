"""Command line: demo, generate, template, import, backtest, size, plan, standards, inventory, mcp."""

from __future__ import annotations

import argparse
import json
import sys

import pandas as pd

from . import __version__, synthetic, workspace
from . import importer
from .agents import BacktestAgent, Coordinator, ImportAgent, StandardsAgent, WorkforceAgent
from . import workforce


def _next_day(volumes: pd.DataFrame) -> str:
    return (pd.Timestamp(volumes["date"].max()) + pd.Timedelta(days=1)).date().isoformat()


def cmd_generate(args) -> None:
    cfg = synthetic.WarehouseConfig(days=args.days, workers=args.workers, seed=args.seed)
    paths = synthetic.write(synthetic.generate(cfg), workspace.home())
    print(f"Synthetic warehouse {cfg.site} written to {workspace.home()}")
    for k, p in paths.items():
        print(f"  {k:8s} {p}")


def cmd_plan(args) -> None:
    date = args.date or _next_day(workspace.load("volumes.csv"))
    out = Coordinator().run_day(date, args.absent)
    print(json.dumps(out, indent=2, default=str) if args.json else out["report"])


def cmd_standards(args) -> None:
    print(json.dumps(StandardsAgent().run().to_dict(), indent=2, default=str))


def cmd_demo(args) -> None:
    cmd_generate(args)
    print()
    args.date, args.absent, args.json = None, [], False
    cmd_plan(args)


def cmd_template(args) -> None:
    paths = importer.write_templates(args.out)
    print("Templates written (synthetic example data):")
    for k, p in paths.items():
        print(f"  {k:14s} {p}")
    print("Edit mapping.json so 'columns' points at your export's headers, then run `sca import`.")


def cmd_import(args) -> None:
    res = ImportAgent().run(args.tasks, args.mapping, args.volumes, args.roster, args.actual_shifts)
    print(res.data["report_markdown"])
    print()
    print(res.summary)
    if not res.data["ok"]:
        sys.exit(2)
    print(f"Files are in {workspace.home()}. Next: `sca backtest` (if you passed --actual-shifts) or `sca plan`.")


def cmd_backtest(args) -> None:
    res = BacktestAgent().run(args.days)
    print(json.dumps(res.to_dict(), indent=2, default=str) if args.json else res.data["report_markdown"])


def cmd_size(args) -> None:
    base = workforce.load_policy().__dict__
    over = {k: v for k, v in {
        "growth_pct": args.growth, "days_per_week": args.days_per_week, "absence_rate": args.absence,
        "flex_max_people": args.flex_max, "overtime_max_share": args.overtime_max,
        "training_cost_shifts": args.training_cost, "shift_cost": args.shift_cost}.items() if v is not None}
    res = WorkforceAgent().run(workforce.WorkforcePolicy.from_dict({**base, **over}), args.holdout)
    print(json.dumps(res.to_dict(), indent=2, default=str) if args.json else res.data["report_markdown"])
    for w in res.warnings:
        print(f"warning: {w}", file=sys.stderr)


def _inv_cfg(args) -> dict:
    keys = ["fill_rate", "lead_time", "lead_time_sd", "review_period", "unit_cost", "order_cost",
            "holding_rate", "lost_sale_cost", "pack_size", "moq", "test_days"]
    cfg = {k: getattr(args, k) for k in keys}
    cfg["lost_sales"] = None if args.demand_mode == "auto" else args.demand_mode == "lost"
    return cfg


def cmd_inv_backtest(args) -> None:
    from .inventory_pack import run_backtest
    r = run_backtest(args.sales, args.format, args.mapping, args.start, args.end, **_inv_cfg(args))
    print(json.dumps({k: v for k, v in r.items() if k != "report_markdown"}, indent=2, default=str)
          if args.json else r["report_markdown"])
    print(f"\nSaved: {', '.join(r['files'])}", file=sys.stderr)


def cmd_inv_plan(args) -> None:
    from .inventory_pack import run_plan
    r = run_plan(args.sales, args.stock, args.format, args.mapping, args.start, args.end, **_inv_cfg(args))
    if args.json:
        print(json.dumps(r, indent=2, default=str))
        return
    for w in r["warnings"]:
        print("warning:", w)
    print(f"Parameters for {r['series']} series as of {r['as_of']}. Policy per demand class: {r['choice']}")
    print(pd.DataFrame(r["preview"]).to_string(index=False))
    if "orders" in r:
        print(f"\n{r['orders']} order lines, {r['order_units']:,.0f} units.")
    print("Saved:", ", ".join(r["files"]))


def cmd_mcp(args) -> None:
    from .mcp_server import main
    main()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="sca", description="Multi-agent warehouse labour planner")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    for name, fn, help_ in [("demo", cmd_demo, "generate a synthetic warehouse and plan tomorrow"),
                            ("generate", cmd_generate, "generate a synthetic warehouse")]:
        s = sub.add_parser(name, help=help_)
        s.add_argument("--days", type=int, default=120)
        s.add_argument("--workers", type=int, default=130)
        s.add_argument("--seed", type=int, default=7)
        s.set_defaults(fn=fn)

    s = sub.add_parser("plan", help="run the daily cycle on the workspace data")
    s.add_argument("--date", help="YYYY-MM-DD, default: day after the last history date")
    s.add_argument("--absent", nargs="*", default=[], help="absent worker ids")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_plan)

    s = sub.add_parser("template", help="write an example task export, mapping and shifts template")
    s.add_argument("--out", default="sca-templates")
    s.set_defaults(fn=cmd_template)

    s = sub.add_parser("import", help="import your own task-level history")
    s.add_argument("tasks", help="CSV export, one row per completed task")
    s.add_argument("--mapping", help="mapping.json (see `sca template`)")
    s.add_argument("--volumes", help="optional daily volumes CSV; otherwise derived from tasks")
    s.add_argument("--roster", help="optional roster CSV; otherwise derived from tasks")
    s.add_argument("--actual-shifts", dest="actual_shifts", help="headcount you ran per day and activity")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("backtest", help="compare the plan with shifts you actually ran")
    s.add_argument("--days", type=int, default=28)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_backtest)

    s = sub.add_parser("size", help="size the permanent team per department, cross-training and rest days")
    s.add_argument("--growth", type=float, help="expected volume change vs history, percent")
    s.add_argument("--days-per-week", dest="days_per_week", type=float, help="shifts per person per week (6)")
    s.add_argument("--absence", type=float, help="absence rate, e.g. 0.05")
    s.add_argument("--flex-max", dest="flex_max", type=int, help="most flex/temp people per day (15)")
    s.add_argument("--overtime-max", dest="overtime_max", type=float, help="overtime as share of a shift (0.15)")
    s.add_argument("--training-cost", dest="training_cost", type=float, help="shifts to train one person (10)")
    s.add_argument("--shift-cost", dest="shift_cost", type=float, help="money per core shift, for the report")
    s.add_argument("--holdout", type=int, default=28, help="last N days kept back to test the team")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_size)

    sub.add_parser("standards", help="estimate standards and print them").set_defaults(fn=cmd_standards)

    inv = sub.add_parser("inventory", help="replenishment: min-max, (s,Q), (R,S), EOQ, safety stock")
    isub = inv.add_subparsers(dest="inv_cmd", required=True)
    for name, fn, help_ in [("backtest", cmd_inv_backtest, "train on one year of sales, test on the next"),
                            ("plan", cmd_inv_plan, "min / max per SKU today, and orders if you pass --stock")]:
        s = isub.add_parser(name, help=help_)
        s.add_argument("sales", help="sales history CSV (generic, or a Kaggle store-item / product-demand file)")
        s.add_argument("--format", default="auto", choices=["auto", "generic", "store-item", "product-demand"])
        s.add_argument("--mapping", help="mapping.json with 'columns' for a generic file")
        s.add_argument("--start", help="ignore sales before this date")
        s.add_argument("--end", help="ignore sales after this date")
        s.add_argument("--fill-rate", dest="fill_rate", type=float, default=0.95)
        s.add_argument("--lead-time", dest="lead_time", type=int, default=7)
        s.add_argument("--lead-time-sd", dest="lead_time_sd", type=float, default=0.0)
        s.add_argument("--review-period", dest="review_period", type=int, default=7)
        s.add_argument("--unit-cost", dest="unit_cost", type=float, default=10.0)
        s.add_argument("--order-cost", dest="order_cost", type=float, default=20.0)
        s.add_argument("--holding-rate", dest="holding_rate", type=float, default=0.25)
        s.add_argument("--shortage-cost", dest="lost_sale_cost", type=float, default=3.0)
        s.add_argument("--pack-size", dest="pack_size", type=float, default=1.0)
        s.add_argument("--moq", type=float, default=0.0)
        s.add_argument("--test-days", dest="test_days", type=int, default=365)
        s.add_argument("--demand-mode", dest="demand_mode", default="auto", choices=["auto", "lost", "backorder"],
                       help="unmet demand is lost (retail) or backordered (B2B); auto picks by file format")
        s.add_argument("--json", action="store_true")
        if name == "plan":
            s.add_argument("--stock", help="CSV with item, location, on_hand, on_order")
        s.set_defaults(fn=fn)
    sub.add_parser("mcp", help="start the MCP server on stdio").set_defaults(fn=cmd_mcp)

    args = p.parse_args(argv)
    try:
        args.fn(args)
    except (FileNotFoundError, ValueError) as e:
        print(e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
