# Quick commerce

The third pack is for brand founders who sell through dark stores: Blinkit,
Zepto, Swiggy Instamart and similar apps. It answers five questions from your
own sales history:

1. **Where am I losing sales to stockouts?** This is measured in units, per SKU, dark store and city.
2. **What is my real demand?** Sales on a day the shelf ran empty understate
   it, so the pack estimates what would have sold.
3. **Which store x SKU pairs will lose sales tomorrow?** A short list, the 5% most
   likely, best first, with a refill suggestion.
4. **How much will each store sell tomorrow?** One day ahead, backtested day by day
   on a week it never saw, against a simple manager's rule.
5. **Which SKUs need attention?** Each SKU gets a call (keep, fix availability,
   grow, check promo dependence, fix price) with the numbers behind it. There is
   no cut call: see [why](#why-there-is-no-cut-call).

```bash
sca qcom demo                                   # fictional snack brand, no data needed
sca qcom analyse sales.csv --products products.csv
```

From Claude (MCP): `qcom_demo`, `qcom_analyse`, `qcom_sku`, `qcom_where_lost`.
Every tool returns `receipts`: the source, the series and dates used, and the
formula behind each number.

## Your data

A daily CSV, one row per date, dark store and SKU:

| column | required | meaning |
|---|---|---|
| `date`, `store`, `product`, `units` | yes | aliases accepted: `sku`, `item`, `dark_store`, `location`, `qty`, `quantity` |
| `city`, `category` | no | for roll-ups and pooling |
| `oos_hours` | no | hours out of stock within 16 selling hours; without it lost sales cannot be measured |
| `discount` | no | price paid / list price (0.85 = 15% off) |
| `holiday`, `activity` | no | 0/1 flags for holidays and campaigns |

`products.csv` (optional): `product, price, unit_cost, commission_rate` adds
margin after the platform's commission to the scorecard.

## The agents, in order

```
Data -> Demand recovery -> Availability -> Forecast -> SKU scorecard
                                                          |
                                assistant explains, never computes
```

**Demand recovery.** `in_stock_share` is the part of a normal day's demand that
falls in hours the SKU was on the shelf. It comes from the SKU's own hourly
sales profile on fully stocked days, shrunk toward the pooled profile by
n / (n + 10). On a part-stocked day:

```
full-day demand L = w x sales / in_stock_share + (1 - w) x usual weekday level,  w = min(1, in_stock_share / 0.5)
lost              = (1 - in_stock_share) x L
demand            = sales + lost
```

The "usual level" is a ratio estimate over days at least half observed. It
does not average only the clean days. Clean days are the slow days, because
fast days are the ones that run out, so a clean-day average understates demand.

**Availability.** in-stock rate = 1 − out-of-stock selling hours / (16 × days
listed); stockout days; lost units and lost share, rolled up by SKU, dark store,
city and category.

**Stockout risk list.** For every store x SKU pair:

```
score = P(runs out tomorrow) x mean demand of the last 7 days x (1 - in-stock share of the last 7 days)
```

P comes from the site's own last 28 days: of the pairs that ran out on k of the
previous 7 days, and did or did not run out yesterday, the share that ran out
the next day. The list is the top 5% of listed pairs by score.

**Forecast.** level × weekday factor × discount^exponent × holiday factor. The
weekday factors, discount exponent and holiday factor are pooled by category.
The level is the deseasonalised mean of the last 7, 14 or 28 days, picked on a
validation week before the test week. Fitted on sales it forecasts sales; fitted
on recovered demand it gives what to stock for.

**SKU scorecard.** ABC on demand value (80/15/5), XYZ on the CV of daily demand
(0.5/1.0), units per store-day, in-stock rate, lost share, trend (second half
vs first half), share sold on discount, and margin if `products.csv` is given.
The rules, first match wins:

| call | rule |
|---|---|
| fix price or cut | margin after commission ≤ 0 |
| fix availability | class A or B and ≥ 8% of demand lost |
| grow | class A, in stock ≥ 95% of selling hours, demand up ≥ 10% |
| check promo dependence | ≥ 60% of units sold on discount |
| keep | everything else; the slowest 20% by units per store-day are marked `slowest_20pct`, as information only |

## Results on open data

### FreshRetailNet-50K

[FreshRetailNet-50K](https://arxiv.org/abs/2505.16319) ([data on Hugging
Face](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K), CC BY
4.0) has 50,000 store × SKU series from 898 front warehouses in 18 cities. It
covers 863 fresh SKUs over 90 days plus a 7-day eval week (28 Mar to 2 Jul
2024). It records hourly sales and **hourly stock status**, which is exactly
what dark-store brands lack. The data is not included here. Download
`train.parquet` and `eval.parquet`, then:

```bash
uv pip install "supply-chain-agents[qcom]"      # pyarrow, for parquet
sca qcom analyse train.parquet --eval eval.parquet
```

