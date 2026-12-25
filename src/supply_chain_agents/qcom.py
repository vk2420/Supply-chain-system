"""Quick commerce agents: the maths, nothing else.

Four engines, run in a fixed order with named outputs (a sequential pipeline):

1. ``recover_demand``   sales hide demand when the shelf was empty. Lost demand
                        = (1 - in_stock_share) x the full-day demand estimate.
2. ``availability``     in-stock rate, stockout days and lost units per SKU,
                        dark store and city.
3. ``fit_forecast`` / ``predict``   per series: deseasonalised level x day of
                        week x discount effect x holiday effect, all pooled by
                        category so thin series borrow strength.
4. ``sku_scorecard``    a keep / fix / cut / grow call per SKU with the numbers
                        that led to it.

Every function is deterministic. An assistant on top may explain these numbers
but never produce one.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import replenishment as rp
from .qcom_data import Panel

CLEAN = 0.98          # in_stock_share at or above this counts as a full day in stock
SELLING_HOURS_PER_DAY = 16


# ------------------------------------------------------------- 1. demand recovery
def _dow_factors(y: np.ndarray, ok: np.ndarray, dates: pd.DatetimeIndex, group: np.ndarray) -> np.ndarray:
    """(series, 7) day-of-week factors, pooled within each group (category)."""
    dow = dates.day_of_week.to_numpy()
    mean = np.nanmean(np.where(ok, y, np.nan), axis=1, keepdims=True)
    ratio = np.where(ok & (mean > 0), y / np.where(mean > 0, mean, 1), np.nan)
    out = np.ones((len(y), 7))
    for g in np.unique(group):
        rows = group == g
        f = np.array([np.nanmean(ratio[rows][:, dow == d]) if (dow == d).any() else 1.0 for d in range(7)])
        f = np.where(np.isfinite(f) & (f > 0), f, 1.0)
        out[rows] = f / f.mean()
    return out


def recover_demand(p: Panel) -> np.ndarray:
    """Estimated true demand (series, days): sales plus demand lost in out-of-stock hours.

    The full-day demand L on a part-stocked day blends two estimates. The first is the ratio
    sales / in_stock_share, which is unbiased when the hourly profile is right but
    noisy when little of the day was observed. The second is ref, the series' usual
    level for that weekday. The weight on the ratio is w = min(1, share / 0.5).
    lost = (1 - share) x L, and demand = sales + lost.
    ref is itself a ratio estimate over days at least half observed, not over clean
    days only: clean days are the slow days (fast days are the ones that run out),
    so a clean-day average understates demand.
    """
    y, share = p.sales, p.in_stock_share
    listed = ~np.isnan(y)
    s = np.clip(np.nan_to_num(share, nan=1.0), 0, 1)
    sales = np.nan_to_num(y)
    seen = listed & (s >= 0.5)
    ratio = np.where(seen, sales / np.maximum(s, 0.5), np.nan)
    group = p.keys["category"].to_numpy()
    f = _dow_factors(np.nan_to_num(ratio), seen, p.dates, group)
    fd = f[:, p.dates.day_of_week.to_numpy()]
    base = np.nanmean(np.where(seen, ratio / fd, np.nan), axis=1)
    fallback = np.nanmean(np.where(listed, sales / np.maximum(s, 0.2) / fd, np.nan), axis=1)
    base = np.nan_to_num(np.where(np.isfinite(base), base, fallback))
    ref = base[:, None] * fd
    w = np.clip(s / 0.5, 0, 1)
    full_day = w * sales / np.maximum(s, 1e-6) + (1 - w) * ref
    full_day = np.maximum(full_day, sales)
    demand = np.where(s >= CLEAN, sales, sales + (1 - s) * full_day)
    return np.where(listed, demand, np.nan)


def masking_test(p: Panel, seed: int = 0) -> dict:
    """Hide the evening of fully stocked days, recover, and compare with what really sold.

    Uses the clean hourly days the loader kept (FreshRetailNet). For each, a
    stockout starts at a random hour between 13:00 and 21:00; sales after it are
    removed and the in-stock share is cut to the hours before it.
    """
    c = p.extras.get("clean_hours")
    if not c or len(c["series"]) == 0:
        return {}
    rng = np.random.default_rng(seed)
    cut = rng.integers(13, 22, len(c["series"]))
    hrs = np.arange(24)[None, :]
    before = hrs < cut[:, None]
    truth = c["hourly"].sum(1)
    censored = (c["hourly"] * before).sum(1)
    share = (c["profile"] * before).sum(1)
    q = Panel(p.keys, p.dates, p.sales.copy(), p.in_stock_share.copy(), p.oos_selling_hours,
              p.discount, p.holiday, p.activity, p.hourly, p.source)
    q.sales[c["series"], c["day"]] = censored
    q.in_stock_share[c["series"], c["day"]] = share
    rec = recover_demand(q)[c["series"], c["day"]]
    wape = lambda est: float(np.abs(est - truth).sum() / truth.sum())
    bias = lambda est: float((est - truth).sum() / truth.sum())
    return {"days_tested": int(len(truth)), "hidden_share_of_units": round(1 - censored.sum() / truth.sum(), 4),
            "sales_as_demand": {"wape": round(wape(censored), 4), "bias": round(bias(censored), 4)},
            "recovered_demand": {"wape": round(wape(rec), 4), "bias": round(bias(rec), 4)}}


# ---------------------------------------------------------------- 2. availability
def availability(p: Panel, demand: np.ndarray) -> dict[str, pd.DataFrame]:
    listed = ~np.isnan(p.sales)
    days = listed.sum(1)
    sales = np.nansum(p.sales, axis=1)
    dem = np.nansum(demand, axis=1)
    oos_h = np.where(listed, p.oos_selling_hours, 0).sum(1)
    so_days = (listed & (np.nan_to_num(p.in_stock_share, nan=1) < CLEAN)).sum(1)
    s = p.keys.copy()
    s["days_listed"] = days
    s["sales"] = sales
    s["demand"] = dem
    s["lost_units"] = dem - sales
    s["oos_selling_hours"] = oos_h
    s["stockout_days"] = so_days
    out = {"series": s}
    for by in ("product", "store", "city", "category"):
        g = s.groupby(by).agg(series=("store", "size"), days_listed=("days_listed", "sum"), sales=("sales", "sum"),
                              demand=("demand", "sum"), lost_units=("lost_units", "sum"),
                              oos_selling_hours=("oos_selling_hours", "sum"), stockout_days=("stockout_days", "sum"))
        g["in_stock_rate"] = 1 - g["oos_selling_hours"] / (g["days_listed"] * SELLING_HOURS_PER_DAY)
        g["stockout_day_share"] = g["stockout_days"] / g["days_listed"]
        g["lost_share"] = g["lost_units"] / g["demand"].where(g["demand"] > 0)
        out[by] = g.reset_index().sort_values("lost_units", ascending=False)
    return out


# ------------------------------------------------------------------- 3. forecast
def _effect(y_ratio: np.ndarray, mask: np.ndarray, x: np.ndarray | None = None) -> float:
    """Pooled multiplicative effect: exponent on x (discount) or a plain factor (holiday)."""
    if mask.sum() < 20:
        return 0.0 if x is not None else 1.0
    r = np.nanmean(y_ratio[mask])
    if not np.isfinite(r) or r <= 0:
        return 0.0 if x is not None else 1.0
    if x is None:
        return float(np.clip(r, 0.5, 2.0))
    lx = np.mean(np.log(x[mask]))
    return float(np.clip(np.log(r) / lx, -6, 0)) if lx < 0 else 0.0


def fit_forecast(p: Panel, y: np.ndarray, window: int = 28) -> dict:
    """Fit on y (sales, or recovered demand) over the panel's days."""
    listed = ~np.isnan(y)
    ok = listed
    group = p.keys["category"].to_numpy()
    yy = np.nan_to_num(y)
    f = _dow_factors(yy, ok, p.dates, group)
    dow = p.dates.day_of_week.to_numpy()
    mean = np.nanmean(np.where(ok, yy, np.nan), axis=1, keepdims=True)
    base = np.where(mean > 0, mean, 1) * f[:, dow]
    ratio = np.where(ok, yy / base, np.nan)
    disc_exp, hol = {}, {}
    nodisc = p.discount >= 0.999
    for g in np.unique(group):
        rows = group == g
        r = ratio[rows]
        ref = np.nanmean(np.where(nodisc[rows] & (p.holiday[None, :] == 0), r, np.nan))
        ref = ref if np.isfinite(ref) and ref > 0 else 1.0
        dm = ok[rows] & ~nodisc[rows] & (p.discount[rows] > 0.3)
        disc_exp[g] = _effect(r / ref, dm, p.discount[rows])
        hm = ok[rows] & nodisc[rows] & (p.holiday[None, :] == 1)
        hol[g] = _effect(r / ref, hm)
    e = np.array([disc_exp[g] for g in group])[:, None]
    h = np.array([hol[g] for g in group])[:, None]
    mult = f[:, dow] * np.clip(p.discount, 0.3, 1.2) ** e * np.where(p.holiday[None, :] == 1, h, 1.0)
    last = slice(max(0, len(p.dates) - window), len(p.dates))
    level = np.nanmean(np.where(ok[:, last], yy[:, last] / mult[:, last], np.nan), axis=1)
    level = np.nan_to_num(level)
    return {"level": level, "dow": f, "disc_exp": e[:, 0], "holiday": h[:, 0],
            "category_discount_exponent": disc_exp, "category_holiday_factor": hol}


