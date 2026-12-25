# Architecture

## Design rule

Numbers first, AI last. The agents and the language model work around the
numbers: they read inputs, run engines, compare, explain and escalate. A
headcount always comes from `units × minutes per unit ÷ productive hours`,
assigned by a solver. If a tool did not return a number, the assistant should
not state one.

## Three horizons

| horizon | question | engine | agent |
|---|---|---|---|
| Months ahead | How much volume is coming? | forecast (baseline + backtest) | Volume |
| Tomorrow | Who works where? | workload + CP-SAT assignment | Planning |
| This hour | Are we on pace? Who moves? | pace check + move rules | Floor |

The Exceptions agent re-runs the plan when something changes (absences,
surprise volume). The Coordinator runs the daily cycle and writes the report.
The Data agent runs first and stops the cycle if inputs are missing. The
Import agent turns a raw WMS export into clean inputs, and the Backtest agent
replays past days to compare the plan with the shifts that were actually run.

## The standards store

Minutes per unit are kept per **activity × department × SKU class**. Productivity
differs by department mostly because a "unit" means different things: one
small item and one boxed wardrobe are both one unit. Measuring minutes per unit
at SKU-class level makes the work comparable, and the planner adds it back up.

Sparse cells are handled with partial pooling: the estimate is a weighted mix
of the cell's own rate and the rate for the same activity and SKU class across
all departments, with weight `n / (n + k)`.

Factors that are on the roadmap but not yet modelled: learning curves for new
starters, fatigue late in a shift, heat or seasonal effects, travel distance
by zone and floor, and equipment availability.

## Why synthetic data

The generator knows the true standards, so every change to the estimation can
be graded against the truth. Real data can be plugged in through the CSV
formats in [data-format.md](data-format.md); nothing in this repository comes
from a real company.

## Code map

| module | role |
|---|---|
| `synthetic.py` | fictional DC-01: roster, volumes, task log, hidden truth |
| `standards.py` | pooled minutes-per-unit estimates and grading |
| `forecast.py` | baseline forecast and walk-forward backtest |
| `planner.py` | workload hours and CP-SAT assignment |
| `floor.py` | intraday pace and suggested moves |
| `agents.py` | the agents and the report |
| `core.py` | domain-neutral schemas, column mapping, validation |
| `importer.py` | WMS task export -> task log, volumes, roster |
| `backtest.py` | plan vs needed vs actually ran |
| `packs.py`, `labour_pack.py` | pack discovery and the warehouse labour tools |
| `replenishment.py` | inventory formulas: EOQ, normal loss, fill-rate safety factor, Croston-SBA, demand classes, ABC-XYZ, empirical levels |
| `inventory_data.py`, `inventory_sim.py`, `inventory_pack.py` | sales import (generic and Kaggle formats), daily replay with train-then-test tuning, replenishment tools |
| `answer_check.py` | ledger of tool results; checks a draft answer against it |
| `mcp_server.py` | MCP tools over the agents |
| `cli.py` | `sca` command |
