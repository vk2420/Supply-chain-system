"""Where the CSV files live. Defaults to ~/.supply-chain-agents, override with SCA_HOME."""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

REQUIRED = {
    "task_log.csv": ["date", "worker_id", "activity", "department", "sku_class", "units", "minutes"],
    "volumes.csv": ["date", "department", "sku_class", "inbound_units", "outbound_units"],
    "roster.csv": ["worker_id", "primary_activity", "skills", "skill_factor"],
}


def home() -> Path:
    return Path(os.environ.get("SCA_HOME", Path.home() / ".supply-chain-agents")).expanduser()


def path(name: str) -> Path:
    return home() / name


def load(name: str) -> pd.DataFrame:
    p = path(name)
    if not p.exists():
        raise FileNotFoundError(
            f"{p} not found. Run `sca generate` for a synthetic warehouse, "
            f"or put your own {name} in {home()} (see docs/data-format.md)."
        )
    return pd.read_csv(p)


def save(df: pd.DataFrame, name: str) -> Path:
    home().mkdir(parents=True, exist_ok=True)
    p = path(name)
    df.to_csv(p, index=False)
    return p


def calendar() -> pd.DataFrame | None:
    """Closed days, promotions and holidays (date, closed, event), if calendar.csv is there."""
    p = path("calendar.csv")
    return pd.read_csv(p, dtype=str) if p.exists() else None


DEFAULT_FLOWS = {"receiving": "inbound", "putaway": "inbound",
                 "picking": "outbound", "packing": "outbound", "loading": "outbound"}


def activity_flows() -> dict[str, str]:
    """Activity -> "inbound" or "outbound". Read from activities.json if present."""
    import json

    p = path("activities.json")
    if p.exists():
        return json.loads(p.read_text())
    return dict(DEFAULT_FLOWS)
