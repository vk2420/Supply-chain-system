# Inventory replenishment

The second pack. It answers *"when do I reorder each SKU, and how much?"* and,
before you trust it, *"would that actually have worked on my own sales?"*

```bash
sca inventory backtest sales.csv                 # train on one year, test on the next
sca inventory plan sales.csv --stock stock.csv   # min / max per SKU today + order proposal
```

From Claude (MCP): `backtest_replenishment`, `plan_replenishment`, `single_sku_policy`.

## The policies

| name | rule | when it is used |
|---|---|---|
| `cover` | min = (L + 7) days of average sales, max = (L + 21) days | the common rule of thumb; the baseline to beat |
| `sQ` | continuous review: when position <= s, order a fixed Q (EOQ) | steady items, fixed case or pallet quantities |
| `minmax` | (s, S): when position <= s, order up to S = s + EOQ | the classic min-max |
| `RS` | periodic review: every R days order up to S | fixed delivery days, many SKUs per supplier |
| `minmax_emp`, `RS_emp` | same rules, levels from the real distribution of past demand, no bell curve | skewed, lumpy demand |
| `auto` | per segment (demand class x ABC), the tuned policy that was cheapest on the training year | the default |

"Position" is on hand + on order − backorders. Orders are rounded up to the pack
size and at least the MOQ.

## The maths

Notation: d = demand per day, L = lead time, R = review period, W = protection
interval (L for continuous review, R + L for periodic), K = cost per order,
c = unit cost, h = holding rate per year, β = fill-rate target.

**Order quantity (EOQ).** Q* = √(2·D·K / (h·c)) with D = 365·d. Minimises
ordering cost D·K/Q plus cycle-stock holding cost h·c·Q/2.

**Uncertainty over the protection interval.** With uncertain lead times,
σ_W = √(W·σ_d² + d²·σ_L²). In the backtest and the plan, σ_W is not taken from
the √W shortcut: it is *measured directly* as the root mean square error of past
W-day forecasts (actual demand over W days minus W × the level known at the
start). Lagging forecasts, trend and autocorrelation all show up in that number.

**Safety stock from a fill-rate target.** The fill rate is the share of units
served from stock. The expected shortage per cycle allowed by β is
ESC = (1 − β)·Q with backorders, or (1 − β)/β·Q with lost sales. The safety
factor k solves σ_W·G(k) = ESC, where G(k) = φ(k) − k·(1 − Φ(k)) is the
standard normal loss function (solved by bisection). Safety stock = k·σ_W,
reorder point s = d·W + k·σ_W. A cycle-service-level target would instead use
k = Φ⁻¹(α); the fill rate is what customers feel, so it is the default.

**Undershoot.** With daily demand, position is usually already below s when the
order goes in. Renewal theory gives the expected undershoot E[U] ≈ E[D²] / (2·E[D])
for daily demand D; it is added to s for continuous-review policies. On the
retail dataset this alone moved min-max from 90% to 94% fill at the same target.

**Empirical (distribution-free) levels.** Take every W-day window in the last
year, bring it to today's level, and find the smallest S with
mean((D_W − S)⁺) <= ESC. No normal assumption, so a long right tail gets stock
where it really is.

**Forecast level.** Moving average of the last 28 days for smooth and erratic
items; Croston with the Syntetos-Boylan correction (SBA) for intermittent and
lumpy items: rate = (1 − α/2)·z/p, z = smoothed non-zero size, p = smoothed
interval between demands.

**Segments.** Demand class by Syntetos-Boylan-Croston: ADI (average days between
demands) cut at 1.32, CV² of non-zero sizes cut at 0.49, giving smooth, erratic,
intermittent and lumpy. ABC by share of yearly value (80 / 15 / 5 %), XYZ by
coefficient of variation (0.5 / 1.0).

**Newsvendor.** `critical_ratio(Cu, Co) = Cu / (Cu + Co)` gives the service level
that balances what a lost sale costs against what a leftover unit costs.

## Training, then testing on a year the model never saw

Formulas rest on assumptions (normal errors, one order outstanding, no
selection effect when the reorder point is crossed). Instead of trusting them,
`sca inventory backtest`:

1. **Training year.** Replays each policy on the year before the test year and,
   per segment, finds by bisection the shift b (in units of σ_W) that makes the
   segment hit the fill-rate target there. Series are independent, so all
   segments are bisected in the same replay. Then it picks, per segment, the
   tuned policy with the lowest total cost.
2. **Test year.** Replays the rule of thumb, every policy straight from the
   formulas, every policy tuned, and `auto`, on the last year. Parameters are
   re-estimated every 28 days from data before that day only.

Metrics: fill rate, share of series meeting the target, stockout days,
average stock in days of demand, orders per series per year, and cost
(holding + ordering + shortage).

## Results on two public Kaggle datasets

No data is shipped with this repository. Download the files from Kaggle and
point the command at them.

Assumptions for both: lead time 7 days, review every 7 days, unit cost 10,
order cost 20, holding 25% a year, shortage cost 3 a unit.

### 1. Retail store sales (smooth)

