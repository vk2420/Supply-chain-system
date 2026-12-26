# Guardrails

What stops a wrong number reaching a supervisor, and what does not.

| risk | what happens | enforced by |
|---|---|---|
| Too few people for the work | the plan reports the shortfall in hours instead of squeezing the headcount | code, tested |
| A day of volume more than 5x, or under a tenth of, the usual for that weekday | it is named in the warnings and left out of the forecast until `calendar.csv` confirms it | code, tested; smaller errors pass, and a site with very uneven orders gets false alarms |
| Holidays nobody told the planner about | 5 or more quiet days with no name in the last year give a warning that points to `sca calendar` | code, tested; it cannot know why a day was quiet |
| Weekday the site never works | nobody is planned, and the plan says why | code, tested; one-off closures need `calendar.csv` |
| Unreadable or unmapped task export | the import is refused and earlier data is kept | code, tested |
| Stock missing, blank, negative or listed twice | no order for that item; it is named in the warnings | code, tested |
| Absent worker id that matches nobody | warning; nobody is taken off the plan | code, tested |
| Assistant quotes a number no tool returned | `check_answer` lists it as unsupported | code, tested, **but the assistant has to call it** |
| Assistant gives one item's number to another | `check_answer` lists it as misplaced when the clause names the item | same |

## How `check_answer` works

The MCP server keeps the results of its last 50 tool calls in memory. `check_answer` pulls every number, date and
id out of a draft and looks each one up, with no language model involved. Rounding for display passes (260.4 as
260). Sums and differences the assistant worked out itself do not: a tool has to return them.

On the demo brief we planted 900 wrong numbers, each 1 to 20 off the true one (26 Dec 2026):

| planted error | caught |
|---|---:|
| wrong headcount, activity named | 237 of 300 |
| wrong order quantity, SKU named | 299 of 300 |
| wrong total headcount, nothing named | 281 of 300 |

The misses are wrong numbers that also appear elsewhere in the same row or results.

## What it cannot do

- An MCP server cannot make a client call a tool. The server instructions ask for the check; they do not force it.
- It checks values, not words. "Stock is comfortable" passes.
- A wrong number passes if a tool returned the same value and the clause names no known item.
- No live model is tested in CI. The tests run fixed right and wrong answers through the check. An evaluation of
  how often a real assistant calls it, and obeys it, is still to be built.
- The same data gives the same staffing plan on every run (tested, also on a busy computer), but a different version
  of the solver library may pick another plan that is equally good. On hard days the solver stops at a fixed amount of
  work with a good plan, not a proven best one.
