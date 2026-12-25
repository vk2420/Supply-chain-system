# Daily brief

One command, one page, three answers. Each line says which numbers produced
it, so a supervisor can disagree with a reason instead of a black box.

```bash
sca brief --demo                               # fictional site and brand, no data needed
sca brief                                      # your labour files in the workspace
sca brief --qcom-sales sales.csv --stock stock.csv --stock-level city --lead-time 3
```

Or from Claude: "Give me today's brief" calls the `daily_brief` tool.

| section | question | engine | needs |
|---|---|---|---|
| 1. People | how many people per activity tomorrow? | labour pack: forecast × standards × safety margin → CP-SAT | `volumes.csv`, `task_log.csv`, `roster.csv` (from `sca import`) |
| 2. Reorders | what do I order today, and how much? | inventory pack: min-max on **recovered** demand | the quick commerce sales file + a stock file (item, location, on_hand, on_order) |
| 3. Stockout risks | which dark-store SKUs will run out tomorrow? | quick commerce pack: demand recovery | daily sales per store and SKU with `oos_hours` |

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
  time and fill rate), and the order-up-to level. Demand here is sales **plus
  the demand lost while the shelf was empty**, so a SKU that sold little
  because it ran out is not under-ordered again. Ordering on raw sales is the
  quiet loop that keeps fast sellers short.
- **Stockout risks.** The 5% of store x SKU pairs most likely to lose sales
  tomorrow, ranked by the chance they run out (from the site's own last 28
  days) times the units they lose if they do. On open dark-store data, 73% of
  listed pairs ran out the next day, against 49% for any pair (see
  [quick-commerce.md](quick-commerce.md)). For each one: on a day a store runs
  out, units sold equal what was put on the shelf, so the median of those days
  is the refill the store actually gets. The brief compares it with the demand
  reached on 1 day in 10 and suggests the refill that closes the gap.

## What we took from Blinkit and Walmart

We studied how two operators at the top of their domains plan, using only
public sources, and kept the ideas that fit an open, explainable tool.

| practice | who | what we did with it |
|---|---|---|
| Availability is the operating metric, measured per dark store and SKU, and true demand is what you plan on | quick commerce operators such as Blinkit, which is moving to an inventory-led model and expects better "availability, fill rates" from it ([YourStory, Jul 2025](https://yourstory.com/2025/07/blinkit-eyes-margin-shifts-inventory-model-sight-3000-dark-stores)) | reorders and refills in the brief run on recovered demand, not sales; the risk list is per store × SKU |
| Models "forget" one-time anomalies such as a freak storm so they don't distort future plans | Walmart ([Walmart Global Tech](https://tech.walmart.com/content/walmart-global-tech/en_us/blog/post/walmarts-ai-powered-inventory-system-brightens-the-holidays.html)) | `one_off_days` in the labour margin policy |
| "The AI makes recommendations, the associate is ultimately in charge", and associate feedback tunes the system | Walmart (same source) | every brief line has a "because"; the assistant is told to explain numbers, not change them, and `check_answer` finds the ones no tool returned |
| Stable core schedules (same shifts for 13+ weeks), demand-based shifts around them, and cross-training so people can pick up shifts in other areas | Walmart ([2018 announcement](https://corporate.walmart.com/news/2018/11/13/new-scheduling-system-gives-associates-more-consistency-and-flexibility)) | core-team sizing (PR #1: fixed core + daily cross-department deployment); the brief shows how many people were borrowed across activities |

Not copied: real-time hourly re-forecasting and city-wide placement models.
They need live data feeds this open tool does not have yet.
