# Quick commerce

The third pack is for brand founders who sell through dark stores: Blinkit,
Zepto, Swiggy Instamart and similar apps. It answers four questions from your
own sales history:

1. **Where am I losing sales to stockouts?** This is measured in units, per SKU, dark store and city.
2. **What is my real demand?** Sales on a day the shelf ran empty understate
   it, so the pack estimates what would have sold.
3. **How much will each store sell next week?** Every series gets a forecast, backtested on a week it never saw.
4. **Which SKUs earn their place?** Each SKU gets a call (keep, fix availability, cut or review,
   grow, check promo dependence, fix price) with the numbers behind it.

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

**Forecast.** level × weekday factor × discount^exponent × holiday factor. The
weekday factors, discount exponent and holiday factor are pooled by category.
The level is the deseasonalised mean of recovered demand over the last 7, 14 or
28 days, picked on a validation week before the test week.

**SKU scorecard.** ABC on demand value (80/15/5), XYZ on the CV of daily demand
(0.5/1.0), units per store-day, in-stock rate, lost share, trend (second half
vs first half), share sold on discount, and margin if `products.csv` is given.
The rules, first match wins:

| call | rule |
|---|---|
| fix price or cut | margin after commission ≤ 0 |
| fix availability | class A or B and ≥ 8% of demand lost |
| cut or review | class C, bottom 20% on units per store-day, not growing |
| grow | class A, in stock ≥ 95% of selling hours, demand up ≥ 10% |
| check promo dependence | ≥ 60% of units sold on discount |
| keep | everything else |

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

**Forecast, tested on the eval week (never seen).** Demand cannot be scored
against sales on days the shelf ran empty, so the main score compares expected
sales with actual sales on all 350,000 listed series-days. Expected sales are
the demand forecast × the in-stock share seen that day.

| forecast | WAPE | bias |
|---|---:|---:|
| mean of last 7 days of sales | 36.1% | +0.3% |
| model fitted on sales | 33.7% | −1.8% |
| **model fitted on recovered demand** | **32.8%** | +2.9% |

This table flatters the pack: the in-stock share of the test day is not known in advance, and
the baseline was not given it. Forecasting one day ahead with only what was known the day
before (stock share = the last 7 days' average):

| forecast, one day ahead | per SKU and store | per store, all SKUs |
|---|---:|---:|
| mean of last 7 days of sales | 34.6% | 13.4% |
| model fitted on sales | 32.3% | 8.6% |
| model fitted on recovered demand | 32.7% | 8.9% |

So the gain is small per SKU and useful per store, and recovering lost demand does not improve
the sales forecast itself. Its use is in deciding how much to stock.

A warning about a tempting shortcut. Scoring only the 206,562 fully stocked
days makes the recovered-demand forecast look worst (34.0%, bias +16%). Those
days are selected for being slow, because fast days run out. A planner judged
that way learns to under-stock.

**SKU calls (865 SKUs):** keep 317, fix availability 288, check promo
dependence 179, cut or review 81.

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
