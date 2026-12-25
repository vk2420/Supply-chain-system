"""Check an assistant's draft answer against the numbers the tools returned.

The instructions tell the assistant never to invent a number. This module turns
that rule into something that can fail: every number, date and id in a draft is
looked up in a ledger of recent tool calls, with no language model involved.

- ``unsupported``  the value was never returned by a tool
- ``misplaced``    the value exists, but not for the activity, SKU or store the
                   same clause names (picking's headcount quoted for packing)
- ``from_inputs``  the value was only ever passed *into* a tool, so it is an
                   assumption, not a result

What it does not do: it cannot force a client to call it, it cannot judge words
("comfortable", "risky"), and a wrong number passes if a tool happened to return
the same value and the clause names no known item.
"""

from __future__ import annotations

import functools
import inspect
import math
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

DATE = r"\d{4}-\d{2}-\d{2}"
ID = r"[A-Za-z]{2,}[-_]?\d[\w-]*|[A-Z][-_]?\d[\w-]*"
NUMBER = r"[-−+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
TOKEN = re.compile(rf"(?P<date>\b{DATE}\b)|(?P<id>(?<![\w.])(?:{ID}))|(?P<num>(?<![\d.,]){NUMBER})(?P<pct>\s?(?:%|percent\b|per cent\b))?")
LIST_MARKER = re.compile(r"^\s*(?:#+\s*)?\d+[.)]\s+")
CLAUSE = re.compile(r"(?<=[.;!?])\s+|,\s+|\s+(?:and|but|while|plus)\s+")


@dataclass
class _Bag:
    """Values seen in tool calls: numbers, plus dates and ids as text."""
    numbers: set[float] = field(default_factory=set)
    words: set[str] = field(default_factory=set)

    def add(self, x: Any) -> None:
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, str):
            for t in TOKEN.finditer(x):
                if t["num"] is None:
                    self.words.add(t[0].lower())
                else:
                    self.numbers.add(_number(t["num"]))
        elif isinstance(x, dict):
            for k, v in x.items():
                self.add(str(k))
                self.add(v)
        elif isinstance(x, (list, tuple, set)):
            for v in x:
                self.add(v)
        else:
            try:
                v = abs(float(x))
            except (TypeError, ValueError):
                self.add(str(x))
                return
            if math.isfinite(v):
                self.numbers.add(v)

    def has_number(self, text: str, pct: bool) -> bool:
        a = _number(text)
        decimals = len(text.partition(".")[2])
        # Rounding for display is fine (260.4 -> 260); turning 0.8 into 1 is not.
        tol = 0.5 * 10 ** -decimals + 1e-9 if decimals or a >= 10 else 1e-9
        return any(abs(v - a) <= tol or (pct and v <= 1.5 and abs(v * 100 - a) <= tol) for v in self.numbers)


def _number(text: str) -> float:
    return abs(float(text.replace(",", "").replace("−", "-")))


class Ledger:
    """The last ``size`` tool calls of this server process, kept in memory only."""

    def __init__(self, size: int = 50):
        self.calls: deque[tuple[str, dict, Any]] = deque(maxlen=size)

    def record(self, tool: str, arguments: dict, output: Any) -> None:
        self.calls.append((tool, arguments, output))

    def wrap(self, fn: Callable) -> Callable:
        """The same tool, with every successful call written to the ledger."""
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def recorded(*args, **kwargs):
            out = fn(*args, **kwargs)
            self.record(fn.__name__, dict(sig.bind(*args, **kwargs).arguments), out)
            return out

        return recorded

    def check(self, answer: str) -> dict:
        results, inputs = _Bag(), _Bag()
        entities: dict[str, _Bag] = {}
        for _, arguments, output in self.calls:
            inputs.add(arguments)
            results.add(output)
            _collect_entities(output, entities)
        names = [(re.compile(rf"(?<![\w-]){re.escape(n)}(?![\w-])"), bag) for n, bag in entities.items()]
        found: dict[str, list[dict]] = {"unsupported": [], "misplaced": [], "from_inputs": []}
        checked = 0
        for line in answer.splitlines():
            line = LIST_MARKER.sub("", line)
            for clause in [line] if "|" in line else CLAUSE.split(line):
                low = clause.lower()
                bags = [bag for pattern, bag in names if pattern.search(low)]
                for t in TOKEN.finditer(clause):
                    checked += 1
                    hit = {"value": t[0].strip(), "where": clause.strip()[:160]}
                    if not _in(results, t):
                        found["from_inputs" if _in(inputs, t) else "unsupported"].append(hit)
                    elif bags and t["num"] is not None and not any(_in(b, t) for b in bags):
                        found["misplaced"].append(hit)
        ok = not found["unsupported"] and not found["misplaced"]
        if ok:
            advice = "Every value was found in the tool results." if checked else "No numbers to check."
            if found["from_inputs"]:
                advice = "Say that the values in from_inputs are assumptions given to the tool, not results."
        else:
            advice = ("Do not send this draft. Remove each value listed, or call the tool that returns it, "
                      "then check again. Do not do the arithmetic yourself.")
        return {"ok": ok, "values_checked": checked, "tool_calls_compared": len(self.calls), **found, "advice": advice}


def _in(bag: _Bag, t: re.Match) -> bool:
    return bag.has_number(t["num"], bool(t["pct"])) if t["num"] is not None else t[0].lower() in bag.words


def _collect_entities(x: Any, out: dict[str, _Bag]) -> None:
    """Names (an activity, a SKU, a store) mapped to the values in the rows that carry them."""
    if isinstance(x, (list, tuple)):
        for v in x:
            _collect_entities(v, out)
    elif isinstance(x, dict):
        if not any(isinstance(v, (dict, list, tuple)) for v in x.values()):
            for v in x.values():
                if isinstance(v, str) and 2 < len(v) <= 40 and not re.fullmatch(DATE, v) and re.search("[A-Za-z]", v):
                    out.setdefault(v.lower(), _Bag()).add(x)
        for k, v in x.items():
            if isinstance(v, dict):
                out.setdefault(str(k).lower(), _Bag()).add(v)
            _collect_entities(v, out)
