"""Warehouse labour pack: the MCP tools for standards, forecast, plan and backtest."""

from __future__ import annotations

from . import importer, synthetic, workforce, workspace
from .agents import (BacktestAgent, Coordinator, DataAgent, ExceptionsAgent, FloorAgent,
                     ImportAgent, PlanningAgent, StandardsAgent, VolumeAgent, WorkforceAgent)
from .packs import Pack

INSTRUCTIONS = (
    "Warehouse labour planning. Numbers come only from these tools: never estimate a "
    "headcount, a standard or a forecast yourself. With the user's own data: "
    "write_import_templates -> import_history (show the import report) -> backtest_plan -> "
    "run_daily_cycle. Without data: generate_demo_warehouse first. For how many permanent "
    "people to keep, who to cross-train and rest days (monthly or quarterly) use size_core_team; "
    "the daily plan then deploys that fixed team across departments before using overtime or "
    "flex people. During a shift use check_floor_pace; for absences or volume surprises use "
    "replan_exception."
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
                   roster_file: str | None = None, actual_shifts_file: str | None = None) -> dict:
    """Import a task-level history export (one row per task) and build task log, volumes, roster."""
    return ImportAgent().run(task_file, mapping_file, volumes_file, roster_file, actual_shifts_file).to_dict()


def check_data() -> dict:
    """Check the input CSV files in the workspace and report gaps."""
    return DataAgent().run().to_dict()


def estimate_standards() -> dict:
    """Estimate minutes per unit by activity, department and SKU class from the task log."""
    return StandardsAgent().run().to_dict()


def forecast_volume(date: str) -> dict:
    """Forecast inbound and outbound units for a date (YYYY-MM-DD) after the history."""
    return VolumeAgent().run(date).to_dict()


def plan_day(absent_workers: list[str] | None = None) -> dict:
    """Build the day-ahead plan from the latest forecast and standards. Optionally pass absent worker ids."""
    return PlanningAgent().run(absent=absent_workers).to_dict()


def check_floor_pace(hour: float, done_hours: dict[str, float]) -> dict:
    """Compare standard hours done per activity with the plan after `hour` hours, and suggest moves."""
    return FloorAgent().run(None, hour, done_hours=done_hours).to_dict()


def replan_exception(absent_workers: list[str] | None = None, volume_change_pct: float = 0.0,
                     department: str | None = None) -> dict:
    """Re-plan for absences and/or a volume change (percent, optionally for one department)."""
    return ExceptionsAgent().run(absent_workers, volume_change_pct, department).to_dict()


def backtest_plan(window_days: int = 28) -> dict:
    """Compare what this planner would have rostered with the shifts actually run (needs actual_shifts.csv)."""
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


def run_daily_cycle(date: str, absent_workers: list[str] | None = None) -> dict:
    """Run the full cycle (data check, standards, forecast, plan) and return a markdown report."""
    return Coordinator().run_day(date, absent_workers)


def pack() -> Pack:
    return Pack(
        name="warehouse-labour",
        description="Labour standards, volume forecast, core team sizing, cross-department day plan, floor pace and backtest for warehouses",
        instructions=INSTRUCTIONS,
        tools=[generate_demo_warehouse, write_import_templates, import_history, check_data,
               estimate_standards, forecast_volume, plan_day, check_floor_pace, replan_exception,
               backtest_plan, size_core_team, run_daily_cycle],
    )
