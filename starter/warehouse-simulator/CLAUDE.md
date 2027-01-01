# Simulated warehouse

We test whether an AI is a better warehouse manager than plain code. The owner knows supply chains and may not be a
programmer: explain choices in plain words, and ask when a question is about how a warehouse works.

## Rules

1. **No company data.** Every layout, volume, speed and rate is made up or public, and the code says so. If the owner
   gives a figure that sounds like it is from their job, ask before using it.
2. **Code makes the numbers, the AI chooses.** `options()` estimates effects in code. No model call inside the simulator.
3. **The future stays hidden.** `state()`, `options()` and error messages never show coming orders, coming breakdowns
   or the seed. Estimates use averages.
4. **Everything random is drawn before anyone decides**, from `Scenario.seed`. Otherwise two managers get different days
   and the comparison means nothing.
5. **Never tune on test days.** `test-001` to `test-030` are played once, when nothing will change any more. Do not run
   them, and do not look at their scores to fix something, unless the owner asks for the final comparison.
6. **The AI manager never plays from a session in this folder.** It could read the code. Use `uv run sim-play-ai`.
7. Do not weaken a check in `contract.py` or `tests/` to make it pass. If a check is wrong, explain why to the owner.
8. Stand-in numbers are not results. Never present them as such.

## Files

| file | what |
|---|---|
| `src/warehouse_sim/toy.py` | the stand-in to replace; read it as an example of the contract |
| `src/warehouse_sim/__init__.py` | the one line that says which simulator is used |
| `src/warehouse_sim/contract.py` | the methods a simulator needs, `sim-check`, and the textbook queue formula `mmc_wait` |
| `src/warehouse_sim/scenarios.py` | the days and their seeds |
| `src/warehouse_sim/tools.py` | the six MCP tools |
| `src/warehouse_sim/managers.py` | runs 1, 2 and 3 |
| `src/warehouse_sim/play_ai.py` | run 4 |
| `src/warehouse_sim/compare.py` | the score table |

After every change: `uv run pytest -q` and `uv run sim-check`. Both must pass before a commit.

## Steps

Do only the step the owner asks for.

**1. Small warehouse, fixed rules.** New file `src/warehouse_sim/warehouse.py`. One floor as a grid, a few racks, a few
robots that drive real distances, one packing queue. Support both `people > 0` and `people = 0` (machines pack). Honour
`other_future_after`, or the "future is hidden" check has nothing to test. SimPy is a good fit but not required.
Done when: `__init__.py` points at it; `sim-check` passes; and a new test runs one queue alone, with random arrivals and
random service times, and lands within 5% of `contract.mmc_wait`.
The fixed rules must be sensible ones, because beating a weak rule proves nothing: try a few robot splits and release
rules on practice days and keep the best.

**2. Our tools on autopilot.** Write the real `options()`: which orders to release, how many robots serve each area, where
people work. `tools.py` and `managers.py` should need little or no change. Play one practice day by hand through the
`supply-chain` MCP tools.
If people work in the warehouse, the labour tools can advise on them: `check_floor_pace` takes `department`, `activity`
and `units_done` each hour and names who to move. That needs a plan for the same departments and activities first
(`floor_setup`, `run_daily_cycle`, `start_shift`), and its answer has to be turned into one of your options. This bridge is not
built yet. Skip it for robots only.
Done when: a day plays through the tools with no manual step, and `sim-compare` runs on practice days.

**3. AI manager.** `uv run sim-play-ai --run try-1 practice-001 practice-002 practice-003`. Show the owner the decisions
(`runs/try-1/*.json`) and the usage (`runs/try-1/ai_usage.jsonl`), then stop. The final comparison plays all 30 test days once as `ai-1`,
and at least five of them again as `ai-2` and `ai-3`, with the same `--model` written down. It starts only when the owner says so.

**4. Trial and error.** Give `learn` in `managers.py` settings worth searching, for example release size and robots per area.
Practice days only. Heavier learning methods only if this stops improving.

**5. Layout.** Managers may move items and racks between days. It costs time and money in `result()["cost"]`, or trial and
error will rebuild the warehouse for free. This needs a run of several days in a row, which the kit does not have yet.

## Reporting

Main score: share of orders out by their cut-off. Beside it: waiting time (unfinished orders count) and cost per completed
order. If the 95% range includes zero, write "no clear difference". A result where the AI loses is a good result.
