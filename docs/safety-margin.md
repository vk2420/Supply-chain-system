# Safety margin for the labour plan

## The problem

The planner turns a volume forecast into standard hours and then into people.
A forecast is a middle guess: on about half the days the work that arrives is
bigger than forecast. Plan exactly to it and the floor runs short on those
days. On the demo site, planning straight to the forecast cut over-staffing
from 295 to 88 person-days in 28 days, but left the floor short on 15 days,
more than the 12 days the site was short with its own habits.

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
| none | 153.0 | 104.5 | 14 | 59.3% |
| 0.5 | 169.7 | 92.1 | 13 | 61.4% |
| 0.7 | 306.9 | 45.3 | 11 | 78.6% |
| 0.75 | 356.3 | 28.8 | 5 | 85.7% |
| **0.8 (default)** | **414.6** | **20.0** | **5** | **90.0%** |
| 0.85 | 465.8 | 14.0 | 2 | 92.9% |
| 0.9 | 562.8 | 6.0 | 2 | 95.0% |
| 0.95 | 642.7 | 6.0 | 2 | 95.7% |
| shifts the site ran | 323.8 | 78.4 | 14 | 69.3% |

The demo departments swing independently from day to day (a container lands
in Bulky, a promotion runs in Home Goods), so a site-level forecast misses by
more and every step of margin costs real surplus. At 0.7 the plan beats the
shifts the site ran on all three numbers (307 vs 324 surplus person-days, 45
vs 78 short, 11 vs 14 short days). The default 0.8 cuts short person-days to a
quarter and short days from 14 to 5, but pays about 28% more surplus than the
site did. That is why the margin works best with the core team plan
(`sca size`): swings between departments are better met by moving
cross-trained people than by adding a margin everywhere.

Each step up costs more surplus for less shortage, and the price rises fast:
going from 0.85 to 0.9 buys 8 fewer short person-days for 97 more surplus
ones. That curve is the honest answer to "how safe do you want to be?", and it
is a business decision, not a modelling one.

## Why margins per activity cost more than they need to

Each activity gets its own margin, sized as if it had to absorb its own bad
day alone. In practice picking and packing rarely peak on the same day, and a
cross-trained person can move. Sizing a fixed core team with cross-training
(`sca size`, the core-team sizing work in review as PR #1) pools that variation and needs less
margin in total. The per-activity margin is the simple, safe default.

## Settings

`labour_policy.json` in the workspace:

```json
{"target_coverage": 0.8, "lookback_days": 56, "min_days": 14, "one_off_days": []}
```

`target_coverage: null` (or `sca margin set --off`) plans straight to the
forecast. MCP: `safety_margin_tradeoff`, `set_safety_margin`.
