# The volume forecast

Average of the same weekday over the last 8 weeks, times the recent level (last 2 weeks against the
window). Simple on purpose. Five rules sit around it:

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

5. **Recent swings are followed only where that has helped.** The planner replays the last 8 weeks with
   the 2-week level at strength 0, 25, 50, 75 and 100% and keeps the best. On a growing site recent orders are
   signal. On a steady, uneven one they are mostly noise, and chasing them made the forecast worse.

Only days before the planned day are used.

## Holidays: name them, or they look like noise

```bash
sca calendar                                              # list quiet days nobody has named
sca calendar --country JP --period obon=08-12:08-15 --period year_end=12-29:01-03 --month-start
```

Public holidays share one name, `public_holiday`, because each single holiday comes once a year and one
past day is too little to learn from. `--by-name` keeps the names apart, for a shop that is busy on some
holidays and quiet on others and has years of history. Rows you wrote yourself always win. `sca calendar`
does not guess the country: that is a question for the site.

## Results on real data

One day ahead, on open days. WAPE = total absolute miss / total volume. These are public sales and order
counts used as a stand-in for warehouse volume; no files are included here.

**The warehouse that looked unpredictable.** Product Demand order lines (4 warehouses) missed by about 20%
whatever we tried. The dataset does not say where the site is, but on Japanese public holidays it does about a
quarter of its normal work, and it nearly stops in Obon week and at year end. Settings were chosen on 2014 and
2015. This is 2016, weekdays:

| Product Demand, 2016 | order lines: miss | spare work at the 0.8 margin | days covered | units: miss |
|---|---:|---:|---:|---:|
| before | 20.5% | 27.0% | 85% | 30.8% |
| now, no calendar | 19.0% | 23.0% | 82% | 29.8% |
| now, `--country JP` | 13.5% | 18.1% | 84% | 26.0% |
| now, with Obon, year end and month start as well | **11.5%** | **16.0%** | 83% | **25.7%** |

Order lines drive picking walks, units drive handling. Units stay hard: single orders can be huge, and
nothing in this data announces them.

**Did it hurt anywhere else?** Same change, on data not used to choose it:

| dataset | before | now |
|---|---:|---:|
| Rossmann customers, 24 stores not used before, promo calendar | 8.4% | 8.3% |
| Walmart M5 units, 10 stores, the year before the one we tuned on, event calendar | 9.3% | 9.3% |
| Store Item sales, 6 stores not used before | 4.1% | 4.1% |

- **A calendar has to fit the site.** Adding US public holidays under one name to 3 Walmart stores changed
  nothing (8.0% either way): shops are busy on some holidays and quiet on others.
- **Closed days.** Without a calendar, 280 of 1,400 closed days in these sets still got a plan; with one, 47.
- **Typing errors.** One department-day multiplied by 10, 200 times on M5: 199 were caught.
- **False alarms.** 8 department-days in a year across 10 Walmart stores and 22 on the warehouse
  order lines. Order quantities are far more uneven: 130. On such data, expect to confirm days by hand.

A calendar only helps if somebody keeps it. Without one, promotions and one-off closures are still missed.
