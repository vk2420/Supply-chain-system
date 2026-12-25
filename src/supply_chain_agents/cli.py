"""Command line: brief, demo, generate, template, import, calendar, backtest, margin, size, plan, standards, inventory, qcom, cost, mcp."""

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
    res = ImportAgent().run(args.tasks, args.mapping, args.volumes, args.roster, args.actual_shifts, args.calendar)
    print(res.data["report_markdown"])
    print()
    print(res.summary)
    if not res.data["ok"]:
        sys.exit(2)
    print(f"Files are in {workspace.home()}. Next: `sca backtest` (if you passed --actual-shifts) or `sca plan`.")


def cmd_calendar(args) -> None:
    from . import calendars
    r = calendars.run(args.country, args.period, args.month_start, args.by_name)
    if args.json:
        print(json.dumps(r, indent=2, default=str))
        return
    if r["rows_added"]:
        print(f"{r['rows_added']} dates added to {r['file']}. Rows you wrote yourself were kept.")
    for x in r["learned"]:
        print(f"  {x['event']}: {x['flow']} x{x['times_ordinary_day']:.2f} of an ordinary day, from {x['past_days']} past day(s)")
    left = r["quiet_days_without_a_name"]
    print(f"Quiet days in the last year with no name: {len(left)} (before: {r['quiet_days_without_a_name_before']}).")
    for d in left[:20]:
        print(f"  {d['date']}  {d['share_of_usual']:.0%} of the usual")
    if left:
        print("If they come back every year, name them: sca calendar --country IN --period year_end=12-29:01-03")


def cmd_backtest(args) -> None:
    if args.sweep:
        from . import backtest
        r = backtest.sweep(args.days)
        print(json.dumps(r["rows"], indent=2, default=str) if args.json else r["report_markdown"])
        return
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


def cmd_margin(args) -> None:
    from . import margin
    if args.margin_cmd == "set":
        if args.off:
            pol = margin.MarginPolicy(target_coverage=None)
        elif args.short_cost is not None and args.over_cost is not None:
            pol = margin.MarginPolicy.from_costs(args.short_cost, args.over_cost)
        elif args.coverage is not None:
            if not 0 < args.coverage < 1:
                raise ValueError("--coverage must be between 0 and 1, e.g. 0.8")
            pol = margin.MarginPolicy(target_coverage=args.coverage)
        else:
            raise ValueError("give --coverage, or --short-cost and --over-cost, or --off")
        if args.lookback:
            pol.lookback_days = args.lookback
        print(f"Saved {margin.save_policy(pol)}")
    pol = margin.load_policy()
    cov = "off (plan straight to the forecast)" if pol.target_coverage is None else f"{pol.target_coverage:.0%} of activity-days"
    print(f"Safety margin: cover {cov}, learned from the last {pol.lookback_days} days of forecast misses.")
    print("See the trade-off with `sca backtest --sweep`.")


def cmd_brief(args) -> None:
    from . import brief
    if args.demo:
        out = brief.demo()
    else:
        out = brief.build(args.date, args.qcom_sales, args.stock, args.stock_level, args.absent,
                          args.lead_time, args.fill_rate, args.missing_stock_is_zero)
    if args.json:
        print(json.dumps({k: v for k, v in out.items() if k != "report_markdown"}, indent=2, default=str))
    else:
        print(out["report_markdown"])
        print("\nSaved:", ", ".join(out["files"]), file=sys.stderr)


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
    r = run_plan(args.sales, args.stock, args.format, args.mapping, args.start, args.end,
                 missing_stock_is_zero=args.missing_stock_is_zero, **_inv_cfg(args))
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


def cmd_qcom(args) -> None:
    import json as _json

    from . import qcom_data
    from .qcom_pack import _load, run
    if args.qcom_cmd == "demo":
        p, truth = qcom_data.synthetic(seed=args.seed)
        out = run(p, truth, title="Quick commerce demo: fictional snack brand")
    else:
        p = _load(args.sales, args.eval, args.sample)
        out = run(p, products_file=args.products, test_days=args.test_days)
    if args.json:
        print(_json.dumps(out["summary"], indent=2, default=float))
    else:
        print(out["report_markdown"])
        print("Files:", *out["files"], sep="\n  ")


