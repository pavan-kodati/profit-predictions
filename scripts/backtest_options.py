"""Try the five strategies on real past Sensex minutes (free from Upstox, no key needed).

    python scripts/backtest_options.py 2026-01 2026-12

Past option prices are not free, so a near-the-money option is assumed to move half as much as the index: 10 points on the
option is 20 on the Sensex. One-minute candles hide the order of moves inside a minute, so two answers are printed: "worst"
assumes the stop came first whenever both were touched, "best" assumes the target did. The truth is in between.
"""

from __future__ import annotations

import json
import sys
import time as clock
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import requests  # noqa: E402

from stockresearch.domain import options as o  # noqa: E402

CACHE = ROOT / "data" / "sensex-history"
PLANS = [(10, 10), (20, 10), (20, 20), (40, 20), (60, 30)]  # option points: target, stop
COST = 1.35  # option points for a round trip: charges (about Rs 117 on 140 units) and half a point between buying and selling
UNITS = 140


def month(first: date) -> list[o.Candle]:
    path = CACHE / f"{first:%Y-%m}.json"
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    if not path.exists():
        url = f"https://api.upstox.com/v3/historical-candle/BSE_INDEX%7CSENSEX/minutes/1/{last}/{first}"
        r = requests.get(url, headers={"Accept": "application/json"}, timeout=60)
        r.raise_for_status()
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(r.json()["data"]["candles"]))
        clock.sleep(0.5)
    out = []
    for row in json.loads(path.read_text()):
        at = datetime.fromisoformat(row[0]).replace(tzinfo=None)
        if o.OPEN <= at.time() < o.CLOSE:
            out.append(o.Candle(at, *(float(x) for x in row[1:5])))
    return sorted(out, key=lambda c: c.at)


def outcome(future: list[o.Candle], entry: float, up: bool, target: float, stop: float, kind: str) -> float:
    """Option points won or lost before costs. `future` starts with the candle in which the trade was entered."""
    sign = 1 if up else -1
    for c in future:
        good = (c.high - entry if up else entry - c.low) >= 2 * target
        bad = (entry - c.low if up else c.high - entry) >= 2 * stop
        if good and (kind == "best" or not bad):
            return target
        if bad:
            return -stop
    return sign * (future[-1].close - entry) / 2


def run_days(days: list[list[o.Candle]]) -> dict:
    """The first day is only used as the day before."""
    found = defaultdict(list)
    for before, today in pairwise(days):
        day, joined, base = today[0].at.date(), [*before, *today], len(before)
        busy: dict[tuple, datetime] = {}
        waiting: list[tuple[o.Setup, str]] = []
        count: dict[str, int] = defaultdict(int)
        for i in range(base + 5, len(joined) - 1):
            now, seen = joined[i], joined[:i + 1]
            if now.at.time() >= datetime(2000, 1, 1, 15, 10).time():
                break
            market = o.market_type(seen, day)
            waiting = [(s, k) for s, k in waiting if s.expires > now.at + timedelta(minutes=1)]
            waiting += [(s, market) for s in o.find_setups(seen, day)]
            nxt, left = joined[i + 1], []
            for s, k in waiting:
                crossed = nxt.high > s.trigger if s.up else nxt.low < s.trigger
                broken = nxt.low < s.cancel if s.up else nxt.high > s.cancel
                if not crossed:
                    if not broken:
                        left.append((s, k))
                    continue
                if count[s.strategy] >= 10 or busy.get((s.strategy,), datetime.min) > nxt.at:
                    continue
                entry = max(s.trigger, nxt.open) if s.up else min(s.trigger, nxt.open)
                future = joined[i + 1:base + 360]
                if not future:
                    continue
                count[s.strategy] += 1
                busy[(s.strategy,)] = nxt.at + timedelta(minutes=10)
                for plan in PLANS:
                    pair = tuple(outcome(future, entry, s.up, *plan, kind) - COST for kind in ("worst", "best"))
                    found[s.strategy, plan].append((*pair, o.suits(s.strategy, k)))
            waiting = left
    return dict(found)


def main() -> None:
    first, last = (date.fromisoformat(x + "-01") for x in sys.argv[1:3])
    candles: list[o.Candle] = []
    while first <= last:
        candles += month(first)
        first = (first + timedelta(days=32)).replace(day=1)
    by_day: dict[date, list[o.Candle]] = defaultdict(list)
    for c in candles:
        by_day[c.at.date()].append(c)
    days = [v for _, v in sorted(by_day.items()) if len(v) > 300]
    ranges = sorted(c.high - c.low for d in days for c in d)
    print(f"{len(days)} days. A usual one-minute candle is {ranges[len(ranges) // 2]:.0f} Sensex points tall.")
    size = max(8, len(days) // 24)
    parts = [days[max(0, i - 1):i + size] for i in range(0, len(days), size)]
    total = defaultdict(list)
    with ProcessPoolExecutor(4) as pool:
        for got in pool.map(run_days, parts):
            for k, v in got.items():
                total[k] += v
    print(f"{'strategy':8} {'up/down':8} {'trades':>6}  right of 10 (worst..best)  needed  Rs a trade (worst..best)  suited only")
    for (name, plan), v in sorted(total.items()):
        def line(rows: list[tuple]) -> str:
            n = len(rows)
            if not n:
                return "none"
            return f"{UNITS * sum(x[0] for x in rows) / n:+6.0f}..{UNITS * sum(x[1] for x in rows) / n:+6.0f}"
        right = [10 * sum(x[k] > 0 for x in v) / len(v) for k in (0, 1)]
        need = 10 * (plan[1] + COST) / (plan[0] + plan[1])
        print(f"{name:8} {plan[0]}/{plan[1]:<5} {len(v):6}  {right[0]:.1f}..{right[1]:.1f}{'':16}  {need:.1f}     {line(v)}"
              f"          {line([x for x in v if x[2]])}")


if __name__ == "__main__":
    main()
