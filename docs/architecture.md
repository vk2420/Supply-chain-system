# Architecture

## Design rule

Numbers first, AI last. The agents and the language model work around the
numbers: they read inputs, run engines, compare, explain and escalate. A
headcount always comes from `standard hours of the work ÷ productive hours`,
assigned by a solver. If a tool did not return a number, the assistant should
not state one.

## Three horizons

| horizon | question | engine | agent |
|---|---|---|---|
| Months ahead | How much volume is coming? | forecast (baseline + backtest) | Volume |
| Month / quarter | How many permanent people per department, who to cross-train, which rest days? | two-stage MIP over historical days (SCIP) | Workforce |
| Tomorrow | Who works where? | workload + CP-SAT assignment | Planning |
| This hour | Will we make the cut-off? Who moves? | quarter-hour flow by step and shift, moves tried on the rest of the day ([floor.md](floor.md)) | Floor |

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

Each cell also has a two-part standard, a time per task plus a time per unit, because a pick of 6 units
takes about as long as a pick of 48. See [standards.md](standards.md) for the test on real data.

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

## Core team and cross-department deployment

Hiring is slow and sticky, so headcount is a strategic decision and
deployment is a daily one.

**Sizing** (`workforce.size_core_team`). Inputs: person-shifts of work per
day and department (volumes x standards / productive hours) and a
`WorkforcePolicy` (shifts per week, absence, overtime and flex limits and
premiums, cross-department speed, training cost, growth). Decisions:

- `core[d]`: permanent people with home department `d` (integer)
- `cross[d, e]`: people from `d` also trained for `e` (integer, capped at a share of `core[d]`)
- `off[weekday, d]`: rest days, summing to `(7 - shifts per week) x core[d]`

For every historical day `s`, people present are
`(1 - absence) x (core[d] - off[weekday(s), d])`; moves, overtime and flex
then close the gap, and any work still undone carries a penalty. The
objective is the average daily cost: core shifts paid, training spread over
the horizon, and the expected overtime, flex and undone work. This is the
classic flexible-workforce trade-off: one more permanent person costs the
same every day but only helps on the days the work is there, so the optimum
sits where that person is busy often enough, and cross-training lets one
spare person help any department that is busy.

Options compared in the report: the recommendation, the same without
cross-training, permanent staff only sized for peaks, and the current roster
(when it has home departments). The last 28 days are held back: the team is
chosen on earlier days and tested on those.

**Daily deployment** (`workforce.deploy_day`). CP-SAT places each person on
one (department, activity) they are trained for, cross-department at 85%
speed. Overtime is capped per person in the cell, flex hours by the site
pool. With `floor_setup.json`, the people on shift between any hour and a cut-off must be able to do the work
released after that hour and due by then ([floor.md](floor.md)). Priorities, from most to least costly: undone work, flex hours,
overtime hours, people out of their home department, people used, people
off their primary activity. Core coverage for the day is the workload minus
overtime, flex and shortfall, over the workload.

## Code map

| module | role |
|---|---|
| `synthetic.py` | fictional DC-01: roster, volumes, task log, hidden truth |
| `standards.py` | pooled minutes-per-unit estimates and grading |
| `standards_test.py` | the standards against plain averages on the newest days |
| `worklog.py` | complete task logs: logged hours, and the share of each flow an activity handles |
| `known_work.py` | booked orders, expected receipts and backlog for the plan |
| `forecast.py` | baseline forecast and walk-forward backtest |
| `planner.py` | workload hours and CP-SAT assignment (site as one pool) |
| `workforce.py` | core team sizing (MIP) and cross-department daily deployment (CP-SAT) |
| `floor.py` | the shift hour by hour: cut-offs, waiting between steps, speed today, suggested moves |
| `shift_day.py`, `floor_view.py` | the running day in `floor_day.json`, and the supervisor's screen |
| `floor_test.py` | made-up bad days: these moves against a simple rule and no moves |
| `agents.py` | the agents and the report |
| `core.py` | domain-neutral schemas, column mapping, validation |
| `importer.py` | WMS task export -> task log, volumes, roster |
| `backtest.py` | plan vs needed, a simple rule and what actually ran |
| `packs.py`, `labour_pack.py` | pack discovery and the warehouse labour tools |
| `replenishment.py` | inventory formulas: EOQ, normal loss, fill-rate safety factor, Croston-SBA, demand classes, ABC-XYZ, empirical levels |
| `inventory_data.py`, `inventory_sim.py`, `inventory_pack.py` | sales import (generic and Kaggle formats), daily replay with train-then-test tuning, replenishment tools |
| `cost_setup.py`, `cost_engine.py`, `courier.py`, `cost_demo.py`, `cost_pack.py` | cost to serve: setup questions and checks, costing and report, courier price card by weight and distance, fictional company with true costs, tools |
| `answer_check.py` | ledger of tool results; checks a draft answer against it |
| `mcp_server.py` | MCP tools over the agents |
| `cli.py` | `sca` command |
