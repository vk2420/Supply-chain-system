# Supply Chain Agents

An open source, install-once planner for warehouses and stock, built as a small
team of agents. Plug it into Claude (or any MCP client) and ask:
*"How many people do I need tomorrow, and where?"* or
*"What should I reorder today, and how much?"*

The rule that holds it together: **an agent can explain a headcount, challenge
it or escalate it. It never makes one up.** Every number comes from a
deterministic engine you can read and test.

> Status: early (v0.4). Two packs: warehouse labour (runs end to end on a
> synthetic warehouse, imports your task history, backtests against the shifts
> you ran, sizes the permanent team per department and deploys it across
> departments day by day) and inventory replenishment (min-max, (s,Q), (R,S),
> EOQ, fill-rate safety stock, trained and tested on public Kaggle sales data).
> No company data is included in this repository.

## Why

A single "units per hour" figure for the whole building does not work. A sofa
pick and a mug pick are different jobs. Receiving, putaway, picking, packing
and loading all run at different speeds, and when the SKU mix changes the
right headcount moves with it. This project measures work in **minutes per
unit by activity, department and SKU class**, then turns forecast units into
standard hours and standard hours into people.

## Install (one time)

You need [uv](https://docs.astral.sh/uv/) (or pipx).

```bash
uv tool install git+https://github.com/vk2420/Supply-chain-system
sca demo
```

`sca demo` builds a fictional warehouse called **DC-01** (three departments:
Furniture, Home Goods, Bulky; 130 workers; 120 days of history) and plans the
next day:

```
| activity  | workload h | required FTE | headcount | shortfall h | cross-trained |
|-----------|-----------:|-------------:|----------:|------------:|--------------:|
| receiving |     109.02 |        16.03 |        16 |         0.0 |             2 |
| putaway   |     199.22 |         29.3 |        30 |         0.0 |            11 |
| picking   |     265.35 |        39.01 |        39 |         0.0 |            13 |
| packing   |     166.58 |         24.5 |        24 |         0.0 |             6 |
| loading   |      98.41 |        14.47 |        15 |         0.0 |             0 |

| department | workload h | headcount | from other depts | overtime h | flex h |
|------------|-----------:|----------:|-----------------:|-----------:|-------:|
| Bulky      |     226.26 |        32 |                0 |        0.0 |    0.0 |
| Furniture  |     319.67 |        49 |                7 |        0.0 |    0.0 |
| Home Goods |     292.65 |        43 |                2 |        0.0 |    0.0 |
```

(Headcount can sit just under required FTE because faster workers carry more
than one FTE of standard hours.)

## Size the permanent team, then deploy it every day

Nobody hires and releases warehouse staff day by day, and no agency will
supply that. So the labour problem has two levels:

1. **Strategic (monthly or quarterly): `sca size`.** How many permanent people
   each department should have, how many of them to cross-train for another
   department, and which weekdays to give rest days on. Every historical day
   is a scenario the same team has to cover, using in this order: people in
   their home department, cross-trained people moved from another department,
   overtime, and a small flex (temp or agency) pool. A mixed-integer programme
   picks the cheapest team that does it, and the last 28 days are held back
   to test it on days it has not seen.
2. **Daily: `sca plan`.** Puts the people who turned up into departments and
   activities they are trained for, and only then adds overtime and flex hours.

The headline number is **core coverage**: the share of the workload done by
the permanent team in normal hours, without overtime or flex people.

On the demo site (`sca generate && sca size --growth 5`):

| option | core headcount | cross-trained | core coverage | days with work undone | weekly cost (core shifts) |
|---|---:|---:|---:|---:|---:|
| recommended | 136 | 12 | 93.9% | 0 | 903.7 |
| same, no cross-training | 136 | 0 | 92.7% | 1 | 913.1 |
| permanent staff only, sized for peaks | 185 | 0 | 100.0% | 0 | 1110.0 |
| current roster (130, by department) | 130 | 17 | 89.3% | 12 | 933.2 |

Tested on the 28 held-back days, the recommended team covered 93.0% of the
work in normal hours with no day left undone.

Staffing every day from permanent people (23% dearer here) means paying for idle people on
quiet days; staffing for the average means a short day every week. The
answer sits in between, and cross-training plus rest days on quiet weekdays
move it further. All costs and limits are settings (`sca size --help`); the
daily plan uses the same overtime and flex limits.

## Bring your own history

The planner learns everything from your past work: minutes per unit for each
activity, department and SKU class, daily volumes, who is trained on what and
how fast each person works.

```bash
sca template --out my-site          # example export, mapping.json, shifts template
# edit my-site/mapping.json so "columns" names the headers in your WMS export
sca import my_task_export.csv --mapping my-site/mapping.json --actual-shifts shifts_we_ran.csv
sca backtest                        # our plan vs what you actually ran, last 28 days
sca plan                            # plan the next day
```

What you need:

- **A task export**: one row per completed task with who, what activity,
  how many units and either start/end times or a duration. Department and SKU
  class are optional; SKU class can be derived from item cube or weight.
  Coded task types (`PCK`, `RCV`, ...) are translated by the mapping.
- **Optional: the shifts you actually ran** (date, activity, headcount), so the
  backtest can compare. Without it you still get standards and plans.

The import report says exactly what was kept, what was dropped and why
(missing times, durations over the limit, unknown task types, rates more than
10x off the median), and warns about thin data. Details in
[docs/data-format.md](docs/data-format.md).

### Backtest

For each past day, the planner only sees history before that day. It compares
three headcounts per activity: what it would have planned, what the work that
actually arrived needed at standard pace, and what you ran. On the demo site,
which staffs from last week's volume plus 8%, a 28-day backtest looks like:

| | over-staffed (person-days) | short-staffed (person-days) |
|---|---:|---:|
| shifts the site ran | 323.8 | 78.4 |
| this planner | 153.0 | 104.5 |

Far less over-staffing, but more short days, because the plan has no safety
margin yet. That trade-off is exactly what a backtest on your own data should
show you before you trust it.

## Inventory replenishment

Reorder points, min-max levels, order quantities and an order proposal per SKU
and location, from your sales history:

```bash
sca inventory backtest sales.csv                 # train on one year, test on the next
sca inventory plan sales.csv --stock stock.csv   # min / max per SKU today + what to order
```

It compares the usual days-of-cover rule of thumb with the textbook policies,
(s,Q), min-max (s,S) and periodic (R,S), with EOQ order sizes and safety stock
set from a **fill-rate target** through the normal loss function, or from the
real distribution of past demand for lumpy items. Demand is segmented by
Syntetos-Boylan class (smooth, erratic, intermittent, lumpy) and ABC; lumpy
items are forecast with Croston-SBA. Then it **trains**: on the year before the
test year it corrects each segment's safety factor until the target is met and
picks the cheapest policy per segment. The test year is never seen.

Tested on two public Kaggle datasets (files not included; see
[docs/replenishment.md](docs/replenishment.md) for links and all formulas):

| dataset | rule of thumb | this planner (target 95%) |
|---|---|---|
| 500 store-item series, daily retail, tested on 2017 | 100% fill, 13.3 days of stock | 95.0% fill, 4.7 days of stock |
| 2,849 product-warehouse series, lumpy B2B orders, tested on 2016 | 87.9% fill, 16.2 days | 96.7% fill, 30.9 days, 34% lower total cost |

On the retail data it hits whatever target it is given on the unseen year:
95.0%, 98.1%, 99.1% and 99.6% for targets of 95, 98, 99 and 99.5%, with 57 to
64% less stock than the rule of thumb.

## Use it from Claude (MCP)

Add this to your Claude Desktop config (`claude_desktop_config.json`), or the
equivalent for your MCP client:

```json
{
  "mcpServers": {
    "supply-chain-agents": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/vk2420/Supply-chain-system", "sca-mcp"]
    }
  }
}
```

For Claude Code: `claude mcp add supply-chain-agents -- uvx --from git+https://github.com/vk2420/Supply-chain-system sca-mcp`

Then ask things like:

- "Generate the demo warehouse and plan tomorrow."
- "Import ~/exports/tasks_q3.csv with my mapping and tell me what was dropped."
- "Backtest the last 4 weeks against the shifts we ran."
- "W004 and W017 called in sick. Re-plan."
- "Furniture volume is 20% above forecast. What changes?"
- "It's 4 hours into the shift and picking has done 90 standard hours. Are we on pace?"
- "Backtest replenishment on ~/data/sales.csv with a 5-day lead time and a 98% fill rate."
- "Here is today's stock file. What should I order?"
- "One SKU sells 40 a day, sd 12, lead time 5 days. Min, max and EOQ?"

### Tools

| tool | agent | what it does |
|---|---|---|
| `generate_demo_warehouse` | | synthetic DC-01 data with hidden true standards |
| `write_import_templates` | Import | example export, mapping and shifts template |
| `import_history` | Import | cleans your task export, derives volumes and roster, writes a report |
| `backtest_plan` | Backtest | plan vs needed vs actually ran, over past days |
| `check_data` | Data | checks input files, flags missing columns and bad rows |
| `estimate_standards` | Standards | minutes per unit by activity, department, SKU class (partial pooling) |
| `forecast_volume` | Volume | units in and out for a date, with a 21-day backtest |
| `size_core_team` | Workforce | permanent headcount per department, cross-training, rest days, options compared |
| `plan_day` | Planning | workload hours and worker assignments (OR-Tools CP-SAT), across departments, then overtime and flex |
| `check_floor_pace` | Floor | hourly pace vs plan, suggested moves between activities |
| `replan_exception` | Exceptions | re-plans for absences or volume surprises, shows the change |
| `run_daily_cycle` | Coordinator | runs the whole cycle and returns a markdown report |
| `backtest_replenishment` | Replenishment | trains on one year of sales, tests every policy on the next |
| `plan_replenishment` | Replenishment | min, max, safety stock, EOQ per SKU; order proposal from a stock file |
| `single_sku_policy` | Replenishment | EOQ, safety stock, reorder point and min-max for one SKU |

## How it works

```
  Import ──> Data ──> Standards ──> Volume ──> Planning ──> Floor / Exceptions
  (your WMS  (checks   (pooled       (day-of-   (CP-SAT      (hourly pace,
   export)    inputs)   min/unit)     week ×     assignment   re-plans)
                                      level)     to skills)
                                                     │
                                                 Backtest (plan vs what you ran)

  Coordinator runs the daily cycle and writes the report.
```

- **Standards**: each cell's minutes per unit is pulled toward the same
  activity and SKU class in other departments, by `n / (n + k)`, with `k`
  estimated from the data. Cells with lots of tasks keep their own rate;
  sparse cells borrow strength.
- **Forecast**: day-of-week profile over the last 8 weeks, times the recent
  2-week level. Simple on purpose, with a backtest so you can prove a better
  model beats it.
- **Plan**: workload hours = units × minutes per unit ÷ 60. Each worker brings
  `(shift − breaks) × utilisation ÷ personal speed factor` hours. CP-SAT covers
  the workload with as few people as possible, only on activities they are
  trained for, preferring their primary activity.
- **Core team**: a two-stage stochastic programme (OR-Tools with SCIP). Stage
  one picks integer headcount per department, cross-training per department
  pair and rest days per weekday; stage two covers each historical day with
  moves, overtime and flex at their costs. Cross-trained people work at 85%
  speed outside their home department, flex people at 75%.
- **Synthetic truth**: the generator writes `hidden_true_standards.csv`, so you
  can grade the standards engine. On the demo it lands within about 3%.

More detail in [docs/architecture.md](docs/architecture.md).

## Where your data lives

Everything is written to `~/.supply-chain-agents/` (or the folder in
`SCA_HOME`) and runs locally on your laptop. Nothing is sent anywhere unless
your MCP client sends tool output to its own model.

## Domain packs

The MCP server loads tools from **packs**. Warehouse labour is the first one,
inventory replenishment the second.
The shared core (column mapping, validation, import reports, the MCP server)
knows nothing about warehouses, so a later pack for buying, selling or
merchandising can reuse it and show up in the same server once installed. See
[docs/domain-packs.md](docs/domain-packs.md).

## Commands

```
sca demo                  generate DC-01 and plan the next day
sca generate --days 180   generate synthetic data only
sca template [--out DIR]  write an example export, mapping and shifts template
sca import EXPORT.csv --mapping mapping.json [--actual-shifts S.csv] [--roster R.csv] [--volumes V.csv]
sca backtest [--days 28]  compare the plan with the shifts you ran
sca size [--growth 5] [--flex-max 15] [--overtime-max 0.15] [--shift-cost 120]
                          permanent team per department, cross-training, rest days
sca plan [--date D] [--absent W001 W002] [--json]
sca standards             estimate and print standards
sca inventory backtest SALES.csv [--fill-rate 0.95] [--lead-time 7] [--review-period 7] [--mapping m.json]
sca inventory plan SALES.csv [--stock STOCK.csv] [--pack-size 12] [--moq 24]
sca mcp                   start the MCP server (stdio)
```

## Develop

```bash
git clone https://github.com/vk2420/Supply-chain-system && cd Supply-chain-system
uv venv && uv pip install -e ".[dev]"
pytest
```

## Roadmap

- [x] Synthetic warehouse with hidden true standards
- [x] Pooled standards engine, graded against the truth
- [x] Day-ahead plan with CP-SAT
- [x] Floor pace check and exceptions re-plan
- [x] MCP server
- [x] Import your own task history, with a validation report
- [x] Backtest against the shifts you actually ran
- [x] Pack layer so other domains can plug into the same server
- [x] Permanent team sizing, cross-training and rest days; cross-department daily plan
- [ ] Safety-margin setting tuned from the backtest
- [ ] Shift-level and hourly plans (arrival curves, cut-off times)
- [ ] Learning-curve and fatigue factors in the standards
- [ ] Better forecast models, only where they beat the baseline
- [ ] Ready-made mappings for common WMS exports
- [ ] Evaluation set of planner questions for the assistant

Ideas and pull requests welcome. Please never commit real company data;
use the synthetic generator for examples and tests.

## License

MIT
