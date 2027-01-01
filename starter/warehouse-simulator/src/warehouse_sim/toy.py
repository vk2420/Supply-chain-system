"""A STAND-IN, not the simulator. It exists so the tools, the checks and the comparison run on day one.

Two picking areas, robots that bring items, one packing step. Each robot belongs to an area, and the only decision is
to send one robot to the other area. There is no floor map, no rack, no distance and no traffic: those are yours to
build. Replace it in ``__init__.py`` when your own simulator passes ``sim-check``.

Every speed and cost below is made up.
"""

from __future__ import annotations

import heapq

import numpy as np

from .scenarios import Scenario

DAY = 720                            # minutes
AREAS = ["A", "B"]
CUTOFFS = [360, 720]                 # an order is due at the first cut-off at least LEAD minutes after it arrives
LEAD = 90
ORDERS_PER_HOUR = {"A": 36.0, "B": 24.0}        # averages, known to everyone
PICK_MINUTES, PACK_MINUTES = 6.5, 2.3
MACHINE_PACKERS = 3                  # when there are no people
TRAVEL = 10                          # minutes a robot is away when it changes area
COST = {"robot_hour": 4.0, "person_hour": 20.0, "robot_move": 2.0}


class ToyWarehouse:
    def reset(self, s: Scenario) -> None:
        self.s, self.now, self.moves = s, 0, 0
        self.orders = _orders(s.seed)
        if s.other_future_after is not None:
            cut = s.other_future_after
            self.orders = [o for o in self.orders if o["at"] < cut] + [o for o in _orders(s.seed + 500_000) if o["at"] >= cut]
        rng = np.random.default_rng([s.seed, 2])
        half = round(s.robots * ORDERS_PER_HOUR["A"] / sum(ORDERS_PER_HOUR.values()))
        self.area = ["A"] * half + ["B"] * (s.robots - half)
        self.free_at = [0.0] * s.robots
        # one robot breaks down for one to three hours
        self.down = (int(rng.integers(s.robots)), *np.cumsum([rng.integers(60, 480), rng.integers(60, 181)]).tolist())
        self.queue: dict[str, list] = {a: [] for a in AREAS}
        self.pack_queue: list = []
        self.picking: list = []                          # (ready at, order number)
        self.packer_free = [0.0] * (s.people or MACHINE_PACKERS)
        self.done: dict[int, float] = {}
        self.next = 0

    # -- what a manager may see ------------------------------------------------------------------------------------
    def state(self) -> dict:
        finished = [i for i, t in self.done.items() if t <= self.now]
        return {
            "minute": self.now, "minutes_left": DAY - self.now,
            "orders_arrived": self.next, "orders_completed": len(finished),
            "areas": [{"area": a, "orders_waiting": len(self.queue[a]), "robots": self.area.count(a),
                       "robots_broken": sum(self.area[r] == a and self._broken(r, self.now) for r in range(self.s.robots)),
                       "usual_orders_per_hour": ORDERS_PER_HOUR[a]} for a in AREAS],
            "packing": {"orders_waiting": len(self.pack_queue), "people": self.s.people,
                        "machines": 0 if self.s.people else MACHINE_PACKERS},
            "next_cutoff_minute": next((c for c in CUTOFFS if c > self.now), None),
        }

    def options(self) -> list[dict]:
        """Orders still waiting in two hours, with and without the move, if demand runs at its usual average."""
        out = []
        for a, b in (("A", "B"), ("B", "A")):
            if self.area.count(a) > 1 and self.now < DAY:
                gain = self._left({}) - self._left({a: -1, b: 1})
                out.append({"id": f"move-robot-{a}-{b}", "action": {"type": "move_robot", "from": a, "to": b},
                            "orders_gained_estimate": round(gain, 1), "cost": COST["robot_move"]})
        return out

    def _left(self, change: dict[str, int], hours: float = 2.0) -> float:
        hours, left = min(hours, (DAY - self.now) / 60), 0.0
        for a in AREAS:
            broken = sum(self.area[r] == a and self._broken(r, self.now) for r in range(self.s.robots))
            robot_hours = (self.area.count(a) - broken) * hours
            extra = change.get(a, 0)
            robot_hours += extra * (max(hours - TRAVEL / 60, 0) if extra > 0 else hours)
            left += max(len(self.queue[a]) + ORDERS_PER_HOUR[a] * hours - robot_hours * 60 / PICK_MINUTES, 0)
        return left

    # -- what a manager may do -------------------------------------------------------------------------------------
    def act(self, action: dict) -> dict:
        if not any(action == o["action"] for o in self.options()):
            return {"applied": False, "reason": "not one of the allowed actions now"}
        mine = [r for r in range(self.s.robots) if self.area[r] == action["from"]]
        r = min(mine, key=lambda r: (self._broken(r, self.now), self.free_at[r]))    # a working one, free soonest
        self.area[r] = action["to"]
        self.free_at[r] = max(self.free_at[r], self.now) + TRAVEL
        self.moves += 1
        return {"applied": True, "reason": ""}

    def advance(self, minutes: int) -> None:
        for _ in range(min(minutes, DAY - self.now)):
            self._minute()
            self.now += 1

    @property
    def over(self) -> bool:
        return self.now >= DAY

    def result(self) -> dict:
        finished = {i: t for i, t in self.done.items() if t <= DAY}
        wait = [min(finished.get(i, DAY), DAY) - o["at"] for i, o in enumerate(self.orders)]
        cost = {"robots": self.s.robots * DAY / 60 * COST["robot_hour"], "people": self.s.people * DAY / 60 * COST["person_hour"],
                "robot_moves": self.moves * COST["robot_move"]}
        return {
            "orders_arrived": len(self.orders), "orders_completed": len(finished), "orders_unfinished": len(self.orders) - len(finished),
            "orders_on_time": sum(t <= self.orders[i]["due"] for i, t in finished.items()),
            # an unfinished order has waited at least until the end of the day, so a bad run cannot look fast
            "wait_minutes_median": round(float(np.median(wait)), 1), "wait_minutes_slowest_5pct": round(float(np.percentile(wait, 95)), 1),
            "cost": cost, "cost_total": sum(cost.values()),
        }

    # -- one minute ------------------------------------------------------------------------------------------------
    def _broken(self, r: int, t: float) -> bool:
        return r == self.down[0] and self.down[1] <= t < self.down[2]

    def _minute(self) -> None:
        t = self.now
        while self.next < len(self.orders) and self.orders[self.next]["at"] <= t:
            o = self.orders[self.next]
            heapq.heappush(self.queue[o["area"]], (o["due"], self.next))       # fixed rule: earliest cut-off first
            self.next += 1
        for r in range(self.s.robots):
            q = self.queue[self.area[r]]
            if q and self.free_at[r] <= t and not self._broken(r, t):
                _, i = heapq.heappop(q)
                self.free_at[r] = max(self.free_at[r], t) + self.orders[i]["pick"]
                heapq.heappush(self.picking, (self.free_at[r], i))
        while self.picking and self.picking[0][0] <= t:
            _, i = heapq.heappop(self.picking)
            heapq.heappush(self.pack_queue, (self.orders[i]["due"], i))
        for p in range(len(self.packer_free)):
            if self.pack_queue and self.packer_free[p] <= t:
                _, i = heapq.heappop(self.pack_queue)
                self.packer_free[p] = max(self.packer_free[p], t) + self.orders[i]["pack"]
                self.done[i] = self.packer_free[p]


def _orders(seed: int) -> list[dict]:
    """Everything random about an order is drawn here, before anybody decides anything, so every manager gets the same day."""
    rng = np.random.default_rng([seed, 1])
    busy, start = AREAS[rng.integers(2)], int(rng.integers(60, 420))           # a rush of two hours in one area
    out = []
    for a in AREAS:
        rate = np.full(DAY - LEAD, ORDERS_PER_HOUR[a] / 60 * rng.lognormal(0, 0.08))
        if a == busy:
            rate[start:start + 120] *= 1.7
        for t in np.repeat(np.arange(DAY - LEAD), rng.poisson(rate)):
            out.append({"at": int(t), "area": a, "due": next(c for c in CUTOFFS if c >= t + LEAD),
                        "pick": float(rng.gamma(4, PICK_MINUTES / 4)), "pack": float(rng.gamma(4, PACK_MINUTES / 4))})
    return sorted(out, key=lambda o: o["at"])