`sale_amount` in this dataset is a scaled quantity, so units are relative.
The whole run takes about 25 seconds on a laptop.

**Lost sales.** 24.3% of estimated demand was lost to stockouts. SKUs were in
stock in about 80% of selling hours.

**Does the lost-demand estimate hold up?** It can be checked without knowing
true demand. We took 20,000 days that were fully stocked, hid everything after
a random hour between 13:00 and 21:00 as if the shelf had emptied (27% of
units hidden), and asked the pack to recover the day:

| estimate of the day's demand | WAPE | bias |
|---|---:|---:|
| sales as they were (censored) | 26.8% | −26.8% |
| **recovered demand** | **16.4%** | **−0.2%** |

**Stockout risk list, tested day by day on the eval week.** Each day's list
was built from the days before it, then checked against what happened that
day. On any given day about half of all store x SKU pairs run out, so a list
of everything that ran out recently is no help. The old list held 81% of all
pairs, and 54% of them ran out the next day, against 49% for any pair. The new
list is the top 5%:

| list, 5% of pairs (about 2,500 a day) | ran out next day | share of next day's lost units |
|---|---:|---:|
| **risk list** | **73%** | **20%** |
| manager's rule: ran out yesterday, biggest sellers first | 69% | 20% |
| any pair at random | 49% | 5% |

Each pair on the list loses about four times as many units as an average pair.
The list beats the manager's rule on how often it is right, but it catches the
same share of lost units. A careful manager who sorts yesterday's stockouts by
sales would do nearly as well. What the pack adds is the ranking done for every
store every day, the chance per pair, and a refill size.

**Forecast, one day ahead, tested on the eval week (never seen).** Each day was
forecast from the days before it only. That day's planned discount and holiday
flag were known, but its stock level was not:

| forecast | per SKU and store | bias | per store, all SKUs |
|---|---:|---:|---:|
| mean of last 7 days of sales | 34.6% | +0.2% | 13.4% |
| **model fitted on sales** | **32.3%** | −1.1% | **8.6%** |
| recovered demand × last 7 days' in-stock share | 32.7% | +1.9% | 8.9% |

Per store the model cuts the error by a third. Per SKU and store it gains only
2 points, and there is room to do better: an independent check with a standard
boosted-trees model, on the same inputs known in advance and trained only on
days before the test week, reached 30.5%. Our simple model is not the best
possible. Whatever the model, one SKU's next day in one store stays far noisier
than a store total, so plan stock on several days of demand and staff on store
totals. Use recovered demand to decide how much to stock, not to forecast sales.

An earlier draft of this page named a 30.0% "noise floor" (each series' own
average over the test week). That average used each test day in its own
forecast, so it was not a floor; leaving the day out gives 35.0%. The claim is
withdrawn.

An earlier version of this page claimed 32.8% against 36.1%. That forecast had
been given the test day's actual stock level, which nobody knows in advance,
and the claim is withdrawn.

A warning about a tempting shortcut. Scoring only the fully stocked days makes
the recovered-demand forecast look worst. Those days are selected for being
slow, because fast days run out. A planner judged that way learns to under-stock.

**SKU calls (865 SKUs):** keep 370, fix availability 288, check promo
dependence 207.

#### Why there is no cut call

A cut call is only useful if the SKUs it flags stay slow. We tested six
slow-seller rules on two origins, 1 May and 29 May 2024. Each rule saw only
the days before its origin and was judged on the next 28 days
([scripts/qcom_cut_rules.py](../scripts/qcom_cut_rules.py)). The rules looked
at the bottom 20% or 10%, by sales or by recovered demand, over 28 days or all
history, with or without an in-stock filter. Under every rule, 63 to 100% of
the flagged SKUs grew the next month. Across all SKUs, only 49 to 55% grew. At
best 59% of flagged SKUs were still among the slowest fifth a month later.

With three months of history, the slow end of the range is mostly SKUs having
a slow month. The old call told a founder to cut SKUs that were about to
recover, so it is gone. The slowest 20% are still marked so you can look. A
cut decision needs more history (at least two full seasons) and a test of
whether a SKU stays slow, and that can be added once such data is available.

### Synthetic snack brand (`sca qcom demo`)

The demo brand has hidden true demand, so recovery is graded against the truth.
On stockout days, sales miss true demand by 31.1% WAPE and recovered demand by
6.8%. The estimate is still conservative: 33,900 lost units found against 43,500
true. The hour the shelf runs out counts as in stock, so part of that hour's
demand is missed.

## What the open data does not have

These come from your own export, or from the assumption files above:

- rupees, Indian cities and festivals (FreshRetailNet is Chinese, ids only)
- unit cost and platform commission (`products.csv`)
- purchase orders, lead times, MOQ and case packs to platform warehouses
  (next step: reuse the inventory pack's policies on recovered demand)
- the brand → platform warehouse → dark store flow
- ads, search rank and competitor listings