def predict(model: dict, dates: pd.DatetimeIndex, discount: np.ndarray, holiday: np.ndarray) -> np.ndarray:
    dow = dates.day_of_week.to_numpy()
    mult = (model["dow"][:, dow] * np.clip(discount, 0.3, 1.2) ** model["disc_exp"][:, None]
            * np.where(np.asarray(holiday)[None, :] == 1, model["holiday"][:, None], 1.0))
    return model["level"][:, None] * mult


def split(p: Panel, test_days: int) -> tuple[Panel, Panel]:
    cut = len(p.dates) - test_days
    a = Panel(p.keys, p.dates[:cut], p.sales[:, :cut], p.in_stock_share[:, :cut], p.oos_selling_hours[:, :cut],
              p.discount[:, :cut], p.holiday[:cut], p.activity[:, :cut], p.hourly, p.source, p.notes, p.extras)
    b = Panel(p.keys, p.dates[cut:], p.sales[:, cut:], p.in_stock_share[:, cut:], p.oos_selling_hours[:, cut:],
              p.discount[:, cut:], p.holiday[cut:], p.activity[:, cut:], p.hourly, p.source, p.notes)
    return a, b


def _wape(f: np.ndarray, t: np.ndarray, m: np.ndarray) -> dict:
    a, y = f[m], t[m]
    return {"wape": round(float(np.abs(a - y).sum() / max(y.sum(), 1e-9)), 4),
            "bias": round(float((a - y).sum() / max(y.sum(), 1e-9)), 4)}


