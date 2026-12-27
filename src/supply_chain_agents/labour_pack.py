"""Warehouse labour pack: the MCP tools for standards, forecast, plan and backtest."""

from __future__ import annotations

import json

import pandas as pd

from . import backtest, calendars, floor, importer, known_work, margin, shift_day, synthetic, workforce, workspace
from .agents import (BacktestAgent, Coordinator, DataAgent, ExceptionsAgent, FloorAgent,
                     ImportAgent, PlanningAgent, StandardsAgent, VolumeAgent, WorkforceAgent)
from .packs import Pack

INSTRUCTIONS = (
    "Warehouse labour planning. Numbers come only from these tools: never estimate a "
    "headcount, a standard or a forecast yourself. With the user's own data: "
    "write_import_templates -> import_history (show the import report) -> check_standards -> backtest_plan -> "
    "run_daily_cycle. Ask what is already booked for the day and what backlog is waiting, and pass it with add_known_work. Without data: generate_demo_warehouse first. For how many permanent "
    "people to keep, who to cross-train and rest days (monthly or quarterly) use size_core_team; "
    "the daily plan then deploys that fixed team across departments before using overtime or "
    "flex people. The daily plan and the shift tools use floor_setup: shifts, cut-off times and when work is released. Set it before planning (ask the user, never guess). During a shift: start_shift once, then check_floor_pace each hour with the units done so far, and record_move for every move the supervisor really makes. Say who to move, until when and which cut-off it helps, and pass on what is still at risk. For absences or volume surprises use "
    "replan_exception. Ask about closed days, promotions and holidays: the forecast only knows the ones in "
    "calendar.csv (date, closed, event), plus weekdays the site never works. build_calendar adds a country's public holidays. Plans carry a safety margin (target share of days covered, default 80%); "
    "show safety_margin_tradeoff before changing it with set_safety_margin, and let the user pick the row."
)


def generate_demo_warehouse(days: int = 120, workers: int = 130, seed: int = 7) -> dict:
    """Create a synthetic warehouse (DC-01): roster, volumes, task log, actual shifts and hidden true standards."""
    cfg = synthetic.WarehouseConfig(days=days, workers=workers, seed=seed)
    data = synthetic.generate(cfg)
    paths = synthetic.write(data, workspace.home())
    return {"workspace": str(workspace.home()), "files": paths,
            "last_history_date": data["volumes"]["date"].max(), "task_rows": int(len(data["tasks"]))}


def write_import_templates(folder: str | None = None) -> dict:
    """Write an example WMS task export, a column mapping and an actual-shifts template to copy."""
    out = folder or str(workspace.home() / "templates")
    return {"files": importer.write_templates(out),
            "next_step": "Edit mapping.json so 'columns' names your export's headers, then call import_history."}


def import_history(task_file: str, mapping_file: str | None = None, volumes_file: str | None = None,
                   roster_file: str | None = None, actual_shifts_file: str | None = None,
                   calendar_file: str | None = None) -> dict:
    """Import a task-level history export (one row per task) and build task log, volumes, roster.
    calendar_file: optional CSV of closed days, promotions and holidays (date, closed, event)."""
    return ImportAgent().run(task_file, mapping_file, volumes_file, roster_file, actual_shifts_file,
                             calendar_file).to_dict()


def build_calendar(country: str | None = None, yearly_periods: list[str] | None = None,
                   month_start: bool = False, keep_holiday_names: bool = False) -> dict:
    """Name a country's public holidays (two-letter code) and yearly periods ("year_end=12-29:01-03") in calendar.csv,
    and list quiet days that still have no name. Ask the user which country and periods apply; do not guess.
    With no arguments it changes nothing and only lists the quiet days."""
    return calendars.run(country, yearly_periods, month_start, keep_holiday_names)


def check_data() -> dict:
    """Check the input CSV files in the workspace and report gaps."""
    return DataAgent().run().to_dict()


def estimate_standards() -> dict:
    """Estimate minutes per unit by activity, department and SKU class from the task log."""
    return StandardsAgent().run().to_dict()


def check_standards(holdout_days: int = 28) -> dict:
    """Do minutes by SKU class beat a plain average here? Learns on older days of the task log, tests on the newest."""
    return StandardsAgent().test(holdout_days).to_dict()


def add_known_work(file: str, date: str) -> dict:
    """Use booked orders, expected receipts and backlog in the plan for a date (YYYY-MM-DD).
    file: CSV with kind (booked, final, backlog), flow or activity, department, units, optional sku_class and tasks.
    Kept for that day, so re-plans use it too. Call run_daily_cycle afterwards."""
    rows = known_work.read(file, date, workspace.activity_flows())
    return {"saved": str(workspace.save(rows, known_work.FILE)), "rows": rows.astype(object).where(rows.notna(), None).to_dict("records")}


def forecast_volume(date: str) -> dict:
    """Forecast inbound and outbound units for a date (YYYY-MM-DD) after the history."""
    return VolumeAgent().run(date).to_dict()


def plan_day(absent_workers: list[str] | None = None) -> dict:
    """Build the day-ahead plan from the latest forecast and standards. Optionally pass absent worker ids."""
    return PlanningAgent().run(absent=absent_workers).to_dict()