[Store Item Demand Forecasting Challenge](https://www.kaggle.com/competitions/demand-forecasting-kernels-only/data)
`train.csv`: 50 items × 10 stores, daily, 2013 to 2017 (913,000 rows).
Lost sales. Trained on Nov 2015 to Nov 2016, tested on 2017.

```bash
sca inventory backtest train.csv
```

| policy | fill rate | stockout days | avg stock (days) | orders / SKU / yr |
|---|---:|---:|---:|---:|
| rule of thumb (cover) | 100.0% | 0.0% | 13.3 | 25.1 |
| min-max, formulas only | 93.7% | 8.9% | 4.6 | 31.5 |
| (R,S), formulas only | 95.9% | 6.2% | 3.9 | 53.0 |
| **auto (tuned on 2016)** | **95.0%** | 7.5% | **4.7** | 32.2 |

Does it hit the target it was given, on a year it never saw?

| target | achieved in 2017 | avg stock (days) |
|---:|---:|---:|
| 95.0% | 95.0% | 4.7 |
| 98.0% | 98.1% | 5.2 |
| 99.0% | 99.1% | 5.5 |
| 99.5% | 99.6% | 5.8 |

The rule of thumb above is untuned, so its 13.3 days is not a fair yardstick. A days-of-cover
rule whose cover days and order size are tuned on the same training year is:

| target | tuned days-of-cover rule | auto | total cost |
|---:|---|---|---:|
| 95.0% | 95.1% fill, 6.9 days | 95.0% fill, 4.7 days | −2% |
| 99.5% | 99.5% fill, 8.2 days | 99.6% fill, 5.8 days | −11% |

Note that at 95% both cost more than the untuned rule (auto by 84%), because these costs make
a lost sale expensive. Pick the target from your costs, not from the default.

Continuous-review formulas alone fall about 1.3 points short (the reorder point
tends to be crossed when demand is running hot); tuning on the previous year
closes that gap. With these costs a lost sale (3) is worth far more than a
day of holding, so the cost-optimal target here is above 99%, and at 99.5%
the planner costs 27% less than the untuned rule of thumb in total.

### 2. Warehouse orders (intermittent and lumpy)

[Forecasts for Product Demand](https://www.kaggle.com/datasets/felixzhao/productdemandforecasting)
`Historical Product Demand.csv`: about 1M order lines for 2,160 products in 4
warehouses, 2,849 product-warehouse series (returns in brackets are dropped and reported). Every series is
intermittent or lumpy. Backorders. 2012 to 2016 used; trained on Nov 2014 to
Nov 2015, tested on 2016.

```bash
sca inventory backtest "Historical Product Demand.csv" --start 2012-01-01 --end 2016-12-31
```

| policy | fill rate | stockout days | avg stock (days) | total cost vs untuned rule of thumb |
|---|---:|---:|---:|---:|
| rule of thumb (cover), untuned | 87.9% | 2.4% | 16.2 | — |
| days-of-cover rule, tuned on 2015 | 96.3% | 0.9% | 35.9 | −25% |
| min-max, formulas only | 95.0% | 0.8% | 22.9 | −35% |
| **auto (tuned on 2015)** | **96.7%** | 0.2% | 30.9 | −34% |

The fair comparison is with the tuned rule: auto costs **13% less** at about the same fill
rate. Most of the 34% comes from tuning at all, not from the choice of policy.

By ABC class, the rule of thumb serves A items 90.7%, B 81.1% and C only 67.1%;
auto serves 96.8%, 97.1% and 94.9%. The share of SKUs that individually reach
95% goes from 9.5% to 80.5%. Lumpy demand needs more stock to be served well:
that is the honest price of it, and the backtest shows it before you commit.

Higher targets: 98% gives 98.5% at 43.6 days, 99% gives 99.4% at 52.5 days.

## Your own data

A generic CSV needs `date`, `item`, `qty`, and optionally `location` and
`unit_cost`. Other headers: pass `--mapping mapping.json` with
`{"columns": {"date": "Order Date", "item": "SKU", "location": "DC", "qty": "Units"}}`.
For an order proposal, `--stock stock.csv` with `item, location, on_hand, on_order`.
Items with missing, blank, negative or duplicate stock get no order and are listed as warnings. If your export
leaves out items with no stock, add `--missing-stock-is-zero`.

Outputs in the workspace (`~/.supply-chain-agents` or `SCA_HOME`):
`inventory_backtest.md`, `inventory_backtest_series.csv`,
`replenishment_params.csv`, `order_proposal.csv`.

You need at least about 2.3 years of daily history for the full train-then-test
backtest (half a year of warm-up history, a training year, a test year). With
less, use `--test-days 180`; `plan` falls back to untuned formulas and says so.

## Limits

- Lead times are assumed, not read from the data (neither Kaggle file has them).
  Use `--lead-time` and `--lead-time-sd`.
- One location at a time, no multi-echelon (DC feeding stores) yet.
- Costs are the same for every SKU unless the file has `unit_cost`.
- Lost sales are only observed as sales; the simulator replays recorded sales,
  so demand that was already lost in the history is not visible.