def head(p: Panel, t: int) -> Panel:
    """The panel as it was known at the start of day t (days 0 .. t-1)."""
    return Panel(p.keys, p.dates[:t], p.sales[:, :t], p.in_stock_share[:, :t], p.oos_selling_hours[:, :t],
                 p.discount[:, :t], p.holiday[:t], p.activity[:, :t], p.hourly, p.source, p.notes)


def _recent_share(p: Panel, days: int = 7) -> np.ndarray:
    """Expected in-stock share tomorrow: the mean of the last `days` listed days (known in advance)."""
    listed = ~np.isnan(p.sales[:, -days:])
    with np.errstate(invalid="ignore"):
        s = np.nanmean(np.where(listed, p.in_stock_share[:, -days:], np.nan), axis=1)
    return np.nan_to_num(s, nan=1.0)


def _store_wape(f: np.ndarray, y: np.ndarray, m: np.ndarray, store: np.ndarray) -> float:
    fa = np.bincount(store[m], weights=f[m])
    ya = np.bincount(store[m], weights=y[m])
    return round(float(np.abs(fa - ya).sum() / max(ya.sum(), 1e-9)), 4)


def forecast_backtest(p: Panel, test_days: int = 7, truth: np.ndarray | None = None,
                      windows: tuple[int, ...] = (7, 14, 28)) -> dict:
    """One day ahead, every day of the last test_days, with only what was known the day before.

    Each test day is forecast from the days before it, so nothing from the day
    itself is used except its planned discount and holiday flag. The level window
    is picked on the test_days just before the test block, by the same rule.
    Three forecasts are scored against sales:

    - naive: the mean of the last 7 days of sales (what a manager would use)
    - model on sales: the sales forecast
    - model on recovered demand x the last 7 days' in-stock share: what would sell
      if availability stays as it has been. Recovered demand without that factor
      is what to stock for, and is only scored against hidden truth.

    Per-SKU-store daily sales are noisy, so the result also gives the floor: the
    error left even if each series' own mean over the test days were known.
    """
    T = len(p.dates)
    store = pd.factorize(p.keys["store"])[0]

    def one_day(t: int, w: int, recovered: bool) -> dict:
        q = head(p, t)
        dates, disc, hol = p.dates[t:t + 1], p.discount[:, t:t + 1], p.holiday[t:t + 1]
        out = {"naive": np.nan_to_num(q.sales[:, -7:]).mean(axis=1),
               "sales": predict(fit_forecast(q, q.sales, w), dates, disc, hol)[:, 0]}
        if recovered:
            dem = predict(fit_forecast(q, recover_demand(q), w), dates, disc, hol)[:, 0]
            out["demand"] = dem
            out["expected_sales"] = dem * _recent_share(q)
        return out

    val_days = range(T - 2 * test_days, T - test_days)
    val = {}
    for w in windows:
        err = tot = 0.0
        for t in val_days:
            f = one_day(t, w, False)["sales"]
            m = ~np.isnan(p.sales[:, t])
            y = np.nan_to_num(p.sales[:, t])
            err += np.abs(f - y)[m].sum()
            tot += y[m].sum()
        val[w] = round(float(err / max(tot, 1e-9)), 4)
    best = min(val, key=val.get)
    test = range(T - test_days, T)
    keys = ("naive", "sales", "expected_sales", "demand")
    F = {k: np.zeros((p.n, test_days)) for k in keys}
    for j, t in enumerate(test):
        for k, v in one_day(t, best, True).items():
            F[k][:, j] = v
    y = np.nan_to_num(p.sales[:, T - test_days:])
    m = ~np.isnan(p.sales[:, T - test_days:])
    srow = store[:, None] * test_days + np.arange(test_days)[None, :]     # one cell per store and day
    labels = {"naive": "naive_last_7_days", "sales": "model_on_sales",
              "expected_sales": "model_on_recovered_demand_x_recent_in_stock_share"}
    scores = {lab: {**_wape(F[k], y, m), "per_store_wape": _store_wape(F[k], y, m, srow)} for k, lab in labels.items()}
    with np.errstate(invalid="ignore"):
        own = np.nanmean(np.where(m, y, np.nan), axis=1, keepdims=True)
    floor = _wape(np.repeat(np.nan_to_num(own), test_days, axis=1), y, m)["wape"]
    out = {"test_window": [str(p.dates[T - test_days].date()), str(p.dates[-1].date())],
           "validation_window": [str(p.dates[val_days[0]].date()), str(p.dates[val_days[-1]].date())],
           "protocol": "one day ahead, refitted each day on the days before it",
           "level_window_days": best, "validation_wape_by_window": val,
           "series_days": int(m.sum()), "scores": scores, "noise_floor_wape": floor,
           "forecast_sales": F["sales"], "forecast_demand": F["demand"]}
    if truth is not None:
        t_ = truth[:, T - test_days:]
        out["vs_true_demand"] = {"naive_last_7_days": _wape(F["naive"], t_, m),
                                 "model_on_sales": _wape(F["sales"], t_, m),
                                 "model_on_recovered_demand": _wape(F["demand"], t_, m)}
    return out


