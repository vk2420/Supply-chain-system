# Cost to serve (experimental)

**Do not act on a single order's cost.** On real parcel charges the error is 28%
per order. Van sharing, losing orders and warehouse wages have only been tested
on made-up data. See the two tests below.

What does each order really cost, and which orders lose money? Businesses
differ in how they work, so the pack asks first and calculates second.

```bash
sca cost demo                              # fictional company, no data needed
sca cost setup                             # answer the questions, saved after each one
sca cost template --out my-site            # example files and a column mapping
sca cost courier charges.csv               # only if a courier charges by weight and distance
sca cost run orders.csv products.csv       # cost your own orders
```

From Claude (MCP): `cost_setup_next`, `cost_setup_answer`, `cost_setup_review`,
`cost_courier_card`, `cost_to_serve`, `cost_demo`, `cost_templates`.

## The setup questions

Nine topics: what you run, where orders go (door, stores or both), how to tell
the two apart, who delivers, whether products need two people or assembly at
home, how the warehouse is paid, your rates, failed deliveries, and what you
want to fix first. An answer switches later questions on or off, so a
store-only user never sees a question about vans.

Code owns the list, the allowed answers and the checks. An assistant may ask in
its own words, but only an answer the code accepts is saved, in
`cost_setup.json`. The same answers always give the same cost.

"Unknown" is allowed for every rate. The cost is then listed as missing and the
total is reported as "at least". `--use-example-rates` fills the gaps with
example rates and names each one.

## How each step is costed

| step | calculation |
|---|---|
| warehouse work | (minutes per unit × units + minutes per door order) × wage ÷ productive share; or the operator's fees |
| packaging | cost per door order |
| storage | pallet space × days in stock × rent per pallet-day |
| money tied up | unit cost × units × yearly holding rate × days ÷ 365 |
| delivery to the door | the van shared over its drops, or the courier's price, or the app's fee |
| delivery to a store | unloading time to that store, the rest of the truck by space, or a price per pallet |
| second person | cost per drop, once, on the products that need it |
| assembly at home | minutes × hourly cost |
| failed deliveries | share that fail × the cost of the extra trip |

With a `route_id` column, vehicles are counted from the file and every one is
shared out in full. Repeat trips are then already among the vehicles paid for,
so they are not added again. Without it, typed averages are used.

A van's day is shared by minutes. Each drop carries its own standing time and
assembly time, twice if the van had to come back (`visits` column). The rest of
the day is driving: half is shared by `distance_km` and half equally, because
the way out and back grows with distance and the hops between drops do not. The
half was chosen on demo seeds that are not in the test below. If distances are
missing the driving is shared equally, and if `van_hours` or `stop_minutes` is
unknown every drop counts the same. The report says which one was used.

### Courier prices

`courier_card.csv` holds a price for each weight and distance band (`max_kg`,
`max_km`, `price`, and `per`: whether one parcel is a `unit` or an `order`).
Type it from the courier's price list, or learn it from past charges:

```bash
sca cost courier charges.csv    # order_id, date, weight_kg, distance_km, charge (+ units)
```

It learns from the older 80% of the days, scores itself on the newest charges,
prints the error next to one flat price, and only then learns from everything.
Courier prices move, so repeat it each month. Heavier or farther than the card
goes, the last price is used and the report warns you.

### Paid time that is not work on an order

`productive_share` is hours worked on orders divided by hours paid. Pass last
month's wages to get it from your own bill:

```bash
sca cost run orders.csv products.csv --wages-bill 48000
```

The engine cannot find this share by itself. It spreads breaks and waiting over
the orders in proportion to their work. It does not explain them.

A door and store mix can come from a destination column (best), a `door_share`
per product, or one split for everything.

Warehouse minutes come from the setup answers, or per product from
`door_minutes` and `store_minutes`, or with `--labour-standards` from the labour
pack's own standards (run `sca standards` first). Those standards have one rate
per department and class, so they do not separate door from store orders.

