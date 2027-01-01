# Supply Chain Agents

An open source, install-once planner for warehouses and stock, built as a small
team of agents. Plug it into Claude (or any MCP client) and ask:
*"How many people do I need tomorrow, and where?"* or
*"What should I reorder today, and how much?"*

The rule that holds it together: **an agent can explain a headcount, challenge
it or escalate it. It never makes one up.** Every number comes from a
deterministic engine you can read and test.

> Status: early (v0.11). Three packs: warehouse labour (runs end to end on a
> synthetic warehouse, imports your task history, plans from the forecast plus the
> orders you already have, backtests against the shifts you ran and a simple rule, sizes the permanent team per department and deploys it across
> departments day by day), inventory replenishment (min-max, (s,Q), (R,S),
> EOQ, fill-rate safety stock, trained and tested on public Kaggle sales
> data), and cost to serve (what each order costs, experimental, not proven on
> real costs). No company data is included in this repository.
>
> Selling through dark stores? Quick commerce now has its own repository:
> [Quick-commerce-for-all](https://github.com/vk2420/Quick-commerce-for-all).

## Why

A single "units per hour" figure for the whole building does not work. A sofa
pick and a mug pick are different jobs. Receiving, putaway, picking, packing
and loading all run at different speeds, and when the SKU mix changes the
right headcount moves with it. This project measures work by **activity,
department and SKU class, as a time per task plus a time per unit**, then turns
volume into standard hours and standard hours into people.

**Tested on real pick times:** on 68,053 picks from a real warehouse
([public data](https://github.com/samrabehic/wms-picking-time-prediction-dataset-results)), one units-per-hour
rate missed the hours of a block of work by 23% on average. Standards by SKU, with a time per
task and per unit, missed by 7.7%. That is one warehouse, picking only, on blocks of work we put together ourselves with
a changing mix of goods. Where the mix is steady, a simple average does nearly as well. Details and limits:
[docs/standards.md](docs/standards.md).

## What's inside

[![test](https://github.com/vk2420/Supply-chain-system/actions/workflows/test.yml/badge.svg)](https://github.com/vk2420/Supply-chain-system/actions/workflows/test.yml)
[![repo hygiene](https://github.com/vk2420/Supply-chain-system/actions/workflows/hygiene.yml/badge.svg)](https://github.com/vk2420/Supply-chain-system/actions/workflows/hygiene.yml)

One install gives you a set of **domain packs**. Each pack answers one
planning question with code you can test, and shows up as tools in Claude or
any MCP client.

| pack | the question it answers | status |
|---|---|---|
| Daily brief | What do I need to act on today, across people and stock? | available (`sca brief`) |
| Labour: daily plan | How many people do I need tomorrow, in which activity? | available (`sca plan`) |
| Labour: the supervisor's hour | Will we make the cut-off, and who should move now? | available (`sca shift`), tested on made-up days only |
| Labour: core team sizing | How many permanent people per department, and whom to cross-train? | available (`sca size`) |
| Inventory replenishment | When and how much should I reorder, per SKU? | available (`sca inventory`) |
| Quick commerce | Which dark-store SKUs lose sales to stockouts, and what to do about them? | moved to [Quick-commerce-for-all](https://github.com/vk2420/Quick-commerce-for-all) |
| Cost to serve | What does each order really cost, and which ones lose money? | experimental (`sca cost`), do not rely on single-order costs |
| Simulated warehouse | Does an AI manager beat plain code on the same days? | starter kit ready, simulator open for a contributor: [start here](starter/warehouse-simulator/README.md) |
| Buying, selling, merchandising | What to buy, price and range, using the same core | planned, [propose one](https://github.com/vk2420/Supply-chain-system/issues/new?template=new_pack.yml) |

**Try it in 60 seconds:** run the two commands under [Install](#install-one-time).
No account, API key or data of your own is needed. Everything runs on
synthetic data on your laptop.

## Install (one time)

You need [uv](https://docs.astral.sh/uv/) (or pipx).

```bash
uv tool install git+https://github.com/vk2420/Supply-chain-system
sca brief --demo
```

`sca brief --demo` builds a fictional warehouse and prints a one-page **daily
brief**: tomorrow's headcount per activity and today's reorders, each line with
the numbers that produced it:

```
- People: 130 on shift for 2026-05-05 (planned to cover 80% of days), 0 spare.
- Reorders: 3 lines, 1,081 units; 3 have less cover than the 3-day lead time.

| picking | 39 | 6,180 units outbound forecast (+1% on the usual Tuesday) = 265 standard hours;
            x1.09 safety margin -> 290 h / 6.8 h per person; 16 borrowed from another activity; 28 h overtime;
            1 h from flex/temp staff |
```

See [docs/daily-brief.md](docs/daily-brief.md). For the labour plan alone,
`sca demo` builds a fictional warehouse called **DC-01** (three departments:
Furniture, Home Goods, Bulky; 130 workers; 120 days of history) and plans the
next day:

```
| activity  | forecast h | margin | planned h | required FTE | headcount | shortfall h | cross-trained |
|-----------|-----------:|-------:|----------:|-------------:|----------:|------------:|--------------:|
| receiving |     110.29 |  x1.15 |    126.90 |        18.65 |        17 |         0.0 |             1 |
| putaway   |     201.60 |  x1.15 |    231.49 |        34.05 |        32 |         0.0 |            15 |
| picking   |     265.35 |  x1.09 |    289.90 |        42.63 |        39 |         0.0 |            16 |
| packing   |     166.58 |  x1.09 |    181.91 |        26.75 |        26 |         0.0 |            11 |
| loading   |      98.41 |  x1.09 |    107.73 |        15.84 |        16 |         0.0 |             2 |

Core coverage 91.9% (work done by the permanent team in normal hours)

| department | workload h | headcount | from other depts | overtime h | flex h |
|------------|-----------:|----------:|-----------------:|-----------:|-------:|
| Bulky      |     257.16 |        38 |                0 |       6.02 |   0.71 |
| Furniture  |     354.90 |        48 |                6 |      33.18 |   3.43 |
| Home Goods |     325.87 |        44 |                2 |      30.97 |   1.38 |

| people by shift | day | evening |
|-----------------|----:|--------:|
| receiving       |  13 |       4 |
| putaway         |  18 |      14 |
| picking         |  32 |       7 |
| packing         |  14 |      12 |
| loading         |   9 |       7 |
```

With shifts and truck cut-offs in `floor_setup.json` (`sca shift setup`), the plan also makes sure enough people are there at the right hours,
not only enough over the day. Without that file it plans the day as one block.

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

## During the shift: who to move now

```bash
sca shift demo      # a made-up day where picking falls behind, hour by hour
```

`sca shift` knows your shifts and truck cut-offs. Give it the units done so far, and it says which step will miss a
cut-off, who to move, until when, and what is still at risk after that. It writes `supervisor.html`, a screen that opens on
a phone. On 120 made-up bad days, 11.6% of outbound units missed their cut-off with a daily plan that ignores shifts, 8.0% with one that
knows them, and 2.3% with hourly moves on top (a simple "help whoever is furthest behind" rule: 4.9%, with fewer moves). The plan that knows shifts asked for about
a fifth more overtime and flex hours. No real shift has been run with it yet. How it decides and what it does not cover:
[docs/floor.md](docs/floor.md).

## Bring your own history

The planner learns everything from your past work: minutes per unit for each
activity, department and SKU class, daily volumes, who is trained on what and
how fast each person works.

```bash
sca template --out my-site          # example export, mapping.json, shifts template
# edit my-site/mapping.json so "columns" names the headers in your WMS export
sca import my_task_export.csv --mapping my-site/mapping.json --actual-shifts shifts_we_ran.csv
sca standards --test                # do detailed standards beat a plain average on your data?
sca backtest                        # our plan vs a simple rule and what you ran, last 28 days
sca plan --known tomorrow.csv       # plan the next day from booked orders, backlog and the forecast
```

What you need:

- **A task export**: one row per completed task with who, what activity,
  how many units and either start/end times or a duration. Department and SKU
  class are optional; SKU class can be derived from item cube or weight.
  Coded task types (`PCK`, `RCV`, ...) are translated by the mapping.
- **Optional: the shifts you actually ran** (date, activity, headcount), so the
  backtest can compare them too. Without it the plan is still compared with a simple rule.
- **Optional: what you already know about tomorrow.** Booked orders, expected receipts and backlog, in one
  small file (`known_work_template.csv` from `sca template`). The forecast then only fills what is not booked
  yet. See [docs/data-format.md](docs/data-format.md#known-work-for-the-day-optional).

The import report says exactly what was kept, what was dropped and why
(missing times, durations over the limit, unknown task types, impossible speeds),
how much logged time went with it, and warns about thin data. Details in
[docs/data-format.md](docs/data-format.md).

**Closed days, promotions and holidays.** Weekdays the site never works are planned as
closed without being told. Everything else goes in a small `calendar.csv` (`date`, `closed`,
`event`), passed with `sca import ... --calendar calendar.csv`. `sca calendar --country IN` fills in the
public holidays, `--period year_end=12-29:01-03` adds a period that returns every year, and `sca calendar`
on its own lists quiet days nobody has named yet. The planner learns what each
named event did to volume in the past and applies it to the next one. A day far outside
the usual for its weekday, such as a tenfold typing error, is reported and left out of the
forecast until the calendar confirms it. Results on real data are in
[docs/forecast.md](docs/forecast.md).

### Backtest

For each past day, the planner only sees history before that day. It compares
its headcount per activity with what the day needed, with the shifts you ran, and with
the rule a manager could use without it: the average of the last four same weekdays at one rate, given
the same safety margin. If your log holds every task, "needed" is the time really logged. On the demo site,
which staffs from last week's volume plus 8%, a 28-day backtest looks like:

| | over-staffed (person-days) | short-staffed (person-days) | days short |
|---|---:|---:|---:|
| shifts the site ran | 323.8 | 78.4 | 14 |
| simple rule, same safety margin | 369.0 | 23.4 | 6 |
| plan straight to the forecast | 131.0 | 122.5 | 15 |
| plan with the default safety margin (cover 80% of days) | 395.1 | 17.5 | 4 |

**Read that honestly:** the plan and the simple rule are close here, because the demo's mix of goods
never changes. The plan pulls ahead when the mix moves, and when it is told what is already booked. On four
synthetic sites with a complete log (28 days each), knowing the day's outbound orders the evening before cut surplus from 112 to
100 person-days on average (simple rule: 117), with 1 to 2 short person-days in all three cases.

A forecast is a middle guess, so planning exactly to it leaves the floor short
on roughly every other day. The **safety margin** lifts each activity's hours
by the forecast miss that a chosen share of recent days stayed under, like
safety stock for people. One knob, `target_coverage`; `sca backtest --sweep`
prints the whole trade-off so you can pick it on your own data, and
`sca margin set --short-cost 3 --over-cost 1` picks it from what a short and a
surplus person-day cost you. Details in [docs/safety-margin.md](docs/safety-margin.md).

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

| dataset, target 95% | days-of-cover rule, tuned the same way | this planner | total cost |
|---|---|---|---:|
| 500 store-item series, daily retail, tested on 2017 | 95.1% fill, 6.9 days of stock | 95.0% fill, 4.7 days | −2% |
| 2,849 product-warehouse series, lumpy B2B orders, tested on 2016 | 96.3% fill, 35.9 days | 96.7% fill, 30.9 days | −13% |

The comparison is a simple rule given the same help: its cover days and order size are
also tuned on the training year. Against an untuned 7 to 21 day rule the gap looks much
bigger, but that says more about the rule than about this planner.

On the retail data it hits whatever target it is given on the unseen year:
95.0%, 98.1%, 99.1% and 99.6% for targets of 95, 98, 99 and 99.5%.

## Cost to serve (experimental)

What an order costs across warehouse work, stock and delivery, to the
customer's door, to stores, or a mix that varies by product:

```bash
sca cost demo                          # fictional company with known true costs
sca cost setup                         # it asks how your business works, one question at a time
sca cost run orders.csv products.csv   # then costs every order your way
```

Two-person delivery and assembly at home are included. If you do not know a
rate, the cost is listed as missing instead of guessed. If your courier charges
by weight and distance, `sca cost courier charges.csv` learns the price card
from past charges and tests it on the newest ones.

On real parcel charges it had not seen (Olist, 26,069 orders), the error was
28% per order, against 50% for one flat price. Van sharing, losing orders and
wages are tested on made-up data only. Do not act on a single order's cost.
Method, tests and limits:
[docs/cost-to-serve.md](docs/cost-to-serve.md).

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

- "Give me today's brief." (or "...on demo data")
- "Show me the safety margin trade-off, then set it so a short day counts 3x a surplus one."
- "Generate the demo warehouse and plan tomorrow."
- "Import ~/exports/tasks_q3.csv with my mapping and tell me what was dropped."
- "Backtest the last 4 weeks against the shifts we ran."
- "W004 and W017 called in sick. Re-plan."
- "Furniture volume is 20% above forecast. What changes?"
- "It's 11:00. Here are the units done so far. Will we make the 15:00 trucks, and who should I move?"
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
| `estimate_standards` | Standards | time per task and per unit by activity, department, SKU class (partial pooling) |
| `check_standards` | Standards | tests the standards against plain averages on your newest days |
| `forecast_volume` | Volume | units in and out for a date, with a 21-day backtest |
| `add_known_work` | Planning | booked orders, expected receipts and backlog for a day, used by the plan and re-plans |
| `size_core_team` | Workforce | permanent headcount per department, cross-training, rest days, options compared |
| `plan_day` | Planning | workload hours and worker assignments (OR-Tools CP-SAT), across departments, then overtime and flex |
| `floor_setup` | Floor | shifts, cut-off times and when work is released |
| `start_shift` | Floor | places people by shift so the cut-offs can be met, writes the hourly plan |
| `check_floor_pace` | Floor | which steps will miss a cut-off, who to move now, what is still at risk |
| `record_move` | Floor | a move the supervisor made, or somebody who left |
| `replan_exception` | Exceptions | re-plans for absences or volume surprises, shows the change |
| `run_daily_cycle` | Coordinator | runs the whole cycle and returns a markdown report |
| `safety_margin_tradeoff` | Backtest | over vs short staffing at several safety margins |
| `set_safety_margin` | Planning | target share of days covered, or from the cost of short vs surplus |
| `daily_brief` | Coordinator | headcount and reorders in one page, each with its reason |
| `backtest_replenishment` | Replenishment | trains on one year of sales, tests every policy on the next |
| `plan_replenishment` | Replenishment | min, max, safety stock, EOQ per SKU; order proposal from a stock file |
| `single_sku_policy` | Replenishment | EOQ, safety stock, reorder point and min-max for one SKU |
| `check_answer` | all packs | finds numbers, dates and ids in a draft answer that no tool returned, or that belong to another item |
| `cost_setup_next` | Cost to serve | the next setup question to ask, with its allowed answers |
| `cost_setup_answer` | Cost to serve | checks and saves the user's answer |
| `cost_setup_review` | Cost to serve | the saved answers, and what is unknown or unanswered |
| `cost_to_serve` | Cost to serve | cost per order, product, area and store; orders that lose money |
| `cost_courier_card` | Cost to serve | learns the courier's prices by weight and distance from past charges |
| `cost_demo` | Cost to serve | the pack on a fictional company, graded against hidden true costs |
| `cost_templates` | Cost to serve | example order and product files and a column mapping |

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

- **Standards**: a fixed time per task plus a time per unit when task counts are known, minutes per unit when not. Each cell is pulled toward the same
  activity and SKU class in other departments, by `n / (n + k)`, with `k`
  estimated from the data. Cells with lots of tasks keep their own rate;
  sparse cells borrow strength.
- **Forecast**: day-of-week profile over the last 8 weeks, times the recent
  2-week level. Simple on purpose, with a backtest so you can prove a better
  model beats it.
- **Plan**: workload hours = tasks × minutes per task + units × minutes per unit, ÷ 60. Each worker brings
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
inventory replenishment the second, cost to serve the third. Quick commerce
lives in [its own repository](https://github.com/vk2420/Quick-commerce-for-all) and can be
installed next to this one.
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
sca backtest [--days 28]  compare the plan with a simple rule and the shifts you ran
sca calendar [--country IN] [--period year_end=12-29:01-03] [--month-start]
sca size [--growth 5] [--flex-max 15] [--overtime-max 0.15] [--shift-cost 120]
                          permanent team per department, cross-training, rest days
sca plan [--date D] [--known FILE] [--absent W001 W002] [--json]
sca shift demo | setup | start [--absent W001] | check 11:00 --done COUNTS.csv [--accept] | move W001 --at 11:00 --to DEPT/ACTIVITY | test
                          during the day: hourly plan, cut-off warnings, who to move now
sca standards [--test]    estimate standards, or test them against plain averages
sca inventory backtest SALES.csv [--fill-rate 0.95] [--lead-time 7] [--review-period 7] [--mapping m.json]
sca inventory plan SALES.csv [--stock STOCK.csv] [--pack-size 12] [--moq 24]
sca cost demo             cost to serve on a fictional company with known true costs
sca cost setup [--answer QUESTION=VALUE ...] [--reset]
sca cost template [--out DIR]
sca cost courier CHARGES.csv
sca cost run ORDERS.csv PRODUCTS.csv [--mapping m.json] [--use-example-rates] [--labour-standards]
                          [--transport-bill X] [--warehouse-bill Y] [--wages-bill Z]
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
- [x] Safety-margin setting tuned from the backtest
- [x] Standards tested on real pick times; time per task plus time per unit
- [x] Plan from booked orders, expected receipts and backlog
- [ ] Standards tested on real days from one site, every activity
- [x] Check a draft answer against the tool results (`check_answer`)
- [x] Cost to serve per order, set up by questions
- [x] Cost to serve: courier prices by weight and distance
- [ ] Cost to serve: a test on real van and warehouse costs, what-if comparisons, then route planning
- [x] Shift-level and hourly plans (release curves, cut-off times), with moves during the day
- [ ] The hourly check on a real shift; release curves learned from history
- [ ] Learning-curve and fatigue factors in the standards
- [ ] Better forecast models, only where they beat the baseline
- [ ] Ready-made mappings for common WMS exports
- [ ] Evaluation set of planner questions for the assistant

## Contributing

Ideas and pull requests are welcome. Start with
[CONTRIBUTING.md](CONTRIBUTING.md): it covers the house rules (no company
data, code makes the numbers, offline tests), setup, and how to propose a new
domain pack. CI runs the tests and a hygiene check on every pull request.

## License

MIT
