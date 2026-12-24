"""What the Sensex watcher's pages show. Reads the database only."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from stockresearch.db import models as m
from stockresearch.domain import options as rules
from stockresearch.domain.options import Candle
from stockresearch.services.options_watch import main_result, title

BEFORE, AFTER = 20, 5  # candles shown before the call and after it ended
QUIET = timedelta(minutes=2)
OUTCOME = {"target": "Target hit", "stop": "Stop hit", "trail": "Moving stop hit",
           "time": "Closed at end of day", "lost": "Not scored"}


@dataclass
class CallView:
    call: m.OptionCall
    title: str
    main: m.OptionResult
    state: str  # waiting | open | skipped | fast | win | loss | lost
    label: str
    strategy: str
    now_price: float | None = None

    @property
    def stop(self) -> float:
        """Where the stop stands now (or stood at the end)."""
        paid = self.call.entry_price or self.call.price
        best = self.main.best if self.main.best is not None else paid
        return rules.stop_now(paid, best, self.main.stop, self.main.trail or 0.0)

    @property
    def minutes(self) -> int | None:
        if self.main.exit_at is None or self.call.entry_at is None:
            return None
        return max(1, round((self.main.exit_at - self.call.entry_at).total_seconds() / 60))


@dataclass
class Score:
    """Calls of one kind, counted after charges."""

    calls: int = 0
    right: int = 0
    net: float = 0.0

    def add(self, net: float) -> None:
        self.calls += 1
        self.right += net > 0
        self.net += net

    @property
    def of_ten(self) -> float | None:
        return self.right / self.calls * 10 if self.calls else None


@dataclass
class StrategyNow:
    """One strategy's day so far."""

    key: str
    name: str
    hint: str
    is_main: bool  # passed the five-year test; the rest are practice
    made: int
    score: Score
    open: CallView | None


@dataclass
class Today:
    day: date
    is_today: bool
    watch: m.WatchDay | None
    live: bool
    status: str
    calls: list[CallView] = field(default_factory=list)  # newest first
    chosen: CallView | None = None
    score: Score = field(default_factory=Score)  # every paper trade
    alerts: Score = field(default_factory=Score)  # only MAIN alerts
    fast: Score = field(default_factory=Score)  # moved fast: what buying at once would have made, not in `score`
    alerts_sent: int = 0
    market: str = ""
    strategies: list[StrategyNow] = field(default_factory=list)
    sensex_chart: str = ""
    option_chart: str = ""


@dataclass
class StrategyRow:
    name: str
    hint: str
    score: Score
    by_day: dict[date, Score]
    by_market: dict[str, Score]

    @property
    def days_up(self) -> str:
        traded = [x for x in self.by_day.values() if x.calls]
        return f"{sum(1 for x in traded if x.net > 0)} of {len(traded)}"


@dataclass
class Progress:
    days: list[date]  # newest first
    total: Score
    main: Score  # the tested strategy only
    fast: Score
    strategies: list[StrategyRow]  # best first
    markets: list[tuple[str, str]]  # key, words
    ai: list[tuple[str, Score]]
    ai_models: list[str]
    plans: list[tuple[str, bool, Score, float | None]]  # name, in use, score, right out of 10 needed to break even
    chart: str


def view(call: m.OptionCall) -> CallView:
    main = main_result(call)
    if call.status == "skipped":
        state, label = "skipped", "Skipped, price moved away"
    elif call.status == "called":
        state, label = "waiting", "Just called"
    elif main.reason is None:
        state, label = "open", "Open now"
    elif main.net is None:
        state, label = "lost", OUTCOME["lost"]
    elif call.status == "fast":
        state, label = "fast", f"Moved fast. {OUTCOME[main.reason]}"
    else:
        state, label = ("win" if main.net > 0 else "loss"), OUTCOME[main.reason]
    return CallView(call, title(call), main, state, label, rules.STRATEGIES.get(call.strategy, call.strategy))


