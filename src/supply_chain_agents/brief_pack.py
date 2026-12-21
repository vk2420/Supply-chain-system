"""Daily brief pack: one MCP tool that chains the labour, inventory and quick commerce packs."""

from __future__ import annotations

from . import brief
from .packs import Pack

INSTRUCTIONS = (
    "Daily brief. Call daily_brief (demo=True when the user has no data yet) and present it as is: "
    "headline lines first, then the three tables. Each row carries a 'because' with the numbers that "
    "produced it; quote it when asked why, and never change a headcount, order or refill yourself. "
    "If a section was skipped, say which file it needs."
)


def daily_brief(demo: bool = False, date: str | None = None, qcom_sales_file: str | None = None,
                stock_file: str | None = None, stock_level: str | None = None,
                absent_workers: list[str] | None = None, lead_time: int | None = None,
                fill_rate: float | None = None) -> dict:
    """Tomorrow's headcount per activity, today's reorders and dark-store stockout risks, each with its reason.

    demo=True builds a fictional warehouse and snack brand first. Otherwise it uses the labour files in
    the workspace, plus qcom_sales_file (date, store, product, units, oos_hours) and stock_file
    (item, location, on_hand, on_order) or the paths saved in brief.json.
    """
    out = brief.demo() if demo else brief.build(date, qcom_sales_file, stock_file, stock_level,
                                                 absent_workers, lead_time, fill_rate)
    return {k: v for k, v in out.items()}


def pack() -> Pack:
    return Pack(name="daily-brief",
                description="One-page daily brief: headcount, reorders and stockout risks with reasons",
                instructions=INSTRUCTIONS, tools=[daily_brief])