# ------------------------------------------------------------- stockout risk list
def stockout_risk(p: Panel, demand: np.ndarray | None = None, list_share: float = 0.05,
                  history_days: int = 28) -> pd.DataFrame:
    """Store x SKU pairs most likely to lose sales tomorrow, best first, top list_share of listed pairs.

    score = P(runs out tomorrow) x expected units lost if it does, where
    - P comes from this panel's own history: of the pairs that ran out on k of the
      last 7 days (and did, or did not, run out yesterday), the share that ran out
      the next day, counted over the last history_days days (+1 / +2 smoothing);
    - expected units lost = mean recovered demand of the last 7 days x
      (1 - mean in-stock share of the last 7 days).
    A list of everything that ran out recently is no list: on open dark-store data
    about half of all pairs run out on any given day.
    """
    demand = recover_demand(p) if demand is None else demand
    listed = ~np.isnan(p.sales)
    out = listed & (np.nan_to_num(p.in_stock_share, nan=1.0) < CLEAN)
    T = len(p.dates)
    cnt = np.zeros((8, 2))
    hit = np.zeros((8, 2))
    for t in range(max(7, T - history_days), T):
        m = listed[:, t]
        k = out[:, t - 7:t].sum(axis=1)[m]
        yday = out[:, t - 1].astype(int)[m]
        np.add.at(cnt, (k, yday), 1)
        np.add.at(hit, (k, yday), out[m, t])
    prob = (hit + 1) / (cnt + 2)
    k7 = out[:, -7:].sum(axis=1)
    yday = out[:, -1].astype(int)
    d = np.where(listed[:, -7:], np.nan_to_num(demand[:, -7:]), np.nan)
    with np.errstate(invalid="ignore"):
        d7 = np.nan_to_num(np.nanmean(d, axis=1))
    share7 = _recent_share(p)
    pr = prob[k7, yday]
    exp_lost = d7 * (1 - share7)
    df = p.keys.copy()
    df["p_out_tomorrow"] = pr
    df["expected_lost_if_out"] = exp_lost
    df["score"] = pr * exp_lost
    df["stockout_days_last7"] = k7
    df["ran_out_yesterday"] = yday.astype(bool)
    df["mean_daily_demand_last7"] = d7
    df["in_stock_share_last7"] = share7
    live = listed[:, -1]
    k = max(1, int(np.ceil(list_share * live.sum())))
    df = df[live].sort_values("score", ascending=False).head(k)
    df.attrs["probability_table"] = prob
    df.attrs["listed_pairs"] = int(live.sum())
    return df


