"""A pretend Sensex feed: the option moves half as much as the index. Drives the watcher through a whole day in tests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta

from stockresearch.adapters.http import SourceUnavailable
from stockresearch.domain.options import Candle, OptionRow, Quote

DAY = date(2026, 12, 23)  # a Wednesday
EXPIRY = date(2026, 12, 24)
BASE = 78000.0


class FakeOptions:
    name = "Fake"

    def __init__(self, path: Callable[[datetime], float], history: list[Candle] | None = None) -> None:
        self.path, self.history = path, history or []
        self.now = datetime.combine(DAY, datetime.min.time())
        self.down = False
        self.step = 1  # gap between strikes; 1 keeps the picked option at almost exactly 210
        self.spread = 0.5
        self.lot = 20

    def spot(self) -> float:
        if self.down:
            raise SourceUnavailable("feed is down")
        return round(self.path(self.now), 2)

    def _price(self, side: str, strike: float) -> float:
        move = (self.path(self.now) - strike) * 0.5
        return round(max(1.0, 210 + (move if side == "CALL" else -move)), 2)

    def candles(self, start: datetime, end: datetime) -> list[Candle]:
        return [c for c in self.history if start <= c.at <= end]

    def next_expiry(self, day: date) -> date:
        return EXPIRY

    def chain(self, expiry: date) -> list[OptionRow]:
        near = round(self.path(self.now) / self.step) * self.step
        return [OptionRow(f"S{k}{side[0]}E", side, k, self._price(side, k), 1000)
                for k in (near - self.step, near, near + self.step) for side in ("CALL", "PUT")]

    def quote(self, symbol: str) -> Quote:
        if self.down:
            raise SourceUnavailable("feed is down")
        p = self._price("CALL" if symbol.endswith("CE") else "PUT", float(symbol[1:-2]))
        return Quote(p, round(p + self.spread, 2))

    def quotes(self, symbols: list[str]) -> dict[str, Quote]:
        return {x: self.quote(x) for x in symbols}

    def option_minutes(self, expiry: date, low: float, high: float) -> list[dict]:
        return [{"symbol": "S78000CE", "side": "CALL", "strike": 78000, "minutes": [["t", 1, 2, 1, 2, 0, 0]]}]

    def lot_size(self, symbol: str) -> int:
        return self.lot


def full_day_history(level: float = BASE) -> list[Candle]:
    """All of yesterday, quiet, never below `level` - 10."""
    start = datetime.combine(DAY - timedelta(days=1), datetime.min.time()).replace(hour=9, minute=15)
    return [Candle(start + timedelta(minutes=i), level, level + 10, level - 10, level + (4 if i % 2 else -4)) for i in range(375)]


def flat_history(level: float = BASE) -> list[Candle]:
    """Yesterday afternoon: 60 quiet one-minute candles."""
    start = datetime.combine(DAY - timedelta(days=1), datetime.min.time()).replace(hour=14, minute=30)
    out = []
    for i in range(60):
        wobble = 4 if i % 2 else -4
        out.append(Candle(start + timedelta(minutes=i), level - wobble, level + 10, level - 10, level + wobble))
    return out
