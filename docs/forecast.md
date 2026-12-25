# The volume forecast

Average of the same weekday over the last 8 weeks, times the recent level (last 2 weeks against the
window). Simple on purpose. Four rules sit around it:

1. **Closed days get zero.** From `calendar.csv`, or when the site worked on fewer than a quarter of
   the same weekdays in the window. Weeks with no work at all, such as a refit, are not counted.
2. **No orders means zero.** A department and SKU class with no row on an open day counts as zero.
   Leaving those days out overstated groups that only move now and then.
3. **Named events get a factor.** For each past day with that name: units divided by the median of
   the ordinary same weekdays in the 8 weeks before. The median of those is the factor (a
   department's own with 4 or more past days, else the site's). An event with no past is planned as
   an ordinary day, and the plan says so.
4. **Suspect days are left out.** More than 5x, or under a tenth of, the median same weekday within
   8 weeks, for a department and flow. The warning names the day and the numbers.

Only days before the planned day are used.

## Before and after, on real data

One day ahead over the last year of each set (200 days for Rossmann). WAPE = total absolute
miss / total volume, on open days. These are public sales and order counts used as a stand-in for
warehouse volume; no files are included here.

| dataset | 4-week same-weekday average | before | after, no calendar | after, with calendar |
|---|---:|---:|---:|---:|
| Rossmann customers, 40 stores | 11.1% | 11.1% | 11.1% | **8.2%** |
| Walmart M5 units, 10 stores | 9.4% | 9.3% | 9.3% | **8.9%** |
| Store Item sales, 10 stores | 6.5% | 4.1% | 4.1% | no events in the data |
| Product Demand order lines, 4 warehouses | 21.3% | 20.4% | 20.5% | no events in the data |

- **Closed days.** Before, all 1,400 closed days in these sets got a normal plan. After, 280 did
  without a calendar and 47 with one. No open Rossmann day was planned as closed.
- **Warehouse orders did not get more accurate.** The 13% over-forecast fell to 3%, but the average miss
  stayed the same. At the default safety margin, surplus rose from 19% to 27% of the work and
  coverage from 76% to 85% of days.
- **Typing errors.** One department-day multiplied by 10, 200 times on M5: 199 were caught, and
  the next week's forecast moved by 0.7% on average.
- **False alarms.** 8 department-days in a year across 10 Walmart stores and 22 on the warehouse
  order lines. Order quantities are far more uneven: 130. On such data, expect to confirm days by hand.

A calendar only helps if somebody keeps it. Without one, promotions and one-off closures are still missed.