def cmd_cost(args) -> None:
    from . import cost_pack
    from .cost_setup import SetupProfile

    if args.cost_cmd == "setup":
        return _cost_setup(args, SetupProfile)
    if args.cost_cmd == "template":
        print("Wrote:", *cost_pack.write_templates(args.out), sep="\n  ")
        return
    if args.cost_cmd == "courier":
        r = cost_pack.learn_card(args.charges)
        print(f"Tested on the newest {r['test_orders']:,} orders (from {r['test_from']}), which the card had not seen:\n"
              f"  this card    {r['test']['error_pct']}% average error per order, {r['test']['explained_pct']}% of the money explained\n"
              f"  one price    {r['one_price_error_pct']}% average error per order\n"
              f"The courier counts each {r['per']} as one parcel. Saved: {r['file']}")
        for n in r["notes"]:
            print("note:", n)
        return
    if args.cost_cmd == "demo":
        out = cost_pack.run_demo(args.days, args.seed)
    else:
        out = cost_pack.run(args.orders, args.products, args.mapping, args.use_example_rates, args.labour_standards,
                            args.transport_bill, args.warehouse_bill, args.wages_bill)
    if args.json:
        print(json.dumps(out["summary"], indent=2, default=float))
    else:
        print(out["report_markdown"])
        print("Files:", *out["files"], sep="\n  ")


