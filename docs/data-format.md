# Data format

Two ways in:

1. **Import a raw export** with `sca import` (recommended). You map your
   columns once in `mapping.json`; the importer cleans the data and writes the
   working files below.
2. **Write the working files yourself** into `~/.supply-chain-agents/` (or
   `SCA_HOME`).

Run `sca template --out my-site` for an example export, a mapping and a
shifts template. All template data is synthetic.

## 1. Raw task export (input to `sca import`)

One row per completed task. Column names can be anything; `mapping.json` says
which is which.

| field | required | notes |
|---|---|---|
| worker_id | yes | user, badge or employee id |
| activity | yes | task type; codes are translated by `activity_map` |
| units | yes | units, pieces or cartons handled (> 0) |
| start_time, end_time | one of these two... | timestamps; minutes = end − start |
| minutes | ...or this | task duration |
| date | no | work date; taken from start_time if missing |
| department | no | area, client or concept; default `All` |
| sku_class | no | handling class; or derive it with `sku_class_rule` |
| sku_measure | no | cube or weight used by `sku_class_rule` |

### mapping.json

```json
{
  "columns": {"worker_id": "User", "activity": "Task Type", "units": "Qty",
              "start_time": "Start", "end_time": "End", "department": "Area",
              "sku_measure": "Unit Cube m3"},
  "activity_map": {"RCV": "receiving", "PTW": "putaway", "PCK": "picking",
                   "PAK": "packing", "LDG": "loading"},
  "activity_flow": {"receiving": "inbound", "putaway": "inbound",
                    "picking": "outbound", "packing": "outbound", "loading": "outbound"},
  "sku_class_rule": {"bins": [0.005, 0.05, 0.3], "labels": ["small", "medium", "large", "bulky"]},
  "default_department": "All",
  "default_sku_class": "standard",
  "max_task_minutes": 240,
  "min_tasks_for_skill": 20
}
```

- `columns`: schema field -> your header.
- `activity_map`: your codes -> activity names (case-insensitive).
- `activity_flow`: every activity you want planned, and whether inbound or
  outbound units drive it. You can add your own (for example
  `"replenishment": "outbound"`). The **first** activity of each flow is where
  daily volumes are counted.
- `sku_class_rule`: when there is no SKU class column, bin `sku_measure`.
  `bins` are the upper edges; there is one more label than bins.
- `max_task_minutes`: longer tasks are treated as scanning errors and dropped.
- `min_tasks_for_skill`: how many tasks of an activity make someone "trained".

### What the importer drops, and tells you about

- required fields empty or unreadable
- activities not in `activity_flow`
- durations missing, zero, negative or over `max_task_minutes`
- minutes per unit more than 10x above or below the median for the same
  activity, department and SKU class

It fails if more than half the rows are dropped (usually a wrong mapping), and
warns when a cell has under 30 tasks or there are under 28 days of history.
Everything is written to `import_report.md`.

### Derived files

- **volumes**: units per day, department and SKU class at the first inbound and
  first outbound activity. Pass `--volumes` to use your own instead.
- **roster**: one row per person seen in the history. Skills are activities
  with at least `min_tasks_for_skill` tasks; `skill_factor` is their minutes
  against the cell average, pulled toward 1.0 when they have few tasks. Pass
  `--roster` to use your own (remove leavers!). `home_department` is where
  they spent most of their time; `departments` adds any other department
  where they did at least `min_tasks_for_skill` tasks and 10% of their time,
  i.e. where they are already cross-trained.

## 2. Actual shifts (optional, for `sca backtest`)

| column | type | example |
|---|---|---|
| date | YYYY-MM-DD | 2026-03-02 |
| activity | same names as the task log | picking |
| headcount | integer | 31 |
| paid_hours | number, optional | 279 |

Pass it with `sca import ... --actual-shifts shifts.csv`.

### Calendar (optional): closed days, promotions, holidays

| column | type | example |
|---|---|---|
| date | YYYY-MM-DD, past or future, one row per date | 2026-03-20 |
| closed | `yes`, `no` or empty | yes |
| event | a name, spelled the same each time | spring promo |

Pass it with `sca import ... --calendar calendar.csv`, or put it in the workspace. `closed = no`
opens a weekday the planner would treat as closed. Any row with an event, or with `closed = no`, also
confirms an unusual volume on that date as real. `sca calendar --country IN --period year_end=12-29:01-03
--month-start` writes the rows for you and never overwrites yours. See [forecast.md](forecast.md).

## 3. Working files

### task_log.csv

| column | type | example |
|---|---|---|
| date | YYYY-MM-DD | 2026-03-02 |
| worker_id | text | W014 |
| activity | text | picking |
| department | text | Furniture |
| sku_class | text | large |
| units | number > 0 | 12 |
| minutes | number > 0 | 31.5 |

### volumes.csv

| column | type | example |
|---|---|---|
| date | YYYY-MM-DD | 2026-03-02 |
| department | text | Home Goods |
| sku_class | text | small |
| inbound_units | integer | 2900 |
| outbound_units | integer | 2950 |

### roster.csv

| column | type | example |
|---|---|---|
| worker_id | text | W014 |
| primary_activity | text | picking |
| skills | `;`-separated activities | picking;packing |
| skill_factor | number, 1.0 = standard pace, 1.2 = 20% slower | 0.95 |
| shift | text (optional) | day |
| home_department | text (optional, needed for `sca size` comparisons and cross-department plans) | Furniture |
| departments | `;`-separated, home first (optional) | Furniture;Bulky |

When `home_department` is present, the daily plan keeps each person in a
department they are trained for and reports moves, overtime and flex hours.
Without it, the plan treats the site as one pool, as in v0.2.

### activities.json

`{"activity": "inbound" | "outbound"}`. Written by the importer; without it
the five default activities are used.

### Files the tools write

`standards.csv`, `forecast.csv`, `plan_summary.csv`, `plan_assignments.csv`,
`plan_workload.csv`, `plan_by_department.csv`, `backtest.csv`,
`backtest_report.md`, `import_report.md`, and from `sca size`:
`core_team.csv`, `cross_training.csv`, `rest_days.csv`,
`core_coverage_by_day.csv`, `workforce_report.md`, `workforce_policy.json`
(the overtime and flex limits the daily plan then uses).
The synthetic generator also writes `hidden_true_standards.csv`; importing
your own data removes it, and grading is skipped.