## Orders that lose money

This needs `revenue` in the order file and `unit_cost` in the product file.
A missing cost can only make an order look better, so a loss is reported as a
loss, and a profit with a cost missing is reported as "not sure".

An order whose result is within 15% of its own cost is "too close to call",
because that is about the usual error. Check those before acting on them.

## Test: a company whose true costs are known

The demo simulates a company minute by minute: three areas, vans that run out of
time, part-full vans combined into mixed routes, failed first visits, and one
truck for eight stores. The engine sees only the files and the setup answers.

Settings were chosen on seeds 1 to 5. The table is seeds 11 to 20, run once
after the code was frozen: 33,880 door orders over 20 days each, with the
productive share learned from the month before.

| check | before this fix | now |
|---|---:|---:|
| average error on a door order (delivery and warehouse work) | 14.3% | 11.3% |
| error of the van share, mixed routes only | 19.5% | 15.8% |
| far drops on mixed routes, charged against true cost | 84% | 93% |
| warehouse wages explained, average (worst month off by) | 84% (22 points) | 100% (7 points) |
| losing orders reported as earning | 1,052 of 5,670 (19%) | 132 of 5,670 (2%) |

**The last row is partly a new label, not better detection.** Orders near zero
are now called "too close to call" instead of earning or losing. An independent
run on ten more seeds (21 to 30) shows both views:

| losing orders, seeds 21 to 30 | found | of those called losing, really losing | missed |
|---|---:|---:|---:|
| without the label | 89% | 87% | 11% |
| with the label | 70% called losing, 28% too close to call | 97% | 2% |
| one flat cost, without the label | 78% | 57% | 22% |

So the fair figure for how many losing orders the engine misses is 11%.

Without `distance_km` and `visits` in the order file, far drops on mixed routes
stay at 84% and the error is 14.5%, so those two columns are what fixes it.

## Test: real parcel charges

The courier card was learned from orders up to April 2018 in the public
[Olist dataset](https://huggingface.co/datasets/aviahYadler/Olist_Ecommerce_Dataset)
(files not included), and then used once, through the engine, on the 26,069
orders of May to August 2018:

| method | error per order | money explained |
|---|---:|---:|
| courier card by weight and distance | 27.7% | 86.5% |
| one flat price (all the engine had before) | 50.4% | 92.8% |

Error is the total absolute miss divided by the total charged. The card explained
only 87% of the money because prices rose in 2018 and it was not learned again
during the four months. **Learn the card again every month.**

An independent run, with the card learned on orders before April 2018 and scored
on the orders after, gave 27.3% for this card, 31.8% for a table by weight and
route, and 50.4% for one flat price. On earlier months, a larger model that also knew the size,
price and states of each parcel still missed by about 23%, so weight and distance
get most of what this data can give.

Olist records what the customer was charged, not what delivery cost the seller.

## What it does not do well

- **Single orders are estimates**, 11% off on made-up data and 28% off on real
  parcel charges. Trust averages by product and area first.
- **Van and truck sharing is tested on made-up data only.** The demo follows the
  same kind of rules as the engine, so real data will be harder. A real test
  needs route sheets with stop times. No public dataset we found has them
  together with costs.
- **Far drops on mixed routes are still about 7% undercharged.** Distance from
  the warehouse is not the road driven. Closing the rest needs the real route.
- **The wage result depends on a steady business.** The share comes from the
  month before, and a month with unusual waiting will be off (up to 10 points in
  the demo, on seeds 21 to 30).
- **100% of the vehicle bill is explained by construction**, because counted
  vehicles are shared out in full. It proves nothing is lost or counted twice.
  It does not prove that each order got the right share.
- **Store costs leave out the shop's rent and staff.** They do not show that
  stores are cheaper overall.
- **No route planning and no delivery-frequency trade-off yet.** "10% better"
  figures are simple arithmetic on the same orders, not a plan.
