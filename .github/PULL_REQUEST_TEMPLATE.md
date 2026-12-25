## What this changes and why

<!-- One or two sentences. Link the issue if there is one. -->

## Type of change

- [ ] New or changed domain pack (labour, replenishment, a new one)
- [ ] Engine change (standards, forecast, planner, backtest)
- [ ] MCP tool or CLI change
- [ ] Bug fix
- [ ] Docs, CI or repo hygiene

## How it was tested

<!-- The exact commands you ran. -->

```bash
pytest
python3 scripts/repo_hygiene.py
```

## Effect on results

<!-- If you changed an engine: the demo backtest before and after
     (over-staffed and short-staffed person-days, or fill rate and days of
     stock for replenishment). Write "none" if results cannot change. -->

## Checklist

- [ ] No real company data: examples and tests use the synthetic generator
- [ ] No data files (.csv, .xlsx, .db) outside `examples/`, nothing over 2 MB, no `.env`
- [ ] Every number a tool returns comes from code, not from a model
- [ ] Offline tests added or updated, and `pytest` passes
- [ ] README or `docs/` updated if commands, tools or results changed
