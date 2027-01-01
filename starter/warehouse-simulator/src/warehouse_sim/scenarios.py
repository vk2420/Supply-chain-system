"""Named days. ``practice-001`` to ``practice-200`` are for tuning, ``test-001`` to ``test-030`` only for the final score."""

from __future__ import annotations

import re
from dataclasses import dataclass

PRACTICE_DAYS, TEST_DAYS = 200, 30


@dataclass(frozen=True)
class Scenario:
    name: str
    seed: int
    robots: int = 8
    people: int = 3                  # 0 = robots only: packing is then done by machines
    other_future_after: int | None = None   # only for the "can it see the future" check: demand after this minute is redrawn


def get(name: str, robots: int = 8, people: int = 3) -> Scenario:
    m = re.fullmatch(r"(practice|test)-(\d{3})", name)
    limit = {"practice": PRACTICE_DAYS, "test": TEST_DAYS}[m[1]] if m else 0
    if not m or not 1 <= int(m[2]) <= limit:
        raise ValueError(f"no day called {name!r}: use practice-001 to practice-{PRACTICE_DAYS:03d} or test-001 to test-{TEST_DAYS:03d}")
    return Scenario(name, (1_000_000 if m[1] == "test" else 0) + int(m[2]), robots, people)


def days(kind: str, n: int) -> list[str]:
    limit = {"practice": PRACTICE_DAYS, "test": TEST_DAYS}[kind]
    if not 1 <= n <= limit:
        raise ValueError(f"{kind} days: 1 to {limit}")
    return [f"{kind}-{i:03d}" for i in range(1, n + 1)]