def _cost_setup(args, SetupProfile) -> None:
    p = SetupProfile() if args.reset else SetupProfile.load()
    if args.reset:
        p.save()
    for pair in args.answer:
        key, eq, value = pair.partition("=")
        if not eq:
            raise ValueError(f"write answers as question=value, not '{pair}'")
        p.answer(key.strip(), value)
        p.save()
    while sys.stdin.isatty() and not args.answer and (q := p.next_question()):
        print(f"\n{q.text}" + (f"\n  {q.help}" if q.help else ""))
        for key, label in q.options.items():
            print(f"  {key:<20} {label}")
        try:
            p.answer(q.id, input("> "))
            p.save()  # saved after each answer, so you can stop and come back
        except ValueError as e:
            print(e)
        except EOFError:
            break
    for q in p.active():
        print(f"{q.id:<26} {p.answers.get(q.id, '(not answered)')}")
    left = p.unanswered()
    print(f"\n{len(left)} still to answer." if left else "\nSetup is complete. Next: sca cost run ORDERS.csv PRODUCTS.csv")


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
    s.add_argument("--calendar", help="closed days, promotions and holidays: date, closed, event")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("calendar", help="name public holidays and yearly quiet periods, and list quiet days with no name")
    s.add_argument("--country", help="two-letter code, e.g. IN, JP, US: adds its public holidays")
    s.add_argument("--period", action="append", default=[], metavar="NAME=MM-DD:MM-DD",
                   help="a period that returns every year, e.g. year_end=12-29:01-03; repeat for more")
    s.add_argument("--month-start", dest="month_start", action="store_true", help="name the first working day of each month")
    s.add_argument("--by-name", dest="by_name", action="store_true",
                   help="keep each holiday's own name, for sites where some are busy and some quiet (needs years of history)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_calendar)

    s = sub.add_parser("backtest", help="compare the plan with shifts you actually ran")
    s.add_argument("--days", type=int, default=28)
    s.add_argument("--sweep", action="store_true", help="repeat at several safety margins: over vs short trade-off")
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

    m = sub.add_parser("margin", help="show or set the labour plan's safety margin")
    msub = m.add_subparsers(dest="margin_cmd", required=True)
    msub.add_parser("show", help="print the current margin policy").set_defaults(fn=cmd_margin)
    s = msub.add_parser("set", help="set the target share of days covered")
    s.add_argument("--coverage", type=float, help="e.g. 0.8 = plan so 80%% of activity-days are fully covered")
    s.add_argument("--short-cost", dest="short_cost", type=float, help="cost of one person-day short")
    s.add_argument("--over-cost", dest="over_cost", type=float, help="cost of one surplus person-day")
    s.add_argument("--lookback", type=int, help="days of forecast misses to learn from (default 56)")
    s.add_argument("--off", action="store_true", help="no margin: plan straight to the forecast")
    s.set_defaults(fn=cmd_margin)

    s = sub.add_parser("brief", help="one-page daily brief: headcount, reorders, stockout risks, with reasons")
    s.add_argument("--demo", action="store_true", help="build a fictional site and brand first (no data needed)")
    s.add_argument("--date", help="day to staff, default: day after the last history date")
    s.add_argument("--qcom-sales", dest="qcom_sales", help="dark-store daily sales CSV with oos_hours")
    s.add_argument("--stock", help="CSV with item, location, on_hand, on_order")
    s.add_argument("--missing-stock-is-zero", dest="missing_stock_is_zero", action="store_true",
                   help="items with no row in --stock have none left (default: stock unknown, no order)")
    s.add_argument("--stock-level", dest="stock_level", choices=["store", "city"], help="what 'location' in --stock is")
    s.add_argument("--lead-time", dest="lead_time", type=int, help="days from order to stock (default 3)")
    s.add_argument("--fill-rate", dest="fill_rate", type=float, help="target fill rate for reorders (default 0.95)")
    s.add_argument("--absent", nargs="*", default=[], help="absent worker ids")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_brief)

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
            s.add_argument("--missing-stock-is-zero", dest="missing_stock_is_zero", action="store_true",
                           help="items with no row in --stock have none left (default: stock unknown, no order)")
        s.set_defaults(fn=fn)
    q = sub.add_parser("qcom", help="quick commerce: lost sales to stockouts, forecast, SKU calls")
    qsub = q.add_subparsers(dest="qcom_cmd", required=True)
    s = qsub.add_parser("demo", help="run on a fictional snack brand with hidden true demand")
    s.add_argument("--seed", type=int, default=11)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_qcom)
    s = qsub.add_parser("analyse", help="analyse a daily sales CSV or FreshRetailNet-50K parquet")
    s.add_argument("sales", help="CSV with date, store, product, units (+ optional oos_hours, discount, ...) or .parquet")
    s.add_argument("--eval", help="FreshRetailNet eval.parquet, appended as the last week")
    s.add_argument("--products", help="CSV with product, price, unit_cost, commission_rate for margins")
    s.add_argument("--sample", type=int, help="keep a random sample of this many store x product series")
    s.add_argument("--test-days", dest="test_days", type=int, default=7)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_qcom)

    c = sub.add_parser("cost", help="cost to serve (experimental): what each order really costs, and which orders lose money")
    csub = c.add_subparsers(dest="cost_cmd", required=True)
    s = csub.add_parser("demo", help="run on a fictional company with known true costs")
    s.add_argument("--days", type=int, default=30)
    s.add_argument("--seed", type=int, default=5)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_cost)
    s = csub.add_parser("setup", help="answer the setup questions (saved after each one)")
    s.add_argument("--answer", nargs="*", default=[], metavar="QUESTION=VALUE", help="answer without being asked")
    s.add_argument("--reset", action="store_true", help="start again")
    s.set_defaults(fn=cmd_cost)
    s = csub.add_parser("template", help="write example order and product files and a column mapping")
    s.add_argument("--out", default=".")
    s.set_defaults(fn=cmd_cost)
    s = csub.add_parser("courier", help="learn the courier's prices by weight and distance from past charges")
    s.add_argument("charges", help="CSV with order_id, date, weight_kg, distance_km, charge (+ units)")
    s.set_defaults(fn=cmd_cost)
    s = csub.add_parser("run", help="cost your own orders with the saved setup")
    s.add_argument("orders", help="CSV with order_id, date, product, units (+ destination, route_id, area, revenue, ...)")
    s.add_argument("products", help="CSV with product (+ unit_cost, units_per_pallet, days_in_stock, ...)")
    s.add_argument("--mapping", help="cost_mapping.json naming the columns in your files")
    s.add_argument("--use-example-rates", dest="use_example_rates", action="store_true",
                   help="fill unknown rates with labelled example rates")
    s.add_argument("--labour-standards", dest="labour_standards", action="store_true",
                   help="warehouse minutes from the labour pack, by department and sku_class")
    s.add_argument("--transport-bill", dest="transport_bill", type=float, help="what you really paid, to compare")
    s.add_argument("--wages-bill", dest="wages_bill", type=float,
                   help="warehouse wages really paid for these orders; also works out productive_share")
    s.add_argument("--warehouse-bill", dest="warehouse_bill", type=float, help="wages and rent really paid, to compare")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_cost)
    sub.add_parser("mcp", help="start the MCP server on stdio").set_defaults(fn=cmd_mcp)

    args = p.parse_args(argv)
    try:
        args.fn(args)
    except (FileNotFoundError, ValueError) as e:
        print(e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
