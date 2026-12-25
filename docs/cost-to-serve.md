# Cost to serve (experimental)

**Do not act on a single order's cost.** The method is not proven on real
delivery costs, and on real parcel charges it was about 50% off per order. See
the two tests below.

What does each order really cost, and which orders lose money? Businesses
differ in how they work, so the pack asks first and calculates second.

```bash
sca cost demo                              # fictional company, no data needed
sca cost setup                             # answer the questions, saved after each one
sca cost template --out my-site            # example files and a column mapping
sca cost run orders.csv products.csv       # cost your own orders
```

From Claude (MCP): `cost_setup_next`, `cost_setup_answer`, `cost_setup_review`,
`cost_to_serve`, `cost_demo`, `cost_templates`.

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
| warehouse work | minutes per unit × units × wage, plus minutes per door order; or the operator's fees |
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

Drops on a route count the same, unless products are assembled at home: then a
drop counts as a normal drop plus its assembly time.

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

## Test: a company whose true costs are known

The demo simulates 30 days minute by minute: about 5,200 orders, three areas, vans that
run out of time, and one truck for eight stores. The engine sees only the files
and the setup answers. The comparison is one flat cost per door order, set to
the true average, which is the best a flat cost can do.

| check, 5 random seeds | this engine | one flat cost |
|---|---:|---:|
| average error on a door order (delivery and warehouse work) | 14 to 15% | 52 to 53% |
| really losing door orders that were found (seed 5) | 426 of 560 | 346 of 560 |
| door orders flagged as losing (seed 5) | 522 | 1,143 |

Counting assembly time in the van's share matters: with every drop counted
equally, the error on seed 5 was 34%.

## Test: real parcel freight charges

On 32,156 test orders from the public
[Olist dataset](https://huggingface.co/datasets/aviahYadler/Olist_Ecommerce_Dataset)
(files not included), delivery cost was compared with the freight charged per order:

| method | error per order |
|---|---:|
| this engine | about 50% |
| a price table by weight and route | 32% |

Error is the total absolute miss divided by the total charged. The pack has one
courier price per parcel, with no weight or distance, so a table that has both
does better. Read this as not proven rather than wrong: Olist records what the
customer was charged, not what delivery cost. The rest of the engine (warehouse
work, storage, van and truck sharing) has no real-data test at all.

## What it does not do well

- **Courier prices ignore weight and distance.** See the Olist test.
- **Van and truck sharing is tested on made-up data only.** The demo company
  follows the same kind of rules as the engine, so real data will be harder.
- **Single orders are estimates.** At about 15% error, one in four losing orders
  is missed on seed 5. Trust averages by product and area before single orders.
- **It explains about 84% of the demo's warehouse wages.** The rest is paid time
  that is not work on an order. Pass `--warehouse-bill` to see your own gap, and
  put breaks and waiting in the hourly rate to close it.
- **100% of the vehicle bill is explained by construction**, because counted
  vehicles are shared out in full. It proves nothing is lost or counted twice.
  It does not prove that each order got the right share.
- **Areas are easy in the demo**, because each van serves one area. On a route
  that mixes near and far drops, far ones are undercharged.
- **Store costs leave out the shop's rent and staff.** They do not show that
  stores are cheaper overall.
- **No route planning and no delivery-frequency trade-off yet.** "10% better"
  figures are simple arithmetic on the same orders, not a plan.