def floor_setup(setup: dict | None = None) -> dict:
    """Read or save shifts, cut-off times and when work is released. Without an argument it returns what is saved,
    or an example to fill in with the user. Times are "HH:MM"; share is the part of the day's work due by that cut-off;
    release gives the share of the day's work available by each time."""
    p = workspace.path(floor.SETUP_FILE)
    if setup is not None:
        floor.Setup.from_dict(setup)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(setup, indent=2))
    return {"file": str(p), "saved": p.exists(), "setup": json.loads(p.read_text()) if p.exists() else floor.EXAMPLE_SETUP}


def start_shift(absent_workers: list[str] | None = None, flex_people_came: bool = True) -> dict:
    """Start the day from the latest plan: place people by shift so the cut-offs can be met, and write an hourly plan
    (hourly_plan.csv). Starts the day again if one was running."""
    return FloorAgent().start(absent_workers, flex_people_came).to_dict()


def check_floor_pace(time: str, counts: list[dict] | None = None, counts_file: str | None = None,
                     max_moves: int = 3, accept_moves: bool = False) -> dict:
    """At a time of day ("11:00"): which steps will miss a cut-off, and who to move now.
    counts, or a CSV with the same columns: department, activity, units_done since the day started, optional sku_class and
    units_waiting (released, not done yet). accept_moves records the suggestions; only after the supervisor agrees."""
    return FloorAgent().run(time, pd.DataFrame(counts) if counts else counts_file, max_moves, accept_moves).to_dict()


def record_move(worker_id: str, time: str, department: str | None = None, activity: str | None = None,
                until: str | None = None) -> dict:
    """Write down a move the supervisor made. Without an activity: the person left or did not come."""
    return shift_day.record_move(worker_id, time, department, activity, until)


def replan_exception(absent_workers: list[str] | None = None, volume_change_pct: float = 0.0,
                     department: str | None = None) -> dict:
    """Re-plan for absences and/or a volume change (percent, optionally for one department)."""
    return ExceptionsAgent().run(absent_workers, volume_change_pct, department).to_dict()


def backtest_plan(window_days: int = 28) -> dict:
    """Compare what this planner would have rostered with a simple weekday-average rule, and with the shifts
    actually run when actual_shifts.csv is there."""
    return BacktestAgent().run(window_days).to_dict()


def size_core_team(growth_pct: float = 0.0, days_per_week: float = 6.0, absence_rate: float = 0.05,
                   flex_max_people: int = 15, overtime_max_share: float = 0.15,
                   training_cost_shifts: float = 10.0, holdout_days: int = 28) -> dict:
    """Size the permanent team per department, who to cross-train and rest days, covering every
    historical day with the same team plus cross-department moves, overtime and a small flex pool.
    Compares with no cross-training, staffing for peaks and the current roster. Saves the policy
    so daily plans use the same overtime and flex limits."""
    policy = workforce.load_policy()
    policy = workforce.WorkforcePolicy.from_dict({
        **policy.__dict__, "growth_pct": growth_pct, "days_per_week": days_per_week,
        "absence_rate": absence_rate, "flex_max_people": flex_max_people,
        "overtime_max_share": overtime_max_share, "training_cost_shifts": training_cost_shifts})
    return WorkforceAgent().run(policy, holdout_days).to_dict()


def safety_margin_tradeoff(window_days: int = 28) -> dict:
    """Backtest the plan at several safety margins: over-staffed vs short-staffed person-days and days short."""
    r = backtest.sweep(window_days)
    return {"rows": r["rows"], "window": r["window"], "report_markdown": r["report_markdown"],
            "current_policy": margin.load_policy().__dict__}


def set_safety_margin(target_coverage: float | None = None, short_cost: float | None = None,
                      over_cost: float | None = None, off: bool = False) -> dict:
    """Set the labour plan's safety margin: a target share of activity-days covered (0-1), or the cost of a
    short person-day and of a surplus one (target = short / (short + over)), or off."""
    if off:
        pol = margin.MarginPolicy(target_coverage=None)
    elif short_cost is not None and over_cost is not None:
        pol = margin.MarginPolicy.from_costs(short_cost, over_cost)
    elif target_coverage is not None and 0 < target_coverage < 1:
        pol = margin.MarginPolicy(target_coverage=target_coverage)
    else:
        raise ValueError("give target_coverage between 0 and 1, or short_cost and over_cost, or off=True")
    return {"saved": margin.save_policy(pol), "policy": pol.__dict__}


def run_daily_cycle(date: str, absent_workers: list[str] | None = None) -> dict:
    """Run the full cycle (data check, standards, forecast, plan) and return a markdown report."""
    return Coordinator().run_day(date, absent_workers)


def pack() -> Pack:
    return Pack(
        name="warehouse-labour",
        description="Labour standards, volume forecast, core team sizing, cross-department day plan, hourly floor check and backtest for warehouses",
        instructions=INSTRUCTIONS,
        tools=[generate_demo_warehouse, write_import_templates, import_history, build_calendar, check_data,
               estimate_standards, check_standards, forecast_volume, add_known_work, plan_day, floor_setup, start_shift, check_floor_pace,
               record_move, replan_exception,
               backtest_plan, safety_margin_tradeoff, set_safety_margin, size_core_team, run_daily_cycle],
    )