def today(s: Session, now: datetime, day: date | None = None, call_id: int | None = None) -> Today:
    shown = day or now.date()
    if day is None and call_id is not None and (picked := s.get(m.OptionCall, call_id)):
        shown = picked.day
    watch = s.get(m.WatchDay, shown)
    is_today = shown == now.date()
    live = bool(is_today and watch and watch.state != "done" and now - watch.last_seen < QUIET)
    t = Today(shown, is_today, watch, live, _status(watch, now, is_today, live))
    t.calls = [view(c) for c in s.scalars(select(m.OptionCall).where(m.OptionCall.day == shown)
                                          .order_by(m.OptionCall.called_at.desc()))]
    for v in t.calls:
        if v.main.net is not None and v.call.status == "fast":
            t.fast.add(v.main.net)
        elif v.main.net is not None:
            t.score.add(v.main.net)
            if v.call.alerted:
                t.alerts.add(v.main.net)
    t.alerts_sent = sum(1 for v in t.calls if v.call.alerted)
    market = watch.market if watch else "early"
    t.market = rules.MARKETS.get(market, "") if live and watch and watch.state == "watching" else ""
    for key, name in rules.STRATEGIES.items():
        own, got = [v for v in t.calls if v.call.strategy == key], Score()
        for v in own:
            if v.main.net is not None and v.call.status == "bought":
                got.add(v.main.net)
        still_open = next((v for v in own if v.state in ("waiting", "open")), None)
        made = sum(1 for v in own if v.call.status not in ("skipped", "fast"))
        t.strategies.append(StrategyNow(key, name, rules.STRATEGY_HINT[key], key in rules.MAIN, made, got, still_open))
    t.chosen = next((v for v in t.calls if v.call.id == call_id), None) or next(
        (v for v in t.calls if v.call.alerted), t.calls[0] if t.calls else None)
    if t.chosen:
        ticks = list(s.scalars(select(m.OptionTick).where(m.OptionTick.call_id == t.chosen.call.id).order_by(m.OptionTick.at)))
        t.chosen.now_price = ticks[-1].bid if ticks else None
        t.option_chart = _option_chart(t.chosen, ticks)
    t.sensex_chart = _sensex_chart(s, t.chosen, shown)
    return t


def last_look(s: Session) -> datetime | None:
    """When a watcher last ran. The demo pages use it as "now"."""
    return s.scalar(select(m.WatchDay.last_seen).order_by(m.WatchDay.day.desc()).limit(1))


def _status(w: m.WatchDay | None, now: datetime, is_today: bool, live: bool) -> str:
    if not is_today:
        return "Finished"
    if w is None:
        return "The watcher has not been started today"
    if w.state == "done":
        return "Market closed"
    if not live:
        return f"The watcher stopped at {w.last_seen:%I:%M %p}"
    return {"no-data": "No prices", "waiting": "Waiting for the market"}.get(w.state, "Watching") + f", {w.last_seen:%I:%M %p}"


def _load(s: Session, start: datetime, end: datetime) -> list[Candle]:
    rows = s.scalars(select(m.IndexCandle).where(m.IndexCandle.at >= start, m.IndexCandle.at <= end).order_by(m.IndexCandle.at))
    return [Candle(r.at, r.open, r.high, r.low, r.close) for r in rows]


def _sensex_chart(s: Session, v: CallView | None, day: date) -> str:
    """The Sensex candles around the call, with the three moments the reasons refer to. Without a call: the latest candles."""
    size = v.call.candle_minutes if v else 1
    end = datetime.combine(day, rules.CLOSE)
    # Same starting point as the watcher used, so the average line is the one it saw.
    candles = rules.resample(_load(s, datetime.combine(day - timedelta(days=6), rules.OPEN), end), size)
    if not candles:
        return ""
    line = rules.ema([c.close for c in candles])
    marks: list[int] = []
    if v:
        at = [datetime.fromisoformat(x) for x in v.call.marks]
        index = [max((i for i, c in enumerate(candles) if c.at <= t), default=0) for t in at]
        stop_at = v.main.exit_at or datetime.combine(day, rules.CLOSE)
        last = max((i for i, c in enumerate(candles) if c.at <= stop_at), default=len(candles) - 1)
        lo, hi = max(0, min(index[0] - 6, index[2] - BEFORE)), min(len(candles), min(last, index[2] + 40) + AFTER + 1)
        marks = [i - lo for i in index]
    else:
        lo, hi = max(0, len(candles) - 45), len(candles)
        if candles[-1].at.date() != day:
            return ""
    part = candles[lo:hi]
    return json.dumps({
        "candles": [[f"{c.at:%H:%M}", *(round(x, 2) for x in (c.open, c.high, c.low, c.close, e))]
                    for c, e in zip(part, line[lo:hi], strict=True)],
        "marks": marks})


