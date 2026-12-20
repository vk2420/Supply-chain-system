"""Inventory replenishment maths: the formulas, nothing else.

Everything here is a plain, vectorised numpy function so it can be read,
tested and reused by the simulator, the CLI and the MCP tools. Notation:

    d        mean demand per day              sigma_d  sd of the daily forecast error
    L        lead time in days                sigma_L  sd of the lead time in days
    R        review period in days            W        protection interval (L, or R + L)
    K        fixed cost per order             h        holding cost per unit per year
    beta     fill-rate target (share of units served from stock)
    alpha    cycle service level (share of cycles without a stockout)

Policies (standard textbook policies, see docs/replenishment.md):

    (s, Q)     continuous review, order a fixed Q when position <= s
    (s, S)     continuous review min-max, order up to S when position <= s
    (R, S)     periodic review, every R days order up to S
    cover      rule of thumb min-max in days of cover (the baseline to beat)

Safety stock is set from a fill-rate target with the normal loss function, or
from the empirical distribution of past demand over the protection interval
(distribution-free, needed for lumpy demand where the normal assumption fails).
"""

from __future__ import annotations

from statistics import NormalDist

import numpy as np

_N = NormalDist()
SQRT2PI = np.sqrt(2 * np.pi)

# Syntetos-Boylan-Croston demand classes
ADI_CUT = 1.32   # average inter-demand interval (days between non-zero demands)
CV2_CUT = 0.49   # squared coefficient of variation of non-zero demand sizes


# ------------------------------------------------------------------ normal maths
def ncdf(x) -> np.ndarray:
    """Standard normal CDF, vectorised (Abramowitz-Stegun 7.1.26, |error| < 1.5e-7)."""
    x = np.asarray(x, dtype=float)
    z = np.abs(x) / np.sqrt(2)
    t = 1 / (1 + 0.3275911 * z)
    poly = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))))
    erf = 1 - poly * np.exp(-z * z)
    return 0.5 * (1 + np.sign(x) * erf)


def normal_loss(k) -> np.ndarray:
    """Standard normal loss G(k) = E[(Z - k)+] = phi(k) - k (1 - Phi(k))."""
    k = np.asarray(k, dtype=float)
    return np.exp(-0.5 * k * k) / SQRT2PI - k * (1 - ncdf(k))


def k_for_cycle_service(alpha: float) -> float:
    """Safety factor k with P(demand over W <= mean + k sigma) = alpha."""
    if not 0 < alpha < 1:
        raise ValueError("service level must be between 0 and 1")
    return _N.inv_cdf(alpha)


def expected_shortage_target(beta: float, q, lost_sales: bool = True) -> np.ndarray:
    """Units short per replenishment cycle that still meets fill rate beta.

    Backorders: ESC = (1 - beta) Q. Lost sales: ESC = (1 - beta) / beta * Q,
    because lost units are never re-ordered (Silver, Pyke & Thomas, ch. 7).
    """
    if not 0 < beta < 1:
        raise ValueError("fill rate must be between 0 and 1")
    q = np.asarray(q, dtype=float)
    return (1 - beta) / beta * q if lost_sales else (1 - beta) * q


def k_for_fill_rate(beta: float, q, sigma_w, lost_sales: bool = True,
                    lo: float = -3.0, hi: float = 6.0) -> np.ndarray:
    """Safety factor k solving sigma_W * G(k) = ESC target, by bisection (vectorised).

    G is strictly decreasing, so 60 halvings give k to ~1e-17 of the bracket.
    """
    q, sigma_w = np.broadcast_arrays(np.asarray(q, float), np.asarray(sigma_w, float))
    target = expected_shortage_target(beta, q, lost_sales) / np.where(sigma_w > 0, sigma_w, np.nan)
    a = np.full(q.shape, lo)
    b = np.full(q.shape, hi)
    for _ in range(60):
        m = (a + b) / 2
        too_low = normal_loss(m) > target      # still short too much -> raise k
        a = np.where(too_low, m, a)
        b = np.where(too_low, b, m)
    k = (a + b) / 2
    return np.where(np.isnan(target), 0.0, k)


def sigma_over_interval(sigma_d, d, w, sigma_l=0.0) -> np.ndarray:
    """sd of demand over W days with uncertain lead time: sqrt(W sigma_d^2 + d^2 sigma_L^2)."""
    sigma_d, d, w = (np.asarray(v, float) for v in (sigma_d, d, w))
    return np.sqrt(w * sigma_d ** 2 + (d * sigma_l) ** 2)


# ------------------------------------------------------------------- order size
def eoq(annual_demand, order_cost, unit_cost, holding_rate=0.25) -> np.ndarray:
    """Economic order quantity sqrt(2 D K / h), h = holding_rate * unit_cost per year."""
    annual_demand = np.asarray(annual_demand, float)
    h = np.asarray(holding_rate, float) * np.asarray(unit_cost, float)
    return np.sqrt(2 * np.maximum(annual_demand, 0) * order_cost / h)


def eoq_cost(q, annual_demand, order_cost, unit_cost, holding_rate=0.25) -> np.ndarray:
    """Ordering plus cycle-stock holding cost per year for order size q: D K / q + h q / 2."""
    q = np.maximum(np.asarray(q, float), 1e-9)
    return annual_demand * order_cost / q + holding_rate * unit_cost * q / 2