def risk_backtest(p: Panel, days: int = 7, list_share: float = 0.05) -> dict:
    """How the risk list did on each of the last `days` days, built from the days before.

    It is compared with the list a manager would draw up at the same length:
    pairs that ran out yesterday, biggest sellers of the last 7 days first.
    Outcome: did the pair run out that day, and how many units did it lose
    (recovered demand - sales, from the full panel).
    """
    full_dem = np.nan_to_num(recover_demand(p))
    T = len(p.dates)
    res = {"risk_list": [], "manager_rule": []}
    base = []
    for t in range(T - days, T):
        q = head(p, t)
        m = ~np.isnan(p.sales[:, t])
        ran = m & (np.nan_to_num(p.in_stock_share[:, t], nan=1.0) < CLEAN)
        lost = np.where(m, full_dem[:, t] - np.nan_to_num(p.sales[:, t]), 0)
        base.append(ran[m].mean())
        ours = stockout_risk(q, list_share=list_share).index.to_numpy()
        k = len(ours)
        ql = ~np.isnan(q.sales)
        yday = ql[:, -1] & (np.nan_to_num(q.in_stock_share[:, -1], nan=1.0) < CLEAN)
        s7 = np.nan_to_num(q.sales[:, -7:]).mean(axis=1)
        mgr = np.argsort(-(np.where(ql[:, -1], yday * 1e9 + s7, -np.inf)), kind="stable")[:k]
        for name, idx in (("risk_list", ours), ("manager_rule", mgr)):
            res[name].append((ran[idx].mean(), lost[idx].sum() / max(lost.sum(), 1e-9)))
    out = {"days": days, "list_share": list_share,
           "base_rate_ran_out": round(float(np.mean(base)), 4),
           "window": [str(p.dates[T - days].date()), str(p.dates[-1].date())]}
    for name, v in res.items():
        a = np.array(v)
        out[name] = {"precision": round(float(a[:, 0].mean()), 4), "lost_units_captured": round(float(a[:, 1].mean()), 4)}
    return out


