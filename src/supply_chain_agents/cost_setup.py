"""Setup questions for the cost-to-serve engine.

Code owns the question list, the order, the allowed answers and the checks.
An assistant may ask a question in its own words and explain it, but an answer
only counts once ``SetupProfile.answer`` has accepted it. The saved profile
decides which calculation runs, so the same answers always give the same cost.

"Don't know" is always allowed. The engine then reports the cost as missing;
it never fills the gap silently.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import workspace

FILE = "cost_setup.json"
UNKNOWN = "unknown"
UNKNOWN_WORDS = {"unknown", "don't know", "dont know", "do not know", "not sure", "?"}


@dataclass(frozen=True)
class Question:
    id: str
    group: str
    text: str
    kind: str = "number"  # choice | number | share | text
    options: dict[str, str] = field(default_factory=dict)
    help: str = ""
    example: Any = None  # example rate, used only when a run asks for examples
    minimum: float = 0.0
    above_minimum: bool = False  # the value must be greater than minimum, not equal
    when: Callable[[dict], bool] = lambda a: True


def _door(a: dict) -> bool:
    return a.get("destinations") in ("door", "both")


def _store(a: dict) -> bool:
    return a.get("destinations") in ("store", "both")


def _own_warehouse(a: dict) -> bool:
    return a.get("warehouse_paid") == "own"


def _operator(a: dict) -> bool:
    return a.get("warehouse_paid") == "operator"


def _service(*names: str) -> Callable[[dict], bool]:
    return lambda a: _door(a) and a.get("home_services") in (*names, "both")


Q = Question
QUESTIONS: list[Question] = [
    Q("business", "1. Business", "What do you run?", "choice",
      {"warehouse": "A warehouse", "quick_commerce": "A quick commerce brand or dark stores"},
      "Changes the wording of the report, never the maths."),
    Q("destinations", "2. Destinations", "Where do your orders go?", "choice",
      {"door": "To the customer's door", "store": "To stores", "both": "Both"},
      "Decides which delivery calculation runs."),
    Q("mix_source", "3. Mix", "How do we tell door orders from store orders?", "choice",
      {"order_file": "A destination column in the order file",
       "per_product": "A door_share column per product in the product file",
       "one_split": "One split for everything"},
      "The order file is the most accurate, because nothing has to be guessed.",
      when=lambda a: a.get("destinations") == "both"),
    Q("door_share", "3. Mix", "What share of units goes to the customer's door?", "share", example=0.5,
      help="A share from 0 to 1, or a percentage such as 70%.",
      when=lambda a: a.get("destinations") == "both" and a.get("mix_source") == "one_split"),
    Q("door_delivery", "4. Delivery", "Who delivers to the customer's door?", "choice",
      {"own_van": "Own or hired vans, paid per day", "courier": "A courier charging per parcel",
       "app_fee": "The selling app, for a fee"}, when=_door),
    Q("courier_pricing", "4. Delivery", "How does the courier charge?", "choice",
      {"card": "By weight and distance", "flat": "One price for every parcel"},
      "By weight and distance needs a price card: type one, or learn it from past charges with `sca cost courier`.",
      when=lambda a: _door(a) and a.get("door_delivery") == "courier"),
    Q("store_delivery", "4. Delivery", "Who delivers to stores?", "choice",
      {"truck": "A truck paid per trip or per day, own or hired", "per_pallet": "A transporter charging per pallet"},
      when=_store),
    Q("home_services", "5. Work at the door", "Do any products need two people to deliver, or assembly at home?",
      "choice", {"none": "No", "two_person": "Two-person delivery", "assembly": "Assembly at home", "both": "Both"},
      "The product file says which products: columns two_person (yes/no) and assembly_minutes.", when=_door),
    Q("warehouse_paid", "6. Warehouse", "How do you pay for the warehouse?", "choice",
      {"own": "Own staff and rent", "operator": "An outside operator charging per order and unit"}),
    Q("currency", "7. Rates", "Which currency are your costs in?", "text", example="money units",
      help="Used as a label only. Give every rate in this one currency."),
    Q("wage_per_hour", "7. Rates", "What does one warehouse hour cost you, all in?", example=12.0,
      help="Pay plus benefits, housing and insurance. Paid breaks belong in the next answer.", when=_own_warehouse),
    Q("productive_share", "7. Rates", "What share of paid warehouse time is real work on orders?", "share",
      example=0.85, above_minimum=True, help="Hours worked on orders divided by hours paid, from last month. Breaks, waiting and "
      "cleaning are the rest. Passing last month's wages to `sca cost run --wages-bill` works it out.",
      when=_own_warehouse),
    Q("door_minutes_per_unit", "7. Rates", "How many warehouse minutes does one unit take for a door order?",
      example=4.0, help="Receiving to loading. A door_minutes column in the product file overrides it.",
      when=lambda a: _own_warehouse(a) and _door(a)),
    Q("door_minutes_per_order", "7. Rates", "How many extra minutes does each door order take, whatever its size?",
      example=3.0, help="Paperwork, packing bench, labelling.", when=lambda a: _own_warehouse(a) and _door(a)),
    Q("store_minutes_per_unit", "7. Rates", "How many warehouse minutes does one unit take for a store order?",
      example=2.0, help="Usually less than a door order, because units move in cases. "
      "A store_minutes column in the product file overrides it.", when=lambda a: _own_warehouse(a) and _store(a)),
    Q("operator_fee_per_order", "7. Rates", "What does the operator charge per order?", example=1.5, when=_operator),
    Q("operator_fee_per_unit", "7. Rates", "What does the operator charge per unit?", example=0.4, when=_operator),
    Q("rent_per_pallet_day", "7. Rates", "What does one pallet space cost per day?", example=0.5,
      help="Monthly rent and utilities, divided by pallet spaces, divided by 30."),
    Q("holding_rate", "7. Rates", "What does it cost a year to tie up money in stock?", "share", example=0.25,
      help="Interest, insurance, damage and ageing, as a share of product cost. 20 to 30% is a common range."),
    Q("packaging_per_order", "7. Rates", "What does packaging cost per door order?", example=0.8, when=_door),
    Q("van_cost_per_day", "7. Rates", "What does one delivery van cost per day?", example=400.0,
      help="Driver, fuel, rent or lease, insurance.", when=lambda a: _door(a) and a.get("door_delivery") == "own_van"),
    Q("drops_per_van", "7. Rates", "How many drops does a van make in a day?", example=40.0, above_minimum=True,
      help="Count every stop, failed ones too. Only used when the order file has no route_id column.",
      when=lambda a: _door(a) and a.get("door_delivery") == "own_van"),
    Q("van_hours", "7. Rates", "How many hours is a van out in a day?", example=9.0, above_minimum=True,
      help="With the next answer, lets far drops and long stops carry more of the van. If unknown, every drop on a "
      "route counts the same.", when=lambda a: _door(a) and a.get("door_delivery") == "own_van"),
    Q("stop_minutes", "7. Rates", "How many minutes does a van stand still at a normal drop?", example=5.0,
      help="Parking to leaving, without driving and without assembly.",
      when=lambda a: _door(a) and a.get("door_delivery") == "own_van"),
    Q("courier_per_parcel", "7. Rates", "What does the courier charge per order?", example=6.0,
      when=lambda a: _door(a) and a.get("door_delivery") == "courier" and a.get("courier_pricing") == "flat"),
    Q("app_fee_per_order", "7. Rates", "What fixed fee does the app charge per order?", example=2.0,
      help="Answer 0 if there is none.", when=lambda a: _door(a) and a.get("door_delivery") == "app_fee"),
    Q("app_fee_share", "7. Rates", "What share of the sale does the app keep?", "share", example=0.2,
      help="Answer 0 if there is none. Needs a revenue column in the order file.",
      when=lambda a: _door(a) and a.get("door_delivery") == "app_fee"),
    Q("truck_cost_per_trip", "7. Rates", "What does one truck trip to stores cost?", example=600.0,
      when=lambda a: _store(a) and a.get("store_delivery") == "truck"),
    Q("pallets_per_trip", "7. Rates", "How many pallets does a truck carry on an average trip?", example=12.0,
      above_minimum=True, help="What it really carries, not what fits. Only used without a route_id column.",
      when=lambda a: _store(a) and a.get("store_delivery") == "truck"),
    Q("trip_hours", "7. Rates", "How many hours does a truck trip take?", example=8.0, above_minimum=True,
      when=lambda a: _store(a) and a.get("store_delivery") == "truck"),
    Q("unload_minutes_per_stop", "7. Rates", "How many minutes does unloading take at one store?", example=45.0,
      help="This part of the truck is charged to that store. The rest is shared by space.",
      when=lambda a: _store(a) and a.get("store_delivery") == "truck"),
    Q("cost_per_pallet", "7. Rates", "What does the transporter charge per pallet?", example=25.0,
      when=lambda a: _store(a) and a.get("store_delivery") == "per_pallet"),
    Q("two_person_cost_per_drop", "7. Rates", "What does the second person add per drop?", example=6.0,
      when=_service("two_person")),
    Q("assembly_cost_per_hour", "7. Rates", "What does one hour of assembly at home cost?", example=15.0,
      when=_service("assembly")),
    Q("door_failed_share", "8. Failed deliveries", "What share of door deliveries needs another trip?", "share",
      example=0.05, help="Customer not home, wrong address, damage or return.",
      when=lambda a: _door(a) and a.get("door_delivery") != "app_fee"),
    Q("store_failed_share", "8. Failed deliveries", "What share of store deliveries needs another trip?", "share",
      example=0.01, when=_store),
    Q("goal", "9. Goal", "What do you want to fix first?", "choice",
      {"losing_orders": "Orders that lose money", "drops_per_van": "Drops per route", "truck_fill": "Truck fill",
       "delivery_frequency": "Delivery frequency"},
      "Decides what the report shows first. Delivery frequency is not calculated yet."),
]
del Q
BY_ID = {q.id: q for q in QUESTIONS}


def _parse(q: Question, value: Any) -> Any:
    text = str(value).strip()
    if text.lower() in UNKNOWN_WORDS:
        if q.id in STRUCTURAL:
            raise ValueError(f"{q.id} decides which calculation runs, so it needs one of: {', '.join(q.options)}")
        return UNKNOWN
    if q.kind == "choice":
        for key, label in q.options.items():
            if text.lower() in (key, label.lower()):
                return key
        raise ValueError(f"'{text}' is not an answer to '{q.id}'. Choose one of: {', '.join(q.options)}")
    if q.kind == "text":
        if not text:
            raise ValueError(f"'{q.id}' is empty")
        return text
    percent = text.endswith("%")
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(text.rstrip("%").replace(",", ""))
    except ValueError:
        raise ValueError(f"'{text}' is not a number, which '{q.id}' needs. Say 'unknown' if you do not know it") from None
    if percent:
        if q.kind != "share":
            raise ValueError(f"'{q.id}' is an amount, not a percentage")
        number /= 100
    if not math.isfinite(number):
        raise ValueError(f"'{q.id}' must be a finite number")
    if q.kind == "share" and not 0 <= number <= 1:
        raise ValueError(f"'{q.id}' is a share from 0 to 1, or a percentage such as 5%. Got {text}")
    if number < q.minimum or (q.above_minimum and number == q.minimum):
        raise ValueError(f"'{q.id}' must be {'more than' if q.above_minimum else 'at least'} {q.minimum:g}. Got {text}")
    return number


# answers that pick the calculation: there is no result without them
STRUCTURAL = {"business", "destinations", "mix_source", "door_delivery", "courier_pricing", "store_delivery",
              "home_services", "warehouse_paid", "goal"}


@dataclass
class SetupProfile:
    answers: dict[str, Any] = field(default_factory=dict)

    # -------------------------------------------------------- questions
    def active(self) -> list[Question]:
        """Questions that apply to the answers so far, in the order they are asked."""
        live: dict[str, Any] = {}
        out = []
        for q in QUESTIONS:
            if q.when(live):
                out.append(q)
                if q.id in self.answers:
                    live[q.id] = self.answers[q.id]
        return out

    def next_question(self) -> Question | None:
        return next((q for q in self.active() if q.id not in self.answers), None)

    def answer(self, question_id: str, value: Any) -> Any:
        """Check and store one answer. Raises ValueError with the reason when it cannot be used."""
        q = BY_ID.get(question_id)
        if q is None:
            raise ValueError(f"unknown question '{question_id}'")
        if q not in self.active():
            raise ValueError(f"'{question_id}' does not apply to the answers so far")
        self.answers[question_id] = _parse(q, value)
        return self.answers[question_id]

    # -------------------------------------------------------- what the engine reads
    def get(self, question_id: str) -> Any:
        """The answer, or None when it is unknown, unanswered or does not apply."""
        if question_id not in {q.id for q in self.active()}:
            return None
        v = self.answers.get(question_id)
        return None if v == UNKNOWN else v

    def unanswered(self) -> list[str]:
        return [q.id for q in self.active() if q.id not in self.answers]

    def unknown(self) -> list[str]:
        return [q.id for q in self.active() if self.answers.get(q.id) == UNKNOWN]

    def with_examples(self) -> tuple["SetupProfile", list[str]]:
        """A copy with example rates in place of unknown and unanswered ones, and the list of what was filled."""
        out = SetupProfile(dict(self.answers))
        filled = []
        for q in self.active():
            if q.example is not None and out.answers.get(q.id, UNKNOWN) == UNKNOWN:
                out.answers[q.id] = q.example
                filled.append(q.id)
        return out, filled

    # -------------------------------------------------------- file
    @classmethod
    def load(cls, path: Path | None = None) -> "SetupProfile":
        p = path or workspace.path(FILE)
        if not p.exists():
            return cls()
        raw = json.loads(p.read_text())
        # a hand-edited file goes through the same checks as a typed answer
        out = cls()
        for q in QUESTIONS:
            if q.id in raw:
                try:
                    out.answers[q.id] = _parse(q, raw[q.id])
                except ValueError as e:
                    raise ValueError(f"{p}: {e}") from None
        return out

    def save(self, path: Path | None = None) -> Path:
        p = path or workspace.path(FILE)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.answers, indent=2))
        return p


def describe(q: Question) -> dict:
    out = {"id": q.id, "group": q.group, "question": q.text, "kind": q.kind}
    if q.options:
        out["allowed_answers"] = q.options
    if q.help:
        out["help"] = q.help
    out["unknown_allowed"] = q.id not in STRUCTURAL
    return out
