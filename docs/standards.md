# Standards: how long the work takes

The plan turns volume into hours, so everything rests on how the time per item is written down.

## What real pick times say

We tested it on 68,053 pick tasks from a real warehouse, 206 articles
([public data](https://github.com/samrabehic/wms-picking-time-prediction-dataset-results), not
included here). One fifth of the tasks was hidden at a time. Each score below is the average miss on
the hours of a block of up to 400 hidden tasks from 20 random articles.

| how the standard is written | average miss on hours | blocks within 10% | bias |
|---|---:|---:|---:|
| one rate per unit | 23.0% | 29% | -1.1% |
| one time per task | 14.1% | 43% | +3.0% |
| minutes per unit by SKU | 9.1% | 64% | +1.6% |
| **by SKU, time per task + per unit** | **7.7%** | **71%** | **+1.0%** |

Two things matter, and both are simple:

1. **Which item it is.** Standards by SKU cut the miss from 23% to 9%.
2. **How many tasks, not only how many units.** A pick of 6 units and a pick of 48 took about the same time:

| units in the pick | tasks | median seconds |
|---|---:|---:|
| 1-6 | 12,019 | 28 |
| 7-12 | 17,193 | 28 |
| 13-24 | 19,451 | 27 |
| 25-48 | 10,680 | 29 |
| 49-96 | 4,614 | 37 |
| 97+ | 4,096 | 82 |

Counting tasks instead of units already takes the simple average from 23% to 14% with no SKU data at all.

**Limits.** One warehouse, picking only. The data has no dates, so we could not test whether standards
go stale, and the blocks are ours, not real days. Each article has about the same number of rows, so the mix is
not the site's real mix. The blocks change their mix on purpose. On a site whose mix hardly
changes, one average does nearly as well, because its errors cancel out. The gain also depends on how far apart the SKUs are: here each article had its
own standard, while a site with four broad classes should expect less.
Tasks over 30 minutes were left out (0.2%). With a limit of 10 minutes the last row is 5.3%, with 240 minutes 9.9%, and
the order of the methods that use the SKU does not change.

Rebuild it with `python scripts/pick_time_test.py picking_items_data.csv`.

## The two-part standard

    minutes = min_per_task x tasks + min_per_extra_unit x units

One line is fitted per activity, and each department and SKU class gets a multiplier for how slow it is.
Cells with few tasks are pulled toward the same SKU class elsewhere, and that toward the whole activity.
Where time really is proportional to units, the fixed part comes out near zero and nothing changes.

The planner uses it when `volumes.csv` has `inbound_tasks` and `outbound_tasks`. `sca import` writes them for you.
Without them it falls back to minutes per unit.

If your system only exports totals per person and day, map its scan or task count to `tasks` (see
[data-format.md](data-format.md)). The two-part standard is then fitted on the totals.

## Test your own standards

```bash
sca standards --test
```

It learns on your older days, predicts the hours of your newest 28 from the real units and tasks, and compares five
ways of writing the standard. If the simple average wins, it says so.

## When the log holds every task

`sca import` counts volumes from the task log, so the log is complete and two more things are possible:

- **Each activity gets its own share of the flow.** If 40% of picked units are packed, only those are planned for packing.
  Before v0.9 every activity was planned for every unit of its flow.
- **The backtest is judged by logged time**, not by our own standards.
