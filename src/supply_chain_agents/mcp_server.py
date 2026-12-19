"""MCP server: lets Claude (or any MCP client) run the agents as tools.

Start it with `sca mcp` (stdio). Every tool returns numbers computed by the
engines, so the assistant can explain or challenge a plan but not invent one.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from . import synthetic, workspace
from .agents import (Coordinator, DataAgent, ExceptionsAgent, FloorAgent,
                     PlanningAgent, StandardsAgent, VolumeAgent)

server = MCPServer(
    name="supply-chain-agents",
    instructions=(
        "Warehouse labour planning tools. Numbers come only from these tools: never "
        "estimate a headcount, a standard or a forecast yourself. Typical flow: "
        "check_data -> estimate_standards -> forecast_volume -> plan_day, then "
        "check_floor_pace during the shift and replan_exception for absences or "
        "volume surprises. If no data exists yet, call generate_demo_warehouse."
    ),
)


@server.tool()
def generate_demo_warehouse(days: int = 120, workers: int = 130, seed: int = 7) -> dict:
    """Create a synthetic warehouse (DC-01) with roster, volumes, task log and hidden true standards."""
    cfg = synthetic.WarehouseConfig(days=days, workers=workers, seed=seed)
    data = synthetic.generate(cfg)
    paths = synthetic.write(data, workspace.home())
    last = data["volumes"]["date"].max()
    return {"workspace": str(workspace.home()), "files": paths, "last_history_date": last,
            "task_rows": int(len(data["tasks"]))}


@server.tool()
def check_data() -> dict:
    """Check the input CSV files in the workspace and report gaps."""
    return DataAgent().run().to_dict()


@server.tool()
def estimate_standards() -> dict:
    """Estimate minutes per unit by activity, department and SKU class from the task log."""
    return StandardsAgent().run().to_dict()


@server.tool()
def forecast_volume(date: str) -> dict:
    """Forecast inbound and outbound units for a date (YYYY-MM-DD) after the history."""
    return VolumeAgent().run(date).to_dict()


@server.tool()
def plan_day(absent_workers: list[str] | None = None) -> dict:
    """Build the day-ahead plan from the latest forecast and standards. Optionally pass absent worker ids."""
    return PlanningAgent().run(absent=absent_workers).to_dict()


@server.tool()
def check_floor_pace(hour: float, done_hours: dict[str, float]) -> dict:
    """Compare standard hours done per activity with the plan after `hour` hours, and suggest moves."""
    return FloorAgent().run(None, hour, done_hours=done_hours).to_dict()


@server.tool()
def replan_exception(absent_workers: list[str] | None = None, volume_change_pct: float = 0.0,
                     department: str | None = None) -> dict:
    """Re-plan for absences and/or a volume change (percent, optionally for one department)."""
    return ExceptionsAgent().run(absent_workers, volume_change_pct, department).to_dict()


@server.tool()
def run_daily_cycle(date: str, absent_workers: list[str] | None = None) -> dict:
    """Run the full cycle (data check, standards, forecast, plan) and return a markdown report."""
    return Coordinator().run_day(date, absent_workers)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
