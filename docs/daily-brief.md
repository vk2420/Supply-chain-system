# Daily brief

One command, one page, two answers. Each line says which numbers produced
it, so a supervisor can disagree with a reason instead of a black box.

```bash
sca brief --demo                               # fictional site, no data needed
sca brief                                      # your labour files in the workspace
sca brief --sales sales.csv --stock stock.csv --lead-time 3
```

Or from Claude: "Give me today's brief" calls the `daily_brief` tool.

| section | question | engine | needs |
|---|---|---|---|
| 1. People | how many people per activity tomorrow? | labour pack: forecast × standards × safety margin → CP-SAT | `volumes.csv`, `task_log.csv`, `roster.csv` (from `sca import`) |
| 2. Reorders | what do I order today, and how much? | inventory pack: min-max on sales history | a sales file (date, item, qty, optional location) + a stock file (item, location, on_hand, on_order) |

For brands selling through dark stores, `qcom brief` in
[Quick-commerce-for-all](https://github.com/vk2420/Quick-commerce-for-all) lists stockout risks and
reorders on demand with the empty-shelf hours added back.

Unknown stock is not zero stock: a SKU that is missing from the stock file, or has a blank, negative or duplicate
row, gets no order and is named under **Check before you act**, together with data problems and absent ids that
match nobody. If your export leaves out items with no stock, add `--missing-stock-is-zero`.

Sections without data are skipped, with a line saying which file would turn
them on. Paths can be saved in `brief.json` in the workspace so the daily run
is just `sca brief`.

## How each reason is built

- **People.** `6,298 units outbound forecast (+2% on the usual Tuesday) = 260
  standard hours; x1.05 safety margin -> 274 h / 6.8 h per person; 13 borrowed
  from another activity`. The comparison with the same weekday over the last
  four weeks tells a supervisor at a glance whether tomorrow is normal.
- **Reorders.** Days of cover, the reorder point and what it protects (lead
  time and fill rate), and the order-up-to level. Demand here is recorded
  sales: if an item was out of stock often, its real demand was higher.

## What we took from Walmart

We studied how a large operator plans, using only public sources, and kept the ideas that fit an open, explainable tool.

| practice | who | what we did with it |
|---|---|---|
| Models "forget" one-time anomalies such as a freak storm so they don't distort future plans | Walmart ([Walmart Global Tech](https://tech.walmart.com/content/walmart-global-tech/en_us/blog/post/walmarts-ai-powered-inventory-system-brightens-the-holidays.html)) | `one_off_days` in the labour margin policy |
| "The AI makes recommendations, the associate is ultimately in charge", and associate feedback tunes the system | Walmart (same source) | every brief line has a "because"; the assistant is told to explain numbers, not change them, and `check_answer` finds the ones no tool returned |
| Stable core schedules (same shifts for 13+ weeks), demand-based shifts around them, and cross-training so people can pick up shifts in other areas | Walmart ([2018 announcement](https://corporate.walmart.com/news/2018/11/13/new-scheduling-system-gives-associates-more-consistency-and-flexibility)) | core-team sizing (PR #1: fixed core + daily cross-department deployment); the brief shows how many people were borrowed across activities |

Not copied: real-time hourly re-forecasting and city-wide placement models.
They need live data feeds this open tool does not have yet.
