"""Daily brief pack: one MCP tool that chains the labour and inventory packs."""

from __future__ import annotations

from . import brief
from .packs import Pack

INSTRUCTIONS = (
    "Daily brief. Call daily_brief (demo=True when the user has no data yet) and present it as is: "
    "headline lines first, then every warning, then the two tables. Each row carries a 'because' with the numbers that "
    "produced it; quote it when asked why, and never change a headcount or an order yourself. "
    "If a section was skipped, say which file it needs."
)


def daily_brief(demo: bool = False, date: str | None = None, sales_file: str | None = None,
                stock_file: str | None = None,
                absent_workers: list[str] | None = None, lead_time: int | None = None,
                fill_rate: float | None = None, missing_stock_is_zero: bool | None = None) -> dict:
    """Tomorrow's headcount per activity and today's reorders, each with its reason.

    demo=True builds a fictional warehouse first. Otherwise it uses the labour files in
    the workspace, plus sales_file (date, item, qty, optional location) and stock_file
    (item, location, on_hand, on_order) or the paths saved in brief.json. Items with unknown stock get no
    order and are listed in warnings; set missing_stock_is_zero only if the user confirms that their export
    leaves out items with no stock.
    """
    out = brief.demo() if demo else brief.build(date, sales_file, stock_file, absent_workers,
                                                 lead_time, fill_rate, missing_stock_is_zero)
    return {k: v for k, v in out.items()}


def pack() -> Pack:
    return Pack(name="daily-brief",
                description="One-page daily brief: headcount and reorders with reasons",
                instructions=INSTRUCTIONS, tools=[daily_brief])
