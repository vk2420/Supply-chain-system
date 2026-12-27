# Safety margin for the labour plan

## The problem

The planner turns a volume forecast into standard hours and then into people.
A forecast is a middle guess: on about half the days the work that arrives is
bigger than forecast. Plan exactly to it and the floor runs short on those
days. On the demo site, planning straight to the forecast cut over-staffing
from 324 to 131 person-days in 28 days, but left the floor short on 15 days,
more than the 14 days the site was short with its own habits.

## The method (safety stock, for people)

1. **Measure the misses.** For every recent day, forecast it using only the
   days before it (walk-forward), then compare the standard hours the work
   really needed with the hours the forecast promised, per activity. The ratio
   is that day's miss: 1.10 means 10% more work than planned.
2. **Pick a quantile.** `target_coverage` is the share of activity-days the
   plan should cover. With 0.8 the uplift is the miss that 80% of the last 56
   days stayed under.
3. **Lift and roster.** Forecast hours × uplift go to the CP-SAT assignment.
   The plan shows forecast hours, the uplift and the planned hours side by
   side, so the margin is never hidden.

Work you pass with `--known` is certain, so it does not get this margin. It gets a smaller one, learned from how
far logged time was from the standards on days when the volume was given (none if the task log is only a sample).

Activities with fewer than 14 days of misses borrow the pooled misses of all
activities. Days listed in `one_off_days` (a storm, a system outage, a
one-time customer push) are left out, so one freak day does not inflate the
margin for the next two months.

## Choosing the number

If you know what a short person-day costs you (missed cut-off, overtime
premium, agency rate) and what a surplus person-day costs (wages for idle
time), the best target is the newsvendor critical ratio:

    target_coverage = short_cost / (short_cost + over_cost)

A short day that costs 3× a surplus one gives 0.75. `sca margin set
--short-cost 3 --over-cost 1` does this for you.

Then check it on your own history:

```bash
sca backtest --sweep
```

Demo site, 28 days (2026-04-07 to 2026-05-04):

| target coverage | over-staffed (person-days) | short-staffed (person-days) | days short | activity-days covered |
|---|---:|---:|---:|---:|
| none | 131.0 | 122.5 | 15 | 55.7% |
| 0.5 | 185.5 | 81.8 | 11 | 65.7% |
| 0.7 | 300.1 | 37.4 | 9 | 81.4% |
| 0.75 | 347.6 | 28.1 | 5 | 85.7% |
| **0.8 (default)** | **395.1** | **17.5** | **4** | **89.3%** |
| 0.85 | 475.9 | 12.1 | 3 | 94.3% |
| 0.9 | 566.9 | 6.1 | 2 | 94.3% |
| 0.95 | 635.7 | 3.1 | 1 | 96.4% |
| shifts the site ran | 323.8 | 78.4 | 14 | 69.3% |

The demo departments swing independently from day to day (a container lands
in Bulky, a promotion runs in Home Goods), so a site-level forecast misses by
more and every step of margin costs real surplus. At 0.7 the plan beats the
shifts the site ran on all three numbers (300 vs 324 surplus person-days, 37
vs 78 short, 9 vs 14 short days). The default 0.8 cuts short person-days to
under a quarter and short days from 14 to 4, but pays about 22% more surplus than the
site did. That is why the margin works best with the core team plan
(`sca size`): swings between departments are better met by moving
cross-trained people than by adding a margin everywhere.

Each step up costs more surplus for less shortage, and the price rises fast:
going from 0.85 to 0.9 buys 6 fewer short person-days for 91 more surplus
ones. That curve is the honest answer to "how safe do you want to be?", and it
is a business decision, not a modelling one.

## Too much surplus? Fix the forecast first

The margin is as big as the forecast's own misses, so spare people are mostly a forecast problem. On the
Product Demand order lines the default margin left 27% spare work. Naming the site's holidays brought that
to 16% with nearly the same share of days covered. Changing the margin rule itself (a longer memory,
leaving out small days, weighting by volume) only moved along the same trade-off: less surplus, more short
days. So the rule stayed as it was. See [forecast.md](forecast.md).

## Why margins per activity cost more than they need to

Each activity gets its own margin, sized as if it had to absorb its own bad
day alone. In practice picking and packing rarely peak on the same day, and a
cross-trained person can move. Sizing a fixed core team with cross-training
(`sca size`) pools that variation and needs less
margin in total. The per-activity margin is the simple, safe default.

## Settings

`labour_policy.json` in the workspace:

```json
{"target_coverage": 0.8, "lookback_days": 56, "min_days": 14, "one_off_days": []}
```

`target_coverage: null` (or `sca margin set --off`) plans straight to the
forecast. MCP: `safety_margin_tradeoff`, `set_safety_margin`.