# ---------------------------------------------------------------- 4. SKU scorecard
def sku_scorecard(p: Panel, demand: np.ndarray, avail: dict[str, pd.DataFrame],
                  products: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per SKU with a call and the reason, in numbers.

    There is no "cut" call. On FreshRetailNet-50K, SKUs flagged by any slow-seller
    rule we tried (bottom 20% by sales, by recovered demand, over 28 days or all
    history, in stock or not) mostly grew the next month: 63 to 100% of them,
    against 49 to 55% of all SKUs (scripts/qcom_cut_rules.py). A few months of history cannot tell a SKU
    that is dying from one that is having a slow month. The slowest 20% are
    marked (slowest_20pct) so a founder can look, without being told to delist.

    products (optional): product, price, unit_cost, commission_rate -> margin.
    """
    s = avail["series"].copy()
    days = len(p.dates)
    half = days // 2
    d = np.nan_to_num(demand)
    s["recent"] = d[:, half:].sum(1)
    s["earlier"] = d[:, :half].sum(1)
    promo = (p.discount < 0.95) & ~np.isnan(p.sales)
    s["promo_units"] = np.where(promo, np.nan_to_num(p.sales), 0).sum(1)
    daily = pd.DataFrame(d).groupby(p.keys["product"].to_numpy()).sum()
    cv = (daily.std(axis=1) / daily.mean(axis=1).where(daily.mean(axis=1) > 0)).fillna(9.9)
    g = s.groupby("product").agg(category=("category", "first"), stores=("store", "nunique"),
                                 store_days=("days_listed", "sum"), sales=("sales", "sum"), demand=("demand", "sum"),
                                 lost_units=("lost_units", "sum"), oos_h=("oos_selling_hours", "sum"),
                                 recent=("recent", "sum"), earlier=("earlier", "sum"),
                                 promo_units=("promo_units", "sum"))
    g["velocity_per_store_day"] = g["demand"] / g["store_days"]
    g["in_stock_rate"] = 1 - g["oos_h"] / (g["store_days"] * SELLING_HOURS_PER_DAY)
    g["lost_share"] = g["lost_units"] / g["demand"].where(g["demand"] > 0)
    g["trend"] = g["recent"] / g["earlier"].where(g["earlier"] > 0)
    g["promo_share"] = g["promo_units"] / g["sales"].where(g["sales"] > 0)
    g["cv_daily"] = cv.reindex(g.index)
    value = g["demand"].to_numpy()
    if products is not None and {"product", "price"} <= set(products.columns):
        pr = products.copy()
        pr["product"] = pr["product"].astype(str)
        pr = pr.set_index("product").reindex(g.index.astype(str))
        price = pr["price"].to_numpy(float)
        cost = pr.get("unit_cost", pd.Series(np.nan, index=pr.index)).to_numpy(float)
        comm = pr.get("commission_rate", pd.Series(0.0, index=pr.index)).fillna(0).to_numpy(float)
        g["margin_per_unit"] = price * (1 - comm) - cost
        g["margin_per_store_day"] = g["margin_per_unit"] * g["velocity_per_store_day"]
        value = np.where(np.isfinite(price), g["demand"].to_numpy() * price, 0)
    abc, xyz = rp.abc_xyz(value, g["cv_daily"].to_numpy())
    g["abc"], g["xyz"] = abc, xyz
    slow = g["velocity_per_store_day"] <= g["velocity_per_store_day"].quantile(0.2)
    calls, why = [], []
    for _, r in g.iterrows():
        m = r.get("margin_per_unit", np.nan)
        if np.isfinite(m) and m <= 0:
            calls.append("fix price or cut")
            why.append(f"margin after commission {m:.2f} per unit")
        elif r["abc"] in ("A", "B") and r["lost_share"] >= 0.08:
            calls.append("fix availability")
            why.append(f"class {r['abc']}, {r['lost_share']:.0%} of demand lost to stockouts, in stock {r['in_stock_rate']:.0%} of selling hours")
        elif r["abc"] == "A" and r["in_stock_rate"] >= 0.95 and r["trend"] >= 1.1:
            calls.append("grow")
            why.append(f"class A, demand up {r['trend'] - 1:.0%} on the earlier half, in stock {r['in_stock_rate']:.0%}")
        elif r["promo_share"] >= 0.6:
            calls.append("check promo dependence")
            why.append(f"{r['promo_share']:.0%} of units sold on discount")
        else:
            calls.append("keep")
            note = (f"; among the slowest 20% ({r['velocity_per_store_day']:.2f} units per store-day), "
                    "not a cut signal" if slow[r.name] else "")
            why.append(f"class {r['abc']}{r['xyz']}, in stock {r['in_stock_rate']:.0%}, lost {r['lost_share']:.0%}{note}")
    g["call"], g["because"] = calls, why
    g["slowest_20pct"] = slow.to_numpy()
    cols = ["category", "abc", "xyz", "call", "because", "slowest_20pct", "stores", "velocity_per_store_day", "demand", "sales",
            "lost_units", "lost_share", "in_stock_rate", "trend", "promo_share", "cv_daily"]
    cols += [c for c in ("margin_per_unit", "margin_per_store_day") if c in g]
    return g.reset_index()[["product"] + cols].sort_values("demand", ascending=False)


# --------------------------------------------------------------------- pipeline
def analyse(p: Panel, test_days: int = 7, truth: np.ndarray | None = None,
            products: pd.DataFrame | None = None) -> dict:
    """Run the four agents in order. Returns named outputs and receipts."""
    demand = recover_demand(p)
    av = availability(p, demand)
    card = sku_scorecard(p, demand, av, products)
    fb = forecast_backtest(p, test_days, truth) if len(p.dates) > 2 * test_days + 21 else None
    rb = risk_backtest(p, test_days) if len(p.dates) > test_days + 14 else None
    out = {"panel": p, "demand": demand, "availability": av, "scorecard": card, "forecast_backtest": fb,
           "risk_list": stockout_risk(p, demand), "risk_backtest": rb,
           "masking_test": masking_test(p) if p.extras.get("clean_hours") else None}
    if truth is not None:
        hit = (np.nan_to_num(p.in_stock_share, nan=1) < CLEAN) & ~np.isnan(p.sales)
        t, rcv, sl = truth[hit], demand[hit], np.nan_to_num(p.sales)[hit]
        out["truth_check"] = {"stockout_series_days": int(hit.sum()),
                              "sales_as_demand_wape": round(float(np.abs(sl - t).sum() / t.sum()), 4),
                              "recovered_wape": round(float(np.abs(rcv - t).sum() / t.sum()), 4),
                              "true_lost_units": round(float((truth - np.nan_to_num(p.sales))[~np.isnan(p.sales)].sum()), 1),
                              "estimated_lost_units": round(float(av["series"]["lost_units"].sum()), 1)}
    out["receipts"] = {
        "source": p.source, "series": int(p.n), "days": [str(p.dates[0].date()), str(p.dates[-1].date())],
        "stock_data": "hourly stock status" if p.hourly else ("oos_hours column" if (p.oos_selling_hours > 0).any() else "none"),
        "formulas": {
            "lost_demand": "(1 - in_stock_share) x full-day demand; full-day demand = w x sales / in_stock_share + (1 - w) x usual weekday level, w = min(1, in_stock_share / 0.5)",
            "in_stock_rate": "1 - out-of-stock selling hours / (16 x days listed)",
            "forecast": "level (last 7, 14 or 28 days, deseasonalised, window picked on a validation week) x weekday factor x discount^exponent x holiday factor, pooled by category",
            "stockout_risk": "P(runs out tomorrow | stockout days in last 7, ran out yesterday) from the site's own last 28 days x mean demand last 7 days x (1 - in-stock share last 7 days); top 5% of listed store x SKU pairs",
            "abc": "share of demand value 80/15/5", "xyz": "CV of daily demand 0.5/1.0"},
        "notes": p.notes}
    return out


def _md(df: pd.DataFrame, n: int = 12) -> str:
    d = df.head(n).copy()
    for c in d.columns:
        if d[c].dtype.kind == "f":
            d[c] = d[c].map(lambda v: "" if pd.isna(v) else f"{v:,.3f}" if abs(v) < 10 else f"{v:,.0f}")
    head = "| " + " | ".join(map(str, d.columns)) + " |"
    sep = "|" + "|".join("---" for _ in d.columns) + "|"
    return "\n".join([head, sep] + ["| " + " | ".join(map(str, r)) + " |" for r in d.itertuples(index=False)])


def report_markdown(r: dict, title: str = "Quick commerce analysis") -> str:
    rc, av, card = r["receipts"], r["availability"], r["scorecard"]
    tot = av["series"]
    lines = [f"# {title}", "",
             f"Source: {rc['source']}. {rc['series']:,} SKU x store series, {rc['days'][0]} to {rc['days'][1]}. "
             f"Stock data: {rc['stock_data']}.", ""]
    lost = tot["lost_units"].sum() / max(tot["demand"].sum(), 1e-9)
    lines += ["## Availability", "",
              f"{lost:.1%} of estimated demand was lost to stockouts "
              f"({tot['lost_units'].sum():,.0f} of {tot['demand'].sum():,.0f} units).", "",
              "Cities, most units lost first:", "",
              _md(av["city"][["city", "series", "in_stock_rate", "stockout_day_share", "lost_units", "lost_share"]], 20), ""]
    if r.get("masking_test"):
        m = r["masking_test"]
        lines += ["## Does the lost-demand estimate hold up?", "",
                  f"On {m['days_tested']:,} fully stocked days, the evening was hidden as if the shelf had emptied "
                  f"({m['hidden_share_of_units']:.0%} of units hidden), then recovered:", "",
                  "| estimate of the day's demand | WAPE | bias |", "|---|---:|---:|",
                  f"| sales as they were (censored) | {m['sales_as_demand']['wape']:.1%} | {m['sales_as_demand']['bias']:+.1%} |",
                  f"| recovered demand | {m['recovered_demand']['wape']:.1%} | {m['recovered_demand']['bias']:+.1%} |", ""]
    if r.get("truth_check"):
        t = r["truth_check"]
        lines += ["## Graded against the hidden truth", "",
                  f"On {t['stockout_series_days']:,} stockout days, sales miss true demand by WAPE "
                  f"{t['sales_as_demand_wape']:.1%}; recovered demand by {t['recovered_wape']:.1%}. "
                  f"Lost units: estimated {t['estimated_lost_units']:,.0f}, true {t['true_lost_units']:,.0f}.", ""]
    fb = r.get("forecast_backtest")
    if fb:
        sc = fb["scores"]
        lines += ["## Forecast backtest, one day ahead", "",
                  f"Each day from {fb['test_window'][0]} to {fb['test_window'][1]} was forecast from the days before it "
                  f"only. The level window ({fb['level_window_days']} days) was picked on the week before.", "",
                  "| forecast | per SKU and store | bias | per store, all SKUs |", "|---|---:|---:|---:|"]
        for k, lab in (("naive_last_7_days", "mean of last 7 days of sales"),
                       ("model_on_sales", "model fitted on sales"),
                       ("model_on_recovered_demand_x_recent_in_stock_share", "recovered demand x last 7 days' in-stock share")):
            lines.append(f"| {lab} | {sc[k]['wape']:.1%} | {sc[k]['bias']:+.1%} | {sc[k]['per_store_wape']:.1%} |")
        lines += ["", f"Floor: even knowing each series' own mean over the test days, the daily error per SKU and store "
                  f"would be {fb['noise_floor_wape']:.1%}. Daily sales of one SKU in one store are mostly noise; plan "
                  "stock on several days' demand and staff on store totals.", ""]
        if fb.get("vs_true_demand"):
            v = fb["vs_true_demand"]
            lines += ["Against the hidden true demand:", "", "| forecast | WAPE | bias |", "|---|---:|---:|"]
            for k, lab in (("naive_last_7_days", "mean of last 7 days of sales"), ("model_on_sales", "model fitted on sales"),
                           ("model_on_recovered_demand", "model fitted on recovered demand")):
                lines.append(f"| {lab} | {v[k]['wape']:.1%} | {v[k]['bias']:+.1%} |")
            lines.append("")
    rb = r.get("risk_backtest")
    if rb:
        a, mg = rb["risk_list"], rb["manager_rule"]
        lines += ["## Stockout risk list", "",
                  f"Each day the list holds the {rb['list_share']:.0%} of store x SKU pairs most likely to lose sales the "
                  f"next day. Over {rb['window'][0]} to {rb['window'][1]}, each list built from the days before:", "",
                  "| list (same length) | ran out next day | share of next day's lost units |", "|---|---:|---:|",
                  f"| risk list | {a['precision']:.0%} | {a['lost_units_captured']:.0%} |",
                  f"| manager rule: ran out yesterday, biggest sellers first | {mg['precision']:.0%} | {mg['lost_units_captured']:.0%} |",
                  f"| any pair at random | {rb['base_rate_ran_out']:.0%} | {rb['list_share']:.0%} |", ""]
    counts = card["call"].value_counts()
    lines += ["## SKU calls", "", ", ".join(f"{k}: {v}" for k, v in counts.items()), "",
              _md(card[["product", "abc", "xyz", "call", "because"]], 15), "",
              "## How the numbers are made", ""]
    lines += [f"- {k}: {v}" for k, v in rc["formulas"].items()] + [f"- {n}" for n in rc["notes"]]
    return "\n".join(lines) + "\n"
