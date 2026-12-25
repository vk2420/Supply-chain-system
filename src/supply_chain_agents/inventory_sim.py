"""Set replenishment parameters from history and replay them day by day.

``calibrate`` turns the history up to one day into min / max / reorder point /
order quantity for every series and every policy. ``simulate`` replays the
last ``test_days`` of real demand: each policy starts with stock at its
order-up-to level, orders when its rule says so, receives after the lead time
and serves demand from what is on hand. Parameters are re-estimated every
``recalc_every`` days from data *before* that day only, so the backtest never
sees the future.

What comes out is what a planner cares about: fill rate (units served from
stock), days with a stockout, average stock in days of demand, orders per
year and total cost (holding + ordering + lost or late units).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from . import replenishment as rp
from .inventory_data import DemandMatrix

POLICIES = {
    "cover": "Rule of thumb min-max: min = (L + 7) days of average sales, max = (L + 21) days",
    "sQ": "(s, Q): reorder point s from the fill-rate target (normal), fixed order Q = EOQ",
    "minmax": "(s, S) min-max: s from the fill-rate target (normal), S = s + EOQ",
    "RS": "(R, S) periodic review: every R days order up to S (normal, protection R + L)",
    "minmax_emp": "(s, S) min-max with s from the real distribution of past lead-time demand",
    "RS_emp": "(R, S) periodic review with S from the real distribution of past R + L demand",
}
CANDIDATES = ["sQ", "minmax", "RS", "minmax_emp", "RS_emp"]
AUTO = "auto: per demand class, the tuned policy with the lowest cost on the training year"
PERIODIC = {"RS", "RS_emp"}


@dataclass
class InventoryConfig:
    lead_time: int = 7              # days from order to stock available
    lead_time_sd: float = 0.0       # sd of the lead time (days); 0 = fixed
    review_period: int = 7          # R for periodic policies
    fill_rate: float = 0.95         # target share of units served from stock
    unit_cost: float = 10.0         # used when the file has no unit_cost
    order_cost: float = 20.0        # fixed cost per order line
    holding_rate: float = 0.25      # holding cost per year as a share of unit cost
    lost_sale_cost: float = 3.0     # cost per unit not served (lost margin or expediting)
    lost_sales: bool = True         # False: unmet demand is backordered
    pack_size: float = 1.0
    moq: float = 0.0
    cover_min_days: int = 7
    cover_max_days: int = 21
    level_window: int = 28          # days in the moving-average level
    error_window: int = 182         # days used for the sd of forecast error
    history_days: int = 365         # days of history used for classes and empirical samples
    recalc_every: int = 28
    test_days: int = 365
    warmup_days: int = 56
    seed: int = 7


# ------------------------------------------------------------------ calibration
class Features:
    """Causal per-day features for every series, computed once."""

    def __init__(self, y: np.ndarray, cfg: InventoryConfig):
        self.y = y
        self.cfg = cfg
        self.ma = rp.rolling_mean(y, cfg.level_window)
        self.sba = rp.croston_sba(y)
        self.cum = np.cumsum(np.pad(y, ((0, 0), (1, 0))), axis=1)  # cum[:, j] = sum y[:, :j]
        self.cache: dict[int, dict] = {}

    def window_sums(self, start: np.ndarray | int, w: int, end: int) -> np.ndarray:
        """Demand over days j+1..j+w for every origin j in [start, end - w]."""
        j = np.arange(start, end - w + 1)
        return self.cum[:, j + w + 1] - self.cum[:, j + 1], j


def calibrate(f: Features, t: int, unit_cost: np.ndarray) -> dict:
    """Parameters for every policy from data up to and including day t."""
    if t not in f.cache:
        f.cache[t] = _calibrate(f, t, unit_cost)
    return f.cache[t]


def _calibrate(f: Features, t: int, unit_cost: np.ndarray) -> dict:
    cfg, y = f.cfg, f.y
    h0 = max(0, t - cfg.history_days + 1)
    hist = y[:, h0:t + 1]
    adi, cv2, cls = rp.demand_class(hist)
    smooth = cls == "smooth"
    use_sba = (cls == "intermittent") | (cls == "lumpy")
    lvl_series = np.where(use_sba[:, None], f.sba, f.ma)
    d = np.maximum(lvl_series[:, t], 0.0)

    # sd of one-day-ahead forecast error (reported), and the error of the forecast
    # over the whole protection interval, measured directly: past (actual W-day
    # demand - W x level at the origin). Lagging level, trend and autocorrelation
    # all show up here, which the sqrt(W) shortcut would hide.
    e0 = max(1, t - cfg.error_window + 1)
    sigma = (y[:, e0:t + 1] - lvl_series[:, e0 - 1:t]).std(axis=1)

    def direct_sd(win: int) -> np.ndarray:
        sums, j = f.window_sums(max(0, t - cfg.error_window - win + 1), win, t)
        e = sums - lvl_series[:, j] * win
        rmse = np.sqrt((e ** 2).mean(axis=1)) if e.shape[1] else sigma * np.sqrt(win)
        return np.sqrt(rmse ** 2 + (d * cfg.lead_time_sd) ** 2)

    # continuous review: position is already below s by the overshoot of the last
    # day's demand when the order goes in; E[U] ~ E[D^2] / (2 E[D]) (renewal theory)
    m1 = hist.mean(axis=1)
    undershoot = np.where(m1 > 0, (hist ** 2).mean(axis=1) / (2 * np.where(m1 > 0, m1, 1)), 0.0)

    L, R, beta = cfg.lead_time, cfg.review_period, cfg.fill_rate
    q = np.maximum(rp.eoq(d * 365, cfg.order_cost, unit_cost, cfg.holding_rate), np.maximum(d, 1.0))
    q = np.maximum(rp.round_order(q, cfg.pack_size, cfg.moq), cfg.pack_size)

    sig_l = direct_sd(L)
    k_l = rp.k_for_fill_rate(beta, q, sig_l, cfg.lost_sales)
    s_norm = d * L + k_l * sig_l + undershoot

    w = R + L
    sig_w = direct_sd(w)
    k_w = rp.k_for_fill_rate(beta, np.maximum(d * R, 1e-9), sig_w, cfg.lost_sales)
    S_rs = d * w + k_w * sig_w

    def emp(win: int, qq) -> np.ndarray:
        # past demand over `win` days, brought to today's level so trend and season do not bias it.
        # Smooth series: divide each window by the level at its own start (tracks season).
        # Intermittent / lumpy: the level at one origin is itself noisy, so scale the whole
        # year once by today's level / the year's mean instead.
        sums, j = f.window_sums(h0, win, t)
        with np.errstate(divide="ignore", invalid="ignore"):
            base = lvl_series[:, j] * win
            per_origin = np.where(base > 0, sums / base, np.nan) * (d * win)[:, None]
            m = hist.mean(axis=1)
            yearly = sums * np.where(m > 0, d / np.where(m > 0, m, 1), 1.0)[:, None]
        samples = np.where(smooth[:, None], per_origin, yearly)
        out = rp.empirical_level(samples, beta, qq, cfg.lost_sales)
        return np.where(np.isfinite(out), out, d * win)

    s_emp = emp(L, q) + undershoot
    S_rs_emp = emp(w, np.maximum(d * R, 1e-9))

    # (min / reorder point, max / order-up-to, fixed order qty, sd used to shift the levels when tuned)
    p = {
        "cover": (d * (L + cfg.cover_min_days), d * (L + cfg.cover_max_days), None, np.zeros_like(d)),
        "sQ": (s_norm, None, q, sig_l),
        "minmax": (s_norm, s_norm + q, None, sig_l),
        "RS": (None, S_rs, None, sig_w),
        "minmax_emp": (s_emp, s_emp + q, None, sig_l),
        "RS_emp": (None, S_rs_emp, None, sig_w),
    }
    info = {"d": d, "sigma": sigma, "adi": adi, "cv2": cv2, "class": cls, "eoq": q,
            "k": k_l, "undershoot": undershoot,
            "safety_stock": s_norm - d * L, "safety_stock_emp": s_emp - d * L}
    return {"policies": p, "info": info}


# ------------------------------------------------------------------- simulation
def _shifted(params: tuple, boost: np.ndarray | None) -> tuple:
    s, S, q, sd = params
    if boost is None:
        return s, S, q
    return (None if s is None else s + boost * sd), (None if S is None else S + boost * sd), q


def _simulate_policy(name: str, y: np.ndarray, f: Features, t0: int, t1: int, cfg: InventoryConfig,
                     unit_cost: np.ndarray, rng: np.random.Generator, boost: np.ndarray | None = None) -> dict:
    n = y.shape[0]
    lmax = cfg.lead_time + int(np.ceil(4 * cfg.lead_time_sd)) + 2
    arrivals = np.zeros((n, t1 - t0 + lmax + 2))
    outstanding = np.zeros(n)
    on_hand = None
    acc = {k: np.zeros(n) for k in ("demand", "served", "short", "stock", "orders", "stockout_days", "ordered")}
    eval_from = t0 + cfg.warmup_days
    params = None
    for t in range(t0, t1):
        i = t - t0
        if (t - t0) % cfg.recalc_every == 0:
            params = _shifted(calibrate(f, t - 1, unit_cost)["policies"][name], boost)  # data up to yesterday
            if on_hand is None:
                s, S, q = params
                on_hand = np.maximum(S if S is not None else s + q, 0).astype(float).copy()
        rec = arrivals[:, i]
        on_hand += rec
        outstanding -= rec
        dem = y[:, t]
        avail = np.maximum(on_hand, 0)
        served = np.minimum(avail, dem)
        on_hand = on_hand - served if cfg.lost_sales else on_hand - dem
        ip = on_hand + outstanding
        s, S, q = params
        if name in PERIODIC:
            want = (S - ip) if (t - t0) % cfg.review_period == 0 else np.zeros(n)
        elif q is not None:
            trig = ip <= s
            want = np.where(trig, (np.floor((s - ip) / q) + 1) * q, 0.0)
        else:
            want = np.where(ip <= s, S - ip, 0.0)
        qty = rp.round_order(np.maximum(want, 0), cfg.pack_size, cfg.moq)
        if qty.any():
            if cfg.lead_time_sd > 0:
                lt = np.clip(np.rint(rng.normal(cfg.lead_time, cfg.lead_time_sd, n)), 1, lmax - 1).astype(int)
            else:
                lt = np.full(n, cfg.lead_time)
            arrivals[np.arange(n), i + lt + 1] += qty
            outstanding += qty
        if t >= eval_from:
            acc["demand"] += dem
            acc["served"] += served
            acc["short"] += dem - served
            acc["stock"] += np.maximum(on_hand, 0)
            acc["orders"] += qty > 0
            acc["ordered"] += qty
            acc["stockout_days"] += served < dem - 1e-9
    days = t1 - eval_from
    acc["days"] = np.full(n, days)
    return acc


def _unit_cost(m: DemandMatrix, cfg: InventoryConfig) -> np.ndarray:
    if "unit_cost" in m.ids.columns:
        return m.ids["unit_cost"].fillna(cfg.unit_cost).to_numpy(float)
    return np.full(len(m.ids), cfg.unit_cost)


def tune(name: str, y: np.ndarray, f: Features, t0: int, t1: int, cfg: InventoryConfig,
         unit_cost: np.ndarray, groups: np.ndarray, iters: int = 12) -> np.ndarray:
    """Learn a safety-factor correction per group from a past period (the "training" year).

    Formulas rest on assumptions (normal errors, one order outstanding, no
    selection effect when the reorder point is crossed). Instead of trusting
    them, replay the policy on the training period and find, by bisection, the
    shift b (in units of the protection-interval sd) that makes each group hit
    the fill-rate target there. Series are independent, so all groups are
    bisected in the same replay. The shift is then used unchanged on the test
    period, which the tuning never saw.
    """
    lo = np.full(groups.max() + 1, -2.0)
    hi = np.full(groups.max() + 1, 4.0)
    for _ in range(iters):
        mid = (lo + hi) / 2
        acc = _simulate_policy(name, y, f, t0, t1, cfg, unit_cost, np.random.default_rng(cfg.seed), mid[groups])
        served = np.bincount(groups, acc["served"], minlength=len(lo))
        demand = np.bincount(groups, acc["demand"], minlength=len(lo))
        fill = np.where(demand > 0, served / np.maximum(demand, 1e-9), 1.0)
        short = fill < cfg.fill_rate
        lo = np.where(short, mid, lo)
        hi = np.where(short, hi, mid)
    return hi[groups]


def _profile(m: DemandMatrix, cfg: InventoryConfig, f: Features, t: int, unit_cost: np.ndarray) -> pd.DataFrame:
    info = calibrate(f, t, unit_cost)["info"]
    hist = m.y[:, max(0, t - cfg.history_days + 1):t + 1]
    mean, sd = hist.mean(axis=1), hist.std(axis=1)
    cv = np.where(mean > 0, sd / np.where(mean > 0, mean, 1), np.inf)
    abc, xyz = rp.abc_xyz(hist.sum(axis=1) * unit_cost, cv)
    out = m.ids[["item", "location"]].copy()
    out["abc"], out["xyz"], out["demand_class"] = abc, xyz, info["class"]
    out["adi"], out["cv2"] = np.round(info["adi"], 2), np.round(np.minimum(info["cv2"], 99), 2)
    return out


def _frame(base: pd.DataFrame, label: str, acc: dict, cfg: InventoryConfig, unit_cost: np.ndarray) -> pd.DataFrame:
    df = base.copy()
    df["policy"] = label
    for k, v in acc.items():
        df[k] = v
    df["holding_cost"] = df["stock"] * cfg.holding_rate * unit_cost / 365
    df["order_cost"] = df["orders"] * cfg.order_cost
    df["shortage_cost"] = df["short"] * cfg.lost_sale_cost
    df["total_cost"] = df["holding_cost"] + df["order_cost"] + df["shortage_cost"]
    return df


def segments(m: DemandMatrix, cfg: InventoryConfig, f: Features, t: int, unit_cost: np.ndarray) -> np.ndarray:
    """Segment per series: demand class x ABC, e.g. "lumpy|A". Tuning and choice are per segment."""
    p = _profile(m, cfg, f, t, unit_cost)
    return (p["demand_class"].astype(str) + "|" + p["abc"].astype(str)).to_numpy()


def train(m: DemandMatrix, cfg: InventoryConfig | None = None, candidates: list[str] | None = None,
          end: int | None = None) -> dict:
    """Tune every candidate policy on the year that ends at day `end` and pick one per segment.

    Segments are demand class x ABC ("lumpy|A"), so slow C items are not
    tuned on the back of fast A items. Returns {"choice": {segment: policy},
    "shift": {policy: {segment: b}}, "train_cost": table}.
    The choice is the policy with the lowest total cost (holding + ordering +
    shortage) on the training year, after each was tuned to the fill-rate target.
    """
    cfg = cfg or InventoryConfig()
    candidates = candidates or CANDIDATES
    end = m.y.shape[1] if end is None else end
    tr0 = end - cfg.test_days - cfg.warmup_days
    if tr0 < cfg.history_days // 2:
        raise ValueError(f"need at least {cfg.history_days // 2 + cfg.warmup_days + cfg.test_days} days "
                         f"of history before the period to plan, have {end}")
    unit_cost = _unit_cost(m, cfg)
    f = Features(m.y, cfg)
    cls = segments(m, cfg, f, tr0 - 1, unit_cost)
    names, groups = np.unique(cls, return_inverse=True)
    shift, cost = {}, {}
    for name in candidates:
        b = tune(name, m.y, f, tr0, end, cfg, unit_cost, groups)
        shift[name] = {str(c): round(float(b[groups == i][0]), 3) for i, c in enumerate(names)}
        acc = _simulate_policy(name, m.y, f, tr0, end, cfg, unit_cost, np.random.default_rng(cfg.seed), b)
        tc = (acc["stock"] * cfg.holding_rate * unit_cost / 365 + acc["orders"] * cfg.order_cost
              + acc["short"] * cfg.lost_sale_cost)
        cost[name] = np.bincount(groups, tc, minlength=len(names))
    table = pd.DataFrame(cost, index=[str(c) for c in names])
    choice = {c: str(table.loc[c].idxmin()) for c in table.index}
    return {"choice": choice, "shift": shift, "train_cost": table.round(0),
            "train_window": [str(m.dates[tr0 + cfg.warmup_days].date()), str(m.dates[end - 1].date())],
            "_f": f}


def backtest(m: DemandMatrix, cfg: InventoryConfig | None = None,
             policies: list[str] | None = None) -> dict:
    """Train on one year, test on the next. Nothing from the test year is used to set anything.

    Training year: tune each policy's safety factor per demand class and pick
    the cheapest per class (``train``). Test year: replay the rule of thumb,
    every policy straight from the formulas, every policy tuned, and ``auto``.
    """
    cfg = cfg or InventoryConfig()
    policies = [p for p in (policies or CANDIDATES) if p in CANDIDATES]
    T = m.y.shape[1]
    t0 = T - cfg.test_days - cfg.warmup_days
    tr = train(m, cfg, policies, end=t0)
    f = tr.pop("_f")
    unit_cost = _unit_cost(m, cfg)
    train_cls = segments(m, cfg, f, t0 - cfg.test_days - cfg.warmup_days - 1, unit_cost)
    base = _profile(m, cfg, f, t0 - 1, unit_cost)
    base["train_segment"] = train_cls

    def run(name, boost=None):
        return _simulate_policy(name, m.y, f, t0, T, cfg, unit_cost, np.random.default_rng(cfg.seed), boost)

    frames = {"cover": _frame(base, "cover", run("cover"), cfg, unit_cost)}
    for name in policies:
        frames[name] = _frame(base, name, run(name), cfg, unit_cost)
        b = np.array([tr["shift"][name][c] for c in train_cls])
        frames[name + "+tuned"] = _frame(base, name + "+tuned", run(name, b), cfg, unit_cost)
    pick = np.array([tr["choice"][c] + "+tuned" for c in train_cls])
    auto = pd.concat([frames[p][pick == p] for p in np.unique(pick)]).sort_index()
    auto["policy"] = "auto"
    frames["auto"] = auto
    per_series = pd.concat(frames.values(), ignore_index=True)
    return {"config": asdict(cfg), "per_series": per_series,
            "choice": tr["choice"], "tuning_shift": tr["shift"], "train_cost": tr["train_cost"],
            "summary": summarise(per_series, cfg), "by_class": summarise(per_series, cfg, "demand_class"),
            "by_abc": summarise(per_series, cfg, "abc"),
            "train_window": tr["train_window"],
            "test_window": [str(m.dates[t0 + cfg.warmup_days].date()), str(m.dates[-1].date())],
            "series": int(len(m.ids))}


def summarise(ps: pd.DataFrame, cfg: InventoryConfig, by: str | None = None) -> pd.DataFrame:
    keys = ["policy"] + ([by] if by else [])
    ps = ps[ps["demand"] > 0].copy()
    ps["fill"] = ps["served"] / ps["demand"]
    ps["met"] = ps["fill"] >= cfg.fill_rate - 1e-9
    g = ps.groupby(keys, sort=False)
    return pd.DataFrame({
        "series": g.size(),
        "fill_rate": g["served"].sum() / g["demand"].sum(),
        "series_meeting_target": g["met"].mean(),
        "stockout_days_pct": g["stockout_days"].sum() / g["days"].sum(),
        "avg_stock_days": g["stock"].sum() / g["demand"].sum(),   # average stock / average daily demand
        "orders_per_series_year": g["orders"].sum() / g.size() * 365 / ps["days"].iloc[0],
        "holding_cost": g["holding_cost"].sum(),
        "order_cost": g["order_cost"].sum(),
        "shortage_cost": g["shortage_cost"].sum(),
        "total_cost": g["total_cost"].sum(),
    }).reset_index()


# ---------------------------------------------------------------- live params
def current_parameters(m: DemandMatrix, cfg: InventoryConfig | None = None, trained: dict | None = None,
                       policy: str = "minmax") -> pd.DataFrame:
    """Min, max, safety stock and EOQ per series as of the last day of history.

    With ``trained`` (the output of ``train``), each series uses the policy and
    tuned shift learned for its demand class; otherwise ``policy`` untuned.
    """
    cfg = cfg or InventoryConfig()
    unit_cost = _unit_cost(m, cfg)
    f = (trained or {}).get("_f") or Features(m.y, cfg)
    t = m.y.shape[1] - 1
    c = calibrate(f, t, unit_cost)
    info, n = c["info"], len(m.ids)
    out = _profile(m, cfg, f, t, unit_cost)
    cls = segments(m, cfg, f, t, unit_cost)
    pol = np.array([trained["choice"].get(k, policy) if trained else policy for k in cls])
    lo, hi, ss, qq = np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan)
    for name in np.unique(pol):
        b = np.array([trained["shift"][name].get(k, 0.0) for k in cls]) if trained else None
        s, S, q = _shifted(c["policies"][name], b)
        sel = pol == name
        w = cfg.lead_time + (cfg.review_period if name in PERIODIC else 0)
        if s is None:                       # periodic order-up-to: min = max = S at each review
            lo[sel], hi[sel] = S[sel], S[sel]
        else:
            lo[sel] = s[sel]
            hi[sel] = (S if S is not None else s + q)[sel]
        qq[sel] = info["eoq"][sel]
        ss[sel] = (lo if s is not None else hi)[sel] - info["d"][sel] * w
    out["daily_demand"] = info["d"]
    out["error_sd"] = info["sigma"]
    out["eoq"] = qq
    out["safety_stock"] = ss
    out["min_reorder_point"] = lo
    out["max_order_up_to"] = hi
    out["policy"] = pol
    out["review_every_days"] = np.where(np.isin(pol, list(PERIODIC)), cfg.review_period, 1)
    num = out.select_dtypes("number").columns
    out[num] = out[num].round(2)
    return out


def check_stock(stock: pd.DataFrame, ids: pd.DataFrame, missing_is_zero: bool = False) -> tuple[pd.DataFrame, list[str]]:
    """Stock rows that can be ordered on, and a plain warning for everything that cannot.

    Unknown stock is not zero stock. A series with no row, a blank or negative quantity,
    or two rows for the same item and location is left out, so no order is built on a guess.
    ``missing_is_zero`` is for exports that leave out items with no stock: only series with
    no row at all are then read as empty.
    """
    need = [c for c in ("item", "on_hand") if c not in stock.columns]
    if need:
        raise ValueError(f"stock file is missing columns: {need} (expected item, location, on_hand, on_order)")
    key, warnings = ["item", "location"], []
    st = stock.copy()
    st["location"] = st["location"].astype(str) if "location" in st.columns else "ALL"
    st["item"] = st["item"].astype(str)
    if "on_order" not in st.columns:
        st["on_order"] = 0
        warnings.append("stock file has no on_order column; open orders were read as 0, so check for double ordering")
    st["on_order"] = st["on_order"].where(st["on_order"].notna(), 0)
    for c in ("on_hand", "on_order"):
        st[c] = pd.to_numeric(st[c], errors="coerce")
    known = st.merge(ids[key].astype(str).drop_duplicates(), on=key, how="inner")
    extra = len(st) - len(known)

    def names(d: pd.DataFrame) -> str:
        shown = [f"{r.item} at {r.location}" for r in d.head(3).itertuples()]
        return ", ".join(shown) + (", ..." if len(d) > 3 else "")

    dup = known.duplicated(key, keep=False)
    finite = np.isfinite(known[["on_hand", "on_order"]]).all(axis=1)
    negative = (known[["on_hand", "on_order"]] < 0).any(axis=1)
    for bad, why in ((dup, "more than one stock row"), (~dup & ~finite, "a blank or unreadable quantity"),
                     (~dup & finite & negative, "negative stock")):
        d = known[bad].drop_duplicates(key)
        if len(d):
            warnings.append(f"{len(d)} item-locations have {why}; not ordered: {names(d)}")
    usable = known[~dup & finite & ~negative]
    absent = ids[key].astype(str).merge(known[key].drop_duplicates(), on=key, how="left", indicator=True)
    absent = absent[absent["_merge"] == "left_only"][key]
    if len(absent) and missing_is_zero:
        usable = pd.concat([usable, absent.assign(on_hand=0.0, on_order=0.0)], ignore_index=True)
        warnings.append(f"{len(absent)} of {len(ids)} item-locations are not in the stock file; read as zero stock, as asked")
    elif len(absent):
        warnings.append(f"{len(absent)} of {len(ids)} item-locations are not in the stock file; stock unknown, "
                        f"not ordered: {names(absent)}")
    if extra:
        warnings.append(f"{extra} stock rows match nothing in the sales history; check item and location names")
    return usable[key + ["on_hand", "on_order"]], warnings


def propose_orders(params: pd.DataFrame, stock: pd.DataFrame, cfg: InventoryConfig | None = None,
                   missing_is_zero: bool = False) -> pd.DataFrame:
    """Order proposal: for each series at or below its min, order up to max (rounded to packs).

    Series whose stock is unknown get no order; ``.attrs["warnings"]`` says which and why.
    """
    cfg = cfg or InventoryConfig()
    st, warnings = check_stock(stock, params[["item", "location"]], missing_is_zero)
    df = params.merge(st, on=["item", "location"], how="inner")
    df["position"] = df["on_hand"] + df["on_order"]
    want = np.where(df["position"] <= df["min_reorder_point"], df["max_order_up_to"] - df["position"], 0)
    df["order_qty"] = rp.round_order(np.maximum(want, 0), cfg.pack_size, cfg.moq)
    df["days_of_cover"] = np.where(df["daily_demand"] > 0, df["position"] / df["daily_demand"], np.inf).round(1)
    out = df[df["order_qty"] > 0].sort_values(["abc", "days_of_cover"]).reset_index(drop=True)
    out.attrs["warnings"] = warnings
    return out


# --------------------------------------------------------------------- report
def _md(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---:" if pd.api.types.is_numeric_dtype(df[c]) else "---" for c in cols) + "|"]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, float):
                v = f"{v:.1%}" if c in ("fill_rate", "series_meeting_target", "stockout_days_pct") else (
                    f"{v:,.0f}" if abs(v) >= 100 else f"{v:.1f}")
            cells.append(str(v))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def report_markdown(r: dict, title: str = "Replenishment backtest") -> str:
    cfg = r["config"]
    cols = ["policy", "fill_rate", "series_meeting_target", "stockout_days_pct", "avg_stock_days",
            "orders_per_series_year", "total_cost"]
    summ = r["summary"][cols]
    cover = summ[summ["policy"] == "cover"].iloc[0]
    auto = summ[summ["policy"] == "auto"].iloc[0]
    lines = [
        f"## {title}",
        "",
        f"{r['series']} series (item x location). Trained on {r['train_window'][0]} to {r['train_window'][1]}, "
        f"tested on {r['test_window'][0]} to {r['test_window'][1]}, which the training never saw.",
        f"Target fill rate {cfg['fill_rate']:.0%}, lead time {cfg['lead_time']} days"
        + (f" (sd {cfg['lead_time_sd']})" if cfg["lead_time_sd"] else "")
        + f", review every {cfg['review_period']} days for periodic policies, "
        f"{'lost sales' if cfg['lost_sales'] else 'backorders'}. Costs: unit {cfg['unit_cost']}, "
        f"order {cfg['order_cost']}, holding {cfg['holding_rate']:.0%} a year, shortage {cfg['lost_sale_cost']} a unit.",
        "",
        f"**Result:** the auto policy served {auto['fill_rate']:.1%} of demand from stock with "
        f"{auto['avg_stock_days']:.1f} days of stock on average. The rule of thumb served "
        f"{cover['fill_rate']:.1%} with {cover['avg_stock_days']:.1f} days.",
        "",
        "Auto picked, per segment (demand class | ABC): " + ", ".join(f"{k} -> {v}" for k, v in r["choice"].items()) + ".",
        "",
        _md(summ),
        "",
        "### By demand class",
        "",
        _md(r["by_class"][["policy", "demand_class"] + cols[1:]]
            [r["by_class"]["policy"].isin(["cover", "auto"])].sort_values(["demand_class", "policy"])),
        "",
        "### By ABC class (auto vs rule of thumb)",
        "",
        _md(r["by_abc"][["policy", "abc"] + cols[1:]][r["by_abc"]["policy"].isin(["cover", "auto"])]
            .sort_values(["abc", "policy"])),
        "",
        "Columns: fill rate = units served from stock / units demanded. Series meeting target = share of "
        "series whose own fill rate reached the target. Avg stock days = average units on hand / average "
        "daily demand. `+tuned` = safety factor corrected on the training year.",
    ]
    return "\n".join(lines)
