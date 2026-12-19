# Data format

All files are CSV with a header row. Put them in `~/.supply-chain-agents/`
or the folder named by `SCA_HOME`.

Activities: `receiving`, `putaway`, `picking`, `packing`, `loading`.
Inbound units drive receiving and putaway; outbound units drive picking,
packing and loading. Departments and SKU classes are free text, but must match
across files.

## task_log.csv

| column | type | example |
|---|---|---|
| date | YYYY-MM-DD | 2026-03-02 |
| worker_id | text | W014 |
| activity | text | picking |
| department | text | Furniture |
| sku_class | text | large |
| units | integer > 0 | 12 |
| minutes | number > 0 | 31.5 |

One row per completed task, for example from WMS scan timestamps. Minutes
should be direct working time on the task.

## volumes.csv

| column | type | example |
|---|---|---|
| date | YYYY-MM-DD | 2026-03-02 |
| department | text | Home Goods |
| sku_class | text | small |
| inbound_units | integer | 2900 |
| outbound_units | integer | 2950 |

## roster.csv

| column | type | example |
|---|---|---|
| worker_id | text | W014 |
| primary_activity | text | picking |
| skills | `;`-separated activities | picking;packing |
| skill_factor | number, 1.0 = standard pace, 1.2 = 20% slower | 0.95 |
| shift | text (optional) | day |

## Files the tools write

`standards.csv`, `forecast.csv`, `plan_summary.csv`, `plan_assignments.csv`,
`plan_workload.csv`. The synthetic generator also writes
`hidden_true_standards.csv`; with your own data that file does not exist and
grading is skipped.
