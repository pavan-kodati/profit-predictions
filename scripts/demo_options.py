"""Fill a separate demo database with pretend market days, to look at the watcher's pages without a Groww key.

    python scripts/demo_options.py          then start the "sensex-demo" server in .claude/launch.json

The prices are random. The calls come from the real rules and the real watcher, so this also exercises the whole path.
"""

from __future__ import annotations

import logging
import math
import os
import random
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "demo-options.db"
if len(sys.argv) > 2:  # a second copy with other random prices
    DB = Path(sys.argv[2]).resolve()
os.environ["DATABASE_URL"] = f"sqlite:///{DB.as_posix()}"
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from sqlalchemy.orm import sessionmaker  # noqa: E402
from tests.fake_options import FakeOptions, flat_history  # noqa: E402

from stockresearch import cli  # noqa: E402
from stockresearch.config import Settings  # noqa: E402
from stockresearch.container import Container  # noqa: E402
from stockresearch.db.session import make_engine  # noqa: E402
from stockresearch.domain.options import Opinion  # noqa: E402
from stockresearch.services.options_watch import Watcher  # noqa: E402

STEP = 10  # seconds between looks


class SampleAdvisor:
    """Stands in for the AI with made-up opinions, so the pages can be seen without a key."""

    model_name = "sample"

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng

    def opinion(self, facts: dict[str, Any]) -> Opinion:
        agrees = self.rng.random() < 0.55
        reason = "Sample: the last candles support this direction." if agrees else "Sample: the move looks tired near a level."
        return Opinion(agrees, self.rng.choice(["up", "down", "sudden", "between", "flat"]), reason)


def random_day(rng: random.Random) -> list[float]:
    """A Sensex-like day: a random walk with stretches that lean up or down."""
    level, lean, out = 78000.0, 0.0, []
    for i in range(375 * 60 // STEP):
        if i % (25 * 60 // STEP) == 0:
            lean = rng.choice([-1, -0.5, 0, 0.5, 1]) * 0.45
        level += lean + rng.gauss(0, 2.6)
        out.append(level)
    return out


def main() -> None:
    logging.disable(logging.CRITICAL)
    for f in DB.parent.glob(DB.name + "*"):
        f.unlink()
    cli.init_db()
    cfg = Settings(_env_file=None, gemini_daily_call_budget=10_000)  # type: ignore[call-arg]
    c = Container(cfg, sessionmaker(bind=make_engine(os.environ["DATABASE_URL"]), expire_on_commit=False),
                  None, None, None, None)  # type: ignore[arg-type]
    rng = random.Random(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
    c.advisor = SampleAdvisor(rng)
    day, days = date.today(), []
    while len(days) < 8:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    for d in reversed(days):
        walk, start = random_day(rng), datetime.combine(d, time(9, 15))
        data = FakeOptions(lambda now, w=walk, s=start: w[min(len(w) - 1, max(0, math.floor((now - s).total_seconds() / STEP)))],
                           flat_history() if d == days[-1] else [])
        data.next_expiry = lambda day: day + timedelta((3 - day.weekday()) % 7)  # type: ignore[method-assign]
        data.step = 100
        w, now = Watcher(c, data, submit=lambda fn: fn()), start
        stop = datetime.combine(d, time(12, 50)) if d == days[0] else datetime.max  # today is left in the middle of the day
        while now < stop:
            data.now = now
            if not w.step(now):
                break
            now += timedelta(seconds=STEP)
        print(f"{d}: done")


if __name__ == "__main__":
    main()
