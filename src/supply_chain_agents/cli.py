"""Command line: demo, generate, template, import, backtest, plan, standards, mcp."""

from __future__ import annotations

import argparse
import json
import sys

import pandas as pd

from . import __version__, synthetic, workspace
from . import importer
from .agents import BacktestAgent, Coordinator, ImportAgent, StandardsAgent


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

    sub.add_parser("standards", help="estimate standards and print them").set_defaults(fn=cmd_standards)
    sub.add_parser("mcp", help="start the MCP server on stdio").set_defaults(fn=cmd_mcp)

    args = p.parse_args(argv)
    try:
        args.fn(args)
    except (FileNotFoundError, ValueError) as e:
        print(e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
