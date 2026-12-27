# The supervisor's hour

The daily plan answers "how many people tomorrow, and where". A supervisor needs a different answer at 11:00: *will we
make the truck, and if not, who do I move now?* That is `sca shift`.

```bash
sca shift demo                                  # a made-up day where picking falls behind; writes supervisor.html
```

With your own data:

```bash
sca shift setup                                 # writes floor_setup.json: put in your shifts, cut-offs and release times
sca plan                                        # as every day
sca shift start --absent W014                   # places people by shift, writes hourly_plan.csv
sca shift check 11:00 --done counts.csv         # who is behind, who to move
sca shift check 11:00 --done counts.csv --accept   # the same, and write down that the moves were made
sca shift move W031 --at 11:20 --to "Furniture/packing" --until 13:00   # a move of your own
sca shift move W040 --at 12:00 --away           # somebody went home
```

Each `start` and `check` rewrites `supervisor.html`, one file with every hour so far. It opens on a phone and needs no internet.

## What it needs

**`floor_setup.json`**, once. Times are your clock; a shift may cross midnight.

| key | meaning |
|---|---|
| `shifts` | start and end per shift name, as in the roster's `shift` column |
| `cutoffs` | name, flow (`inbound` or `outbound`), time, and the `share` of the day's work due by then. Optional `department` |
| `release` | share of the day's work available by each time: orders dropped to the floor, trucks unloaded |
| `step_gap_minutes` | how much earlier each step must finish than the one after it |
| `move_minutes` | time lost when somebody walks over to another job |

**A count each hour**: `department`, `activity`, `units_done` since the day started. `sku_class` makes it fairer, because
units are turned into standard hours. `units_waiting` (released, not done) for the first step lets it notice that more
work arrived than planned. A `time` column lets one file hold several counts. A row it cannot use stops the check.

## How it decides

Every department and activity is run forward in quarter hours. In each one, the work done is the smaller of what the
people there can do and what is waiting for them. Nobody packs what has not been picked, so when picking falls behind,
the check says loading "is waiting for packing" instead of asking for more loaders.

- **Speed today** is work done against what was possible with the people and work that were there. It is pulled toward 100% while there
  is little evidence (8 standard hours count for half), so one slow half hour does not raise an alarm.
- **Late** means more than 2% of the work due, and more than half an hour of it, would miss the cut-off.
- **A move** has to save at least one hour of late work and may not cost any other cut-off more than 0.1 hour. It
  looks at people who are trained for the job, for two hours, four hours or the rest of the shift, and picks the person who
  loses least speed. Nobody is asked twice within two hours.
- **If moves are not enough** it says how many more people the step needs, or that the step before it is the problem.

It changes nothing on its own. A move counts only after `--accept` or `sca shift move`.

## Does it help?

`sca shift test` plays made-up bad days on your plan: volumes, minutes, absence and release times differ from the plan,
speed varies by the hour, and on half the days one step drops to about half speed for a few hours. 120 days on three demo
sites (synthetic seeds 7, 4, 11; test seeds 2 and 3, which were not used to choose the settings), at most 3 moves an hour:

| | outbound units late | moves a day |
|---|---:|---:|
| daily plan, nobody re-placed | 15.1% | 0 |
| people placed by shift at the start | 8.3% | 8 |
| start board, then the simple rule: move from the step furthest ahead to the one furthest behind | 7.6% | 15 |
| start board, then this check | 5.7% | 24 |

Moves a day include the ones made at the start. Two hours before a cut-off, with nobody moved, it announced 503 of
the 522 that were missed, and 142 of its 645 warnings were false alarms.

**Read that honestly.**

- The biggest gain comes before the first hour. The daily plan counts people for the whole day and does not look at
  who works in the evening, when the last trucks leave.
- Moves do not replace missing people. The demo sites have no spare staff, and nearly every one of these days still had a late cut-off.
- It asks for more moves than the simple rule. Set `--max-moves` to what your floor can take.
- The made-up days follow the same kind of flow the check assumes. This shows that the moves make sense, not what a real site would gain.

## Not covered yet

- Work for the earliest cut-off is assumed to be done first, and a department's steps move at the same share of its units.
- Breaks are spread over the shift. A fixed lunch hour for everyone is not modelled.
- Moves are tried one at a time, so a swap that only works as a pair is missed.
- Counts are typed or exported. There is no live link to a WMS.
- Release times are what you write down. They are not learned from history yet.