def _option_chart(v: CallView, ticks: list[m.OptionTick]) -> str:
    end = v.main.exit_at
    shown = [t for t in ticks if end is None or t.at <= end]
    points = [[f"{t.at:%H:%M:%S}", t.bid] for t in shown]
    if end is not None and v.main.exit_price is not None:
        points.append([f"{end:%H:%M:%S}", v.main.exit_price])
    if len(points) < 2:
        return ""
    return json.dumps({"points": points, "lines": [*([["Target", v.main.target]] if v.main.target else []),
                                                   ["Buy", v.call.entry_price or v.call.price], ["Stop", v.stop]]})


def progress(s: Session, days: int = 30) -> Progress:
    wanted = list(s.scalars(select(m.WatchDay.day).order_by(m.WatchDay.day.desc()).limit(days)))
    rows = {k: StrategyRow(n, rules.STRATEGY_HINT[k], Score(), {d: Score() for d in wanted}, {x: Score() for x in rules.MARKETS})
            for k, n in rules.STRATEGIES.items()}
    plans = rules.exit_plans("")  # practice trades only: MAIN has another size and another exit
    by_plan: dict[str, list[float]] = {p.name: [] for p in plans}
    ai = {k: Score() for k in ("AI agreed", "AI disagreed", "No answer in time")}
    total, main, fast, models = Score(), Score(), Score(), set[str]()
    if wanted:
        for call in s.scalars(select(m.OptionCall).where(m.OptionCall.day >= wanted[-1],
                                                         m.OptionCall.status.in_(("bought", "fast")))):
            if call.status == "fast":
                if (n := main_result(call).net) is not None:
                    fast.add(n)
                continue
            same_rules = call.rules_version == rules.RULES_VERSION and call.strategy not in rules.MAIN
            for r in call.results:
                if r.net is not None and r.plan in by_plan and same_rules:
                    by_plan[r.plan].append(r.net)
            net, row = main_result(call).net, rows.get(call.strategy)
            if net is None or row is None:
                continue
            total.add(net)
            if call.strategy in rules.MAIN:
                main.add(net)
            row.score.add(net)
            row.by_day.setdefault(call.day, Score()).add(net)
            row.by_market.setdefault(call.market, Score()).add(net)
            ai["No answer in time" if call.ai_agrees is None else "AI agreed" if call.ai_agrees else "AI disagreed"].add(net)
            if call.ai_model:
                models.add(call.ai_model)

    def scored(nets: list[float]) -> Score:
        x = Score()
        for n in nets:
            x.add(n)
        return x

    def needed(nets: list[float]) -> float | None:
        w, lost = [n for n in nets if n > 0], [n for n in nets if n <= 0]
        rate = rules.break_even_rate(sum(w) / len(w), -sum(lost) / len(lost)) if w and lost else None
        return rate * 10 if rate is not None else None

    markets = [(k, w) for k, w in rules.MARKETS.items() if k != "early" or any(x.by_market[k].calls for x in rows.values())]
    return Progress(wanted, total, main, fast, sorted(rows.values(), key=lambda x: -x.score.net),
                    markets, list(ai.items()), sorted(models),
                    [(p.name, i == 0, scored(by_plan[p.name]), needed(by_plan[p.name])) for i, p in enumerate(plans)],
                    _race(rows, wanted) if total.calls else "")


def _race(rows: dict[str, StrategyRow], days: list[date]) -> str:
    """Each strategy's running total, day by day, starting from zero. Colours follow the strategy, not its rank."""
    order = sorted(days)
    lines = []
    for x in rows.values():
        running, points = 0.0, [0]
        for d in order:
            running += x.by_day[d].net
            points.append(round(running))
        lines.append([x.name, points])
    return json.dumps({"days": ["Start", *(f"{d.day} {d:%b}" for d in order)], "lines": lines})


def days_with_calls(s: Session, limit: int = 30) -> list[date]:
    return list(s.scalars(select(m.OptionCall.day).group_by(m.OptionCall.day).order_by(func.max(m.OptionCall.day).desc())
                          .limit(limit)))