def round_order(qty, pack_size: float = 1, moq: float = 0) -> np.ndarray:
    """Round a wanted quantity up to whole packs and at least the minimum order quantity."""
    qty = np.asarray(qty, float)
    out = np.where(qty > 0, np.ceil(qty / pack_size - 1e-9) * pack_size, 0.0)
    return np.where(out > 0, np.maximum(out, moq), 0.0)


def critical_ratio(underage_cost: float, overage_cost: float) -> float:
    """Newsvendor optimal service level Cu / (Cu + Co): what a stockout costs vs a leftover."""
    return underage_cost / (underage_cost + overage_cost)


# ------------------------------------------------------------ forecasting level
def croston_sba(y: np.ndarray, alpha: float = 0.1) -> np.ndarray:
    """Syntetos-Boylan approximation of Croston's method, causal, vectorised over rows.

    y: (series, days). Returns the per-day demand rate known at the end of each
    day: (1 - alpha/2) * z / p, with z the smoothed non-zero size and p the
    smoothed interval between non-zero demands.
    """
    y = np.asarray(y, float)
    n, t = y.shape
    out = np.zeros_like(y)
    z = np.full(n, np.nan)
    p = np.full(n, np.nan)
    gap = np.ones(n)
    for j in range(t):
        hit = y[:, j] > 0
        first = hit & np.isnan(z)
        z = np.where(first, y[:, j], z)
        p = np.where(first, gap, p)
        upd = hit & ~first
        z = np.where(upd, z + alpha * (y[:, j] - z), z)
        p = np.where(upd, p + alpha * (gap - p), p)
        gap = np.where(hit, 1.0, gap + 1)
        out[:, j] = np.where(np.isnan(z), 0.0, (1 - alpha / 2) * z / p)
    return out


def rolling_mean(y: np.ndarray, window: int) -> np.ndarray:
    """Causal trailing mean over `window` days (shorter at the start), per row."""
    c = np.cumsum(np.pad(y, ((0, 0), (1, 0))), axis=1)
    idx = np.arange(1, y.shape[1] + 1)
    lo = np.maximum(idx - window, 0)
    return (c[:, idx] - c[:, lo]) / (idx - lo)


def demand_class(y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """ADI, CV^2 of non-zero sizes and the SBC class per row of y (series, days).

    smooth: ADI < 1.32 and CV2 < 0.49   erratic: ADI < 1.32, CV2 >= 0.49
    intermittent: ADI >= 1.32, CV2 < 0.49   lumpy: both high
    """
    y = np.asarray(y, float)
    nz = y > 0
    cnt = nz.sum(axis=1)
    adi = np.where(cnt > 0, y.shape[1] / np.maximum(cnt, 1), np.inf)
    m = np.where(nz, y, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = m.sum(axis=1) / cnt
        cv2 = ((m - mean[:, None]) ** 2 * nz).sum(axis=1) / cnt / mean ** 2
    cv2 = np.nan_to_num(cv2, nan=0.0)
    cls = np.where(adi < ADI_CUT, np.where(cv2 < CV2_CUT, "smooth", "erratic"),
                   np.where(cv2 < CV2_CUT, "intermittent", "lumpy"))
    return adi, cv2, cls


def abc_xyz(value: np.ndarray, cv: np.ndarray, a_cut: float = 0.8, b_cut: float = 0.95,
            x_cut: float = 0.5, y_cut: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """ABC by cumulative share of value (80/15/5) and XYZ by coefficient of variation."""
    value = np.asarray(value, float)
    order = np.argsort(-value, kind="stable")
    v = value[order]
    before = (np.cumsum(v) - v) / max(v.sum(), 1e-12)   # share of value held by bigger items
    abc = np.empty(len(value), dtype=object)
    abc[order] = np.where(before < a_cut, "A", np.where(before < b_cut, "B", "C"))
    xyz = np.where(cv <= x_cut, "X", np.where(cv <= y_cut, "Y", "Z"))
    return abc.astype(str), xyz


# ---------------------------------------------------------- empirical (no normal)
def empirical_level(samples: np.ndarray, beta: float, q, lost_sales: bool = True) -> np.ndarray:
    """Smallest S with E[(D - S)+] <= ESC target, D drawn from each row of samples.

    samples: (series, draws) of demand over the protection interval. This is the
    fill-rate rule without assuming a distribution; with lumpy demand it puts
    stock where the real tail is instead of where a bell curve says it is.
    """
    samples = np.asarray(samples, float)
    target = expected_shortage_target(beta, q, lost_sales)
    target = np.broadcast_to(target, samples.shape[:1])
    lo = np.zeros(samples.shape[0])
    hi = np.nanmax(np.where(np.isnan(samples), 0, samples), axis=1) + 1
    valid = np.maximum((~np.isnan(samples)).sum(axis=1), 1)
    filled = np.nan_to_num(samples, nan=-np.inf)
    for _ in range(50):
        m = (lo + hi) / 2
        esc = np.maximum(filled - m[:, None], 0).sum(axis=1) / valid
        short = esc > target
        lo = np.where(short, m, lo)
        hi = np.where(short, hi, m)
    return hi
