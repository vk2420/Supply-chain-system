# Supply Chain Agents

An open source, install-once labour planner for warehouses, built as a small
team of agents. Plug it into Claude (or any MCP client) and ask:
*"How many people do I need tomorrow, and where?"*

The rule that holds it together: **an agent can explain a headcount, challenge
it or escalate it. It never makes one up.** Every number comes from a
deterministic engine you can read and test.

> Status: early (v0.1). Runs end to end on a synthetic warehouse. Bring your
> own CSV exports to try it on real operations. No company data is included
> in this repository.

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
| receiving |     113.55 |         16.7 |        16 |         0.0 |             1 |
| putaway   |     202.31 |        29.75 |        29 |         0.0 |             7 |
| picking   |     260.41 |         38.3 |        37 |         0.0 |            12 |
| packing   |     160.68 |        23.63 |        22 |         0.0 |             2 |
| loading   |      94.24 |        13.86 |        14 |         0.0 |             0 |
```

(Headcount can sit just under required FTE because faster workers carry more
than one FTE of standard hours.)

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
- "W004 and W017 called in sick. Re-plan."
- "Furniture volume is 20% above forecast. What changes?"
- "It's 4 hours into the shift and picking has done 90 standard hours. Are we on pace?"

### Tools

| tool | agent | what it does |
|---|---|---|
| `generate_demo_warehouse` | | synthetic DC-01 data with hidden true standards |
| `check_data` | Data | checks input files, flags missing columns and bad rows |
| `estimate_standards` | Standards | minutes per unit by activity, department, SKU class (partial pooling) |
| `forecast_volume` | Volume | units in and out for a date, with a 21-day backtest |
| `plan_day` | Planning | workload hours and worker assignments (OR-Tools CP-SAT) |
| `check_floor_pace` | Floor | hourly pace vs plan, suggested moves between activities |
| `replan_exception` | Exceptions | re-plans for absences or volume surprises, shows the change |
| `run_daily_cycle` | Coordinator | runs the whole cycle and returns a markdown report |

## How it works

```
                 Coordinator (runs the cycle, writes the report)
     ┌──────────┬──────────┬──────────┬──────────┬────────────┐
   Data     Standards    Volume    Planning    Floor     Exceptions
     │          │          │          │          │            │
  checks    pooled      day-of-   CP-SAT     pace vs     re-plan with
  inputs    min/unit    week ×    assignment straight-   absences or
            estimates   level     to skills  line plan   volume change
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
- **Synthetic truth**: the generator writes `hidden_true_standards.csv`, so you
  can grade the standards engine. On the demo it lands within about 3%.

More detail in [docs/architecture.md](docs/architecture.md).

## Use your own data

Put three CSV files in `~/.supply-chain-agents/` (or set `SCA_HOME`), then run
`sca plan`. Formats are in [docs/data-format.md](docs/data-format.md):

- `task_log.csv`: one row per scanned task (activity, department, SKU class, units, minutes)
- `volumes.csv`: daily inbound and outbound units by department and SKU class
- `roster.csv`: workers, their trained activities and a speed factor

Everything runs locally on your laptop. Nothing is sent anywhere unless your
MCP client sends tool output to its own model.

## Commands

```
sca demo                  generate DC-01 and plan the next day
sca generate --days 180   generate synthetic data only
sca plan [--date D] [--absent W001 W002] [--json]
sca standards             estimate and print standards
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
- [ ] Shift-level and hourly plans (arrival curves, cut-off times)
- [ ] Learning-curve and fatigue factors in the standards
- [ ] Better forecast models, only where they beat the baseline
- [ ] Connectors for common WMS exports
- [ ] Evaluation set of planner questions for the assistant

Ideas and pull requests welcome. Please never commit real company data;
use the synthetic generator for examples and tests.

## License

MIT
