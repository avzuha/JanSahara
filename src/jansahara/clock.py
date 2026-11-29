"""Simulated clock so a 41-day renewal cycle can be demoed in seconds.

WHY: the Continuity Engine acts at 30/21/14/7 days before a deadline. The date
is stored in the database so the dashboard and the agent always agree on "today".
"""
from __future__ import annotations

from datetime import date, timedelta

from .store import Store

KEY = "sim_date"
DEFAULT_START = date(2027, 5, 20)


class SimClock:
    def __init__(self, store: Store):
        self.store = store

    def today(self) -> date:
        v = self.store.kv_get(KEY)
        return date.fromisoformat(v) if v else DEFAULT_START

    def set(self, d: date) -> None:
        self.store.kv_set(KEY, d.isoformat())

    def advance_days(self, n: int = 1) -> date:
        d = self.today() + timedelta(days=n)
        self.set(d)
        return d
