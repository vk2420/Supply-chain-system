"""Synthetic warehouse generator.

Builds a fictional distribution centre ("DC-01") with departments, SKU classes,
activities, a worker roster, daily volumes and a task log. The generator also
writes the hidden "true" minutes per unit, so you can check whether the
standards engine actually recovers them.

Nothing here comes from a real company. Every number is drawn from the
parameters below.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

ACTIVITIES = ["receiving", "putaway", "picking", "packing", "loading"]
INBOUND_ACTIVITIES = ["receiving", "putaway"]
OUTBOUND_ACTIVITIES = ["picking", "packing", "loading"]
SKU_CLASSES = ["small", "medium", "large", "bulky"]
DEPARTMENTS = ["Furniture", "Home Goods", "Bulky"]

# Base minutes per unit for a "medium" item, by activity.
BASE_MIN_PER_UNIT = {
    "receiving": 0.9,
    "putaway": 1.6,
    "picking": 2.2,
    "packing": 1.4,
    "loading": 0.8,
}
# How much harder each SKU class is than "medium".
CLASS_FACTOR = {"small": 0.35, "medium": 1.0, "large": 2.4, "bulky": 5.0}
# Department-level adjustments (layout, travel distance, packaging rules).
DEPT_FACTOR = {"Furniture": 1.10, "Home Goods": 0.90, "Bulky": 1.25}
# Share of each department's units by SKU class.
DEPT_MIX = {
    "Furniture": {"small": 0.05, "medium": 0.30, "large": 0.45, "bulky": 0.20},
    "Home Goods": {"small": 0.70, "medium": 0.25, "large": 0.05, "bulky": 0.00},
    "Bulky": {"small": 0.00, "medium": 0.10, "large": 0.30, "bulky": 0.60},
}
# Average daily outbound units by department.
DEPT_DAILY_UNITS = {"Furniture": 900, "Home Goods": 4200, "Bulky": 350}
# Day-of-week factor, Monday = 0.
DOW_FACTOR = [1.15, 1.05, 1.0, 1.0, 1.10, 0.80, 0.60]


@dataclass
class WarehouseConfig:
    site: str = "DC-01"
    days: int = 120
    start: str = "2026-01-05"
    workers: int = 130
    seed: int = 7
    task_sample_rate: float = 0.05  # share of volume that shows up as scanned tasks
    noise_sigma: float = 0.30  # task-level log-normal noise
    skill_sigma: float = 0.12  # worker-to-worker spread
    extra: dict = field(default_factory=dict)


def true_standards() -> pd.DataFrame:
    """The hidden truth: minutes per unit by activity, department and SKU class."""
    rows = []
    for a in ACTIVITIES:
        for d in DEPARTMENTS:
            for c in SKU_CLASSES:
                rows.append(
                    {
                        "activity": a,
                        "department": d,
                        "sku_class": c,
                        "true_min_per_unit": round(
                            BASE_MIN_PER_UNIT[a] * CLASS_FACTOR[c] * DEPT_FACTOR[d], 4
                        ),
                    }
                )
    return pd.DataFrame(rows)


def make_roster(cfg: WarehouseConfig, rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    for i in range(cfg.workers):
        primary = ACTIVITIES[i % len(ACTIVITIES)]
        others = [a for a in ACTIVITIES if a != primary]
        n_extra = rng.integers(0, 3)
        skills = [primary] + list(rng.choice(others, size=n_extra, replace=False))
        rows.append(
            {
                "worker_id": f"W{i + 1:03d}",
                "primary_activity": primary,
                "skills": ";".join(skills),
                "skill_factor": round(float(rng.lognormal(0, cfg.skill_sigma)), 3),
                "shift": "day" if i % 3 else "evening",
            }
        )
    return pd.DataFrame(rows)


def make_volumes(cfg: WarehouseConfig, rng: np.random.Generator) -> pd.DataFrame:
    dates = pd.date_range(cfg.start, periods=cfg.days, freq="D")
    rows = []
    for t, day in enumerate(dates):
        trend = 1.0 + 0.10 * t / max(cfg.days - 1, 1)
        dow = DOW_FACTOR[day.day_of_week]
        for d in DEPARTMENTS:
            level = DEPT_DAILY_UNITS[d] * trend * dow
            for c, share in DEPT_MIX[d].items():
                if share == 0:
                    continue
                out_units = rng.poisson(level * share * rng.lognormal(0, 0.08))
                in_units = rng.poisson(level * share * 1.02 * rng.lognormal(0, 0.15))
                rows.append(
                    {
                        "date": day.date().isoformat(),
                        "department": d,
                        "sku_class": c,
                        "inbound_units": int(in_units),
                        "outbound_units": int(out_units),
                    }
                )
    return pd.DataFrame(rows)


def make_task_log(
    cfg: WarehouseConfig,
    volumes: pd.DataFrame,
    roster: pd.DataFrame,
    truth: pd.DataFrame,
    rng: np.random.Generator,
) -> pd.DataFrame:
    truth_idx = truth.set_index(["activity", "department", "sku_class"])["true_min_per_unit"]
    by_activity = {
        a: roster[roster["skills"].str.contains(a)].reset_index(drop=True) for a in ACTIVITIES
    }
    rows = []
    # Mean-one log-normal noise so that E[minutes] = units * true * skill.
    mu = -0.5 * cfg.noise_sigma**2
    for v in volumes.itertuples(index=False):
        for a in ACTIVITIES:
            units_total = v.inbound_units if a in INBOUND_ACTIVITIES else v.outbound_units
            sampled = int(units_total * cfg.task_sample_rate)
            true = truth_idx[(a, v.department, v.sku_class)]
            pool = by_activity[a]
            while sampled > 0:
                batch = int(min(sampled, rng.integers(1, 41)))
                sampled -= batch
                w = pool.iloc[int(rng.integers(0, len(pool)))]
                minutes = batch * true * w.skill_factor * rng.lognormal(mu, cfg.noise_sigma)
                rows.append(
                    {
                        "date": v.date,
                        "worker_id": w.worker_id,
                        "activity": a,
                        "department": v.department,
                        "sku_class": v.sku_class,
                        "units": batch,
                        "minutes": round(float(minutes), 2),
                    }
                )
    return pd.DataFrame(rows)


def make_actual_shifts(volumes: pd.DataFrame, truth: pd.DataFrame, rng: np.random.Generator,
                       productive_hours: float = 6.8) -> pd.DataFrame:
    """How a typical site staffs today: last week's same-day need, plus a safety margin."""
    t = truth.set_index(["activity", "department", "sku_class"])["true_min_per_unit"]
    need = {}
    for v in volumes.itertuples(index=False):
        for a in ACTIVITIES:
            units = v.inbound_units if a in INBOUND_ACTIVITIES else v.outbound_units
            need[(v.date, a)] = need.get((v.date, a), 0.0) + units * t[(a, v.department, v.sku_class)] / 60
    dates = sorted(volumes["date"].unique())
    rows = []
    for i, d in enumerate(dates):
        ref = dates[i - 7] if i >= 7 else d
        for a in ACTIVITIES:
            fte = need[(ref, a)] / productive_hours
            rows.append({"date": d, "activity": a,
                         "headcount": int(round(fte * 1.08 * rng.lognormal(0, 0.06)))})
    return pd.DataFrame(rows)


def generate(cfg: WarehouseConfig | None = None) -> dict[str, pd.DataFrame]:
    cfg = cfg or WarehouseConfig()
    rng = np.random.default_rng(cfg.seed)
    truth = true_standards()
    roster = make_roster(cfg, rng)
    volumes = make_volumes(cfg, rng)
    tasks = make_task_log(cfg, volumes, roster, truth, rng)
    actual = make_actual_shifts(volumes, truth, rng)
    return {"truth": truth, "roster": roster, "volumes": volumes, "tasks": tasks, "actual_shifts": actual}


def write(data: dict[str, pd.DataFrame], out_dir: Path) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "activities.json").unlink(missing_ok=True)  # demo uses the default activities
    paths = {}
    names = {"truth": "hidden_true_standards.csv", "roster": "roster.csv",
             "volumes": "volumes.csv", "tasks": "task_log.csv",
             "actual_shifts": "actual_shifts.csv"}
    for key, df in data.items():
        p = out_dir / names[key]
        df.to_csv(p, index=False)
        paths[key] = str(p)
    return paths
