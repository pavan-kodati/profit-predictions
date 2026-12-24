"""Rules for the Sensex options watcher (plans v6 and v7). Pure code: no network, no database, no clock.

Patterns are read from Sensex candles. A pattern first gives a `Setup`; the call is made only when the price then crosses
the setup's trigger. Prices, sizes, charges and results are all computed here, never by the AI.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import pairwise

RULES_VERSION = "opt-3"

OPEN, CLOSE = time(9, 15), time(15, 30)
FIRST_CALL, LAST_CALL = time(9, 20), time(15, 10)  # no calls in the first 5 or last 20 minutes
SQUARE_OFF = time(15, 15)
RANGE_END, RANGE_LAST = time(9, 30), time(11, 0)  # opening range: first 15 minutes, breakouts until 11:00

EMA_LENGTH = 9
FILL_DELAY = timedelta(seconds=60)  # the paper price is taken one minute after the alert
MAX_SPREAD = 2.0  # widest acceptable gap between buying and selling price, in points
PREMIUM_AIM, PREMIUM_LOW, PREMIUM_HIGH = 210.0, 150.0, 260.0
OTM_TOLERANCE = 50.0  # half a strike step: the nearest strike still counts as at-the-money

LOW_FROM, LOW_LAST = time(9, 20), time(14, 15)  # the break of yesterday's low counts between these times

# Each strategy trades its own paper money, whatever the market looks like, so all can be compared fairly.
STRATEGIES = {
    "lowbreak": "Break of yesterday's low",
    "ema9": "9 EMA pullback",
    "orb": "Opening range breakout",
    "burst": "Momentum burst",
    "bounce": "Support and resistance bounce",
    "failed": "Failed breakout",
}
# Strategies that made money in the five-year test (plan v7). Their calls are sent as MAIN; all others are PRACTICE.
MAIN = ("lowbreak",)
STRATEGY_HINT = {
    "lowbreak": "The Sensex closes a minute below yesterday's low for the first time today. Buys a put, once a day.",
    "ema9": "The market is moving one way, dips to its average line, and carries on.",
    "orb": "The price leaves the range of its first 15 minutes.",
    "burst": "Three strong candles in a row in one direction.",
    "bounce": "The price turns back at a level it respected before.",
    "failed": "The price breaks a level, then falls straight back.",
}

# What kind of market it is right now, and which strategies suit it. Shown and scored, but it does not decide any trade.
MARKETS = {
    "up": "Rising steadily",
    "down": "Falling steadily",
    "sudden": "Sudden strong move",
    "between": "Moving between two levels",
    "flat": "Flat or messy",
    "early": "Not clear yet",
}
SUITS = {
    "up": ("ema9",), "down": ("ema9",), "sudden": ("burst",), "between": ("bounce", "failed"), "flat": (), "early": (),
}


# ---------------------------------------------------------------- records

@dataclass(frozen=True)
class Candle:
    at: datetime  # start of the candle
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class OptionRow:
    """One line of the option chain."""

    symbol: str
    side: str  # CALL | PUT
    strike: float
    price: float
    volume: float


@dataclass(frozen=True)
class Quote:
    bid: float
    ask: float


@dataclass(frozen=True)
class Opinion:
    """The AI's second opinion. `market` is a key of MARKETS."""

    agrees: bool
    market: str
    reason: str
    model: str = ""  # which model answered


@dataclass(frozen=True)
class Setup:
    """A pattern that has formed. Becomes a call if the price crosses `trigger` before `cancel` and before `expires`."""

    strategy: str
    up: bool
    trigger: float
    cancel: float
    expires: datetime
    minutes: int  # candle size the pattern was read from
    why: tuple[str, str]
    marks: tuple[datetime, datetime]  # the candles the two sentences refer to

    def crossed(self, price: float) -> bool:
        return price > self.trigger if self.up else price < self.trigger

    def broken(self, price: float) -> bool:
        return price < self.cancel if self.up else price > self.cancel


@dataclass(frozen=True)
class ExitPlan:
    target: float  # points above the called price; 0 = no target
    stop: float  # points below it
    trail: float = 0.0  # once the price is this far up, the stop stays this far below the highest price seen; 0 = never moves

    @property
    def name(self) -> str:
        return f"{self.stop:g} trailing stop" if self.trail else f"{self.target:g} up, {self.stop:g} down"


MAIN_EXIT, PRACTICE_EXIT = ExitPlan(0, 30, 30), ExitPlan(0, 20, 20)
COMPARED = (PRACTICE_EXIT, MAIN_EXIT, ExitPlan(10, 10), ExitPlan(20, 10))


def exit_plans(strategy: str) -> list[ExitPlan]:
    """The plan in use for this strategy first, then the others it is compared with."""
    used = MAIN_EXIT if strategy in MAIN else PRACTICE_EXIT
    return [used, *(p for p in COMPARED if p != used)]


def skip_room(strategy: str) -> float:
    """How many points the price may run in the first minute and still be bought. The tested strategy is bought even late."""
    plan = exit_plans(strategy)[0]
    return plan.stop if strategy in MAIN else plan.stop / 4


# ---------------------------------------------------------------- candles

def ema(values: list[float], length: int = EMA_LENGTH) -> list[float]:
    """Exponential moving average, started from the first value."""
    out: list[float] = []
    k = 2 / (length + 1)
    for v in values:
        out.append(v if not out else out[-1] + (v - out[-1]) * k)
    return out


def resample(candles: list[Candle], minutes: int) -> list[Candle]:
    """Group 1-minute candles into larger ones counted from 9:15. Only groups whose last minute is present are returned."""
    if minutes == 1:
        return list(candles)
    groups: dict[datetime, list[Candle]] = {}
    for c in candles:
        start = datetime.combine(c.at.date(), OPEN)
        n = int((c.at - start).total_seconds() // 60) // minutes
        groups.setdefault(start + timedelta(minutes=n * minutes), []).append(c)
    return [Candle(at, g[0].open, max(c.high for c in g), min(c.low for c in g), g[-1].close)
            for at, g in sorted(groups.items()) if g[-1].at >= at + timedelta(minutes=minutes - 1)]


def average_range(candles: list[Candle], n: int = 14) -> float:
    last = candles[-n:]
    return sum(c.high - c.low for c in last) / len(last) if last else 0.0


def _steady(candles: list[Candle], minutes: int, n: int) -> bool:
    """The last `n` candles are all from the same day with none missing."""
    tail = candles[-n:]
    return len(tail) == n and all(b.at - a.at == timedelta(minutes=minutes) for a, b in pairwise(tail))


def candle_kind(c: Candle, up: bool, usual_range: float) -> str | None:
    """'big', 'hammer' or 'normal' if the candle points in the wanted direction, else None."""
    size = c.high - c.low
    if size <= 0 or size < 0.4 * usual_range:
        return None
    body = (c.close - c.open) if up else (c.open - c.close)
    top, bottom = c.high - max(c.open, c.close), min(c.open, c.close) - c.low
    behind, ahead = (bottom, top) if up else (top, bottom)
    if behind >= 2 * abs(body) and ahead <= 0.25 * size:
        return "hammer"
    if body <= 0:
        return None
    if size >= 1.6 * usual_range and body >= 0.6 * size:
        return "big"
    return "normal" if body >= 0.4 * size else None


def slope(line: list[float], usual_range: float) -> float:
    """How far the line moved per candle over the last three, as a share of a usual candle. 0 = flat."""
    if len(line) < 4 or usual_range <= 0:
        return 0.0
    return (line[-1] - line[-4]) / 3 / usual_range


MIN_SLOPE = 0.12


KIND_WORDS = {"big": "a candle much bigger than usual", "hammer": "a hammer candle (pushed back quickly)",
              "normal": "a clear candle"}


def ema_setup(candles: list[Candle], minutes: int) -> Setup | None:
    """The video's rule: a sloping 9 EMA, and a candle that touches it and closes on the right side."""
    if len(candles) < 15 or not _steady(candles, minutes, 4):
        return None
    last = candles[-1]
    usual = average_range(candles[:-1])
    line = ema([c.close for c in candles])
    s = slope(line, usual)
    if abs(s) < MIN_SLOPE:
        return None
    up = s > 0
    steps = [b - a for a, b in zip(line[-4:], line[-3:], strict=False)]
    if not all((d > 0) == up for d in steps):
        return None
    near = 0.1 * usual
    touched = last.low <= line[-1] + near if up else last.high >= line[-1] - near
    right_side = last.close > line[-1] if up else last.close < line[-1]
    kind = candle_kind(last, up, usual)
    if not (touched and right_side and kind):
        return None
    way, side = ("rising", "above") if up else ("falling", "below")
    size = f"{minutes}-minute"
    why = (f"The Sensex was {way}: its average line (9 EMA, {size} candles) was sloping {'up' if up else 'down'}.",
           f"The price came back to that line, and {KIND_WORDS[kind]} closed {side} it.")
    return Setup("ema9", up, last.high if up else last.low, last.low if up else last.high,
                 last.at + timedelta(minutes=minutes * 4), minutes, why, (candles[-4].at, last.at))


def opening_range(today: list[Candle]) -> tuple[float, float] | None:
    first = [c for c in today if c.at.time() < RANGE_END]
    if len(first) < 13 or not today or today[-1].at.time() < RANGE_END:
        return None
    return min(c.low for c in first), max(c.high for c in first)


def range_setup(today: list[Candle]) -> Setup | None:
    """The first clear 1-minute close outside the range of the first 15 minutes, in either direction."""
    box = opening_range(today)
    if box is None or today[-1].at.time() >= RANGE_LAST or not _steady(today, 1, 3):
        return None
    low, high = box
    last, earlier = today[-1], [c for c in today[:-1] if c.at.time() >= RANGE_END]
    up = last.close > high
    if not up and last.close >= low:
        return None
    if any((c.close > high) if up else (c.close < low) for c in earlier):
        return None
    if candle_kind(last, up, average_range(today[:-1])) not in ("big", "normal"):
        return None
    edge = high if up else low
    why = (f"In its first 15 minutes the Sensex stayed between {low:,.0f} and {high:,.0f}.",
           f"A clear candle then closed {'above' if up else 'below'} {edge:,.0f}, outside that range.")
    first_end = [c.at for c in today if c.at.time() < RANGE_END][-1]
    return Setup("orb", up, last.high if up else last.low, last.low if up else last.high,
                 last.at + timedelta(minutes=4), 1, why, (first_end, last.at))


def burst_setup(candles: list[Candle]) -> Setup | None:
    """Three clear candles in a row the same way, together much bigger than usual, still closing near their far end."""
    if len(candles) < 15 or not _steady(candles, 1, 4):
        return None
    three, usual = candles[-3:], average_range(candles[:-3])
    move = three[-1].close - three[0].open
    up = move > 0
    if usual <= 0 or abs(move) < 2.5 * usual or any(candle_kind(c, up, usual) not in ("big", "normal") for c in three):
        return None
    last = three[-1]
    behind = (last.high - last.close) if up else (last.close - last.low)
    if behind > 0.3 * (last.high - last.low):
        return None
    why = (f"Three strong candles in a row pushed the Sensex {'up' if up else 'down'} {abs(move):,.0f} points.",
           f"That is {abs(move) / usual:.1f} times a usual candle, and the last one closed near its {'high' if up else 'low'}.")
    return Setup("burst", up, last.high if up else last.low, last.low if up else last.high,
                 last.at + timedelta(minutes=3), 1, why, (three[0].at, last.at))


@dataclass(frozen=True)
class Level:
    price: float
    name: str


def key_levels(candles: list[Candle], day: date) -> list[Level]:
    """Prices the market has respected: yesterday's high, low and close, the opening range, and today's earlier high and low."""
    today = [c for c in candles if c.at.date() == day]
    before = [c for c in candles if c.at.date() < day]
    out: list[Level] = []
    if before:
        last_day = [c for c in before if c.at.date() == before[-1].at.date()]
        out += [Level(max(c.high for c in last_day), "yesterday's high"), Level(min(c.low for c in last_day), "yesterday's low"),
                Level(last_day[-1].close, "yesterday's close")]
    if box := opening_range(today):
        out += [Level(box[1], "the top of the opening range"), Level(box[0], "the bottom of the opening range")]
    older = today[:-15]  # a high or low made just now is not yet a level
    if len(older) >= 15:
        out += [Level(max(c.high for c in older), "today's earlier high"),
                Level(min(c.low for c in older), "today's earlier low")]
    return out


def bounce_setup(candles: list[Candle], levels: list[Level]) -> Setup | None:
    """The price comes to a level from a distance, touches it without closing through, and turns away."""
    if len(candles) < 15 or not _steady(candles, 1, 7):
        return None
    last, usual = candles[-1], average_range(candles[:-1])
    if usual <= 0:
        return None
    for up in (True, False):
        kind = candle_kind(last, up, usual)
        if kind is None:
            continue
        for lv in levels:
            gap = (last.low - lv.price) if up else (lv.price - last.high)  # negative = poked through
            held = last.close > lv.price if up else last.close < lv.price
            came = (candles[-6].close - lv.price) if up else (lv.price - candles[-6].close)
            kept = all((c.close > lv.price) if up else (c.close < lv.price) for c in candles[-6:])
            if held and kept and -0.5 * usual <= gap <= 0.3 * usual and came >= 1.2 * usual:
                why = (f"The Sensex {'fell' if up else 'rose'} to {lv.price:,.0f}, {lv.name}.",
                       f"It did not break it: {KIND_WORDS[kind]} turned back {'up' if up else 'down'} from there.")
                return Setup("bounce", up, last.high if up else last.low, last.low if up else last.high,
                             last.at + timedelta(minutes=4), 1, why, (candles[-6].at, last.at))
    return None


def failed_setup(candles: list[Candle], levels: list[Level]) -> Setup | None:
    """The price closed beyond a level in the last few minutes and has now closed back inside: trade the way back."""
    if len(candles) < 15 or not _steady(candles, 1, 10):
        return None
    last, recent, before = candles[-1], candles[-6:-1], candles[-10:-6]
    usual = average_range(candles[:-1])
    if usual <= 0:
        return None
    for up in (True, False):  # up: broke below a level and came back above it
        kind = candle_kind(last, up, usual)
        if kind is None:
            continue
        for lv in levels:
            def beyond(c: Candle, p: float = lv.price, u: bool = up) -> float:
                return (p - c.close) if u else (c.close - p)

            broke = [c for c in recent if beyond(c) >= 0.2 * usual]
            if broke and beyond(recent[-1]) > 0 and beyond(last) < 0 and all(beyond(c) < 0 for c in before):
                why = (f"The Sensex broke {'below' if up else 'above'} {lv.price:,.0f}, {lv.name}.",
                       f"The break did not last: {KIND_WORDS[kind]} closed back {'above' if up else 'below'} it.")
                return Setup("failed", up, last.high if up else last.low, last.low if up else last.high,
                             last.at + timedelta(minutes=4), 1, why, (broke[0].at, last.at))
    return None


def low_break_setup(candles: list[Candle], day: date) -> Setup | None:
    """The first 1-minute close of the day below yesterday's low. Needs all of yesterday, or its low is not known."""
    today = [c for c in candles if c.at.date() == day]
    before = [c for c in candles if c.at.date() < day]
    yesterday = [c for c in before if c.at.date() == before[-1].at.date()] if before else []
    if len(yesterday) < 300 or not today:
        return None
    low, last = min(c.low for c in yesterday), today[-1]
    counted = [c for c in today if c.at.time() >= LOW_FROM]
    if not counted or last.at.time() >= LOW_LAST or last.close >= low or any(c.close < low for c in counted[:-1]):
        return None
    why = (f"Yesterday the Sensex never went below {low:,.0f}.",
           f"A 1-minute candle has now closed below it, at {last.close:,.0f}, for the first time today.")
    return Setup("lowbreak", False, low, low + 2 * average_range(candles[:-1]), last.at + timedelta(minutes=4), 1, why,
                 (last.at, last.at))


# ---------------------------------------------------------------- heads-ups: things worth knowing, not trades

NEAR = 0.001  # this close to yesterday's high or low, as a share of the price (about 80 points)
BIG_MOVE, BIG_MINUTES, BIG_QUIET = 0.0025, 10, 15  # a move this large in 10 minutes, at most one message in 15


def heads_up(candles: list[Candle], day: date) -> list[tuple[str, str]]:
    """(headline, detail) for what the newest 1-minute candle brought. Read from candles only, so a restart repeats nothing."""
    today = [c for c in candles if c.at.date() == day]
    before = [c for c in candles if c.at.date() < day]
    if len(today) < 2:
        return []
    out: list[tuple[str, str]] = []
    last, earlier = today[-1], today[:-1]
    yesterday = [c for c in before if c.at.date() == before[-1].at.date()] if before else []
    if len(yesterday) >= 300:
        for up, level, name in ((True, max(c.high for c in yesterday), "yesterday's high"),
                                (False, min(c.low for c in yesterday), "yesterday's low")):
            def beyond(c: Candle, u: bool = up, p: float = level) -> bool:
                return c.close > p if u else c.close < p

            def near(c: Candle, u: bool = up, p: float = level) -> bool:
                return c.high >= p * (1 - NEAR) if u else c.low <= p * (1 + NEAR)

            was = f"{name.capitalize()} was {level:,.0f}."
            if beyond(last) and not any(beyond(c) for c in earlier):
                out.append((f"Sensex broke {name}", f"It closed a minute at {last.close:,.0f}. {was}"))
            elif near(last) and not any(near(c) for c in earlier):
                out.append((f"Sensex is close to {name}", f"It is at {last.close:,.0f}. {was}"))
    told: datetime | None = None
    for old, new in zip(today, today[BIG_MINUTES:], strict=False):
        if abs(new.close / old.close - 1) >= BIG_MOVE and (told is None or new.at - told >= timedelta(minutes=BIG_QUIET)):
            told = new.at
            if new is last:
                move = new.close - old.close
                out.append((f"Big move {'up' if move > 0 else 'down'}: {abs(move):,.0f} points in {BIG_MINUTES} minutes",
                            f"The Sensex is at {new.close:,.0f}. It may carry on or turn back: this does not say which."))
    return out


def market_type(candles: list[Candle], day: date) -> str:
    """A key of MARKETS, read from the last half hour of 1-minute candles."""
    today = [c for c in candles if c.at.date() == day]
    if len(today) < 15:
        return "early"
    part = today[-30:]
    usual = average_range(today[:-3], 30)
    if usual <= 0:
        return "flat"
    if abs(today[-1].close - today[-3].open) >= 2.5 * usual:
        return "sudden"
    walked = sum(abs(b.close - a.close) for a, b in pairwise(part))
    net = part[-1].close - part[0].close
    if walked and abs(net) / walked >= 0.35:
        return "up" if net > 0 else "down"
    high, low = max(c.high for c in part), min(c.low for c in part)
    tall = high - low >= 3 * usual
    edge = 0.25 * (high - low)
    turns = sum(1 for a, b in pairwise([s for s in (1 if c.high >= high - edge else -1 if c.low <= low + edge else 0
                                                    for c in part) if s]) if a != b)
    return "between" if tall and turns >= 2 else "flat"


def suits(strategy: str, market: str) -> bool:
    if strategy == "orb":  # belongs to the morning, whatever the last half hour looked like
        return market != "between"
    return strategy in SUITS.get(market, ())


def find_setups(candles: list[Candle], day: date) -> list[Setup]:
    """Every pattern completed by the newest 1-minute candle. `candles` may start on earlier days."""
    if not candles or candles[-1].at.date() != day:
        return []
    levels = key_levels(candles[:-1], day)
    found: list[Setup | None] = [ema_setup(candles, 1), range_setup([c for c in candles if c.at.date() == day]),
                                 burst_setup(candles), bounce_setup(candles, levels), failed_setup(candles, levels),
                                 low_break_setup(candles, day)]
    five = resample(candles, 5)
    if five and five[-1].at + timedelta(minutes=4) == candles[-1].at:  # a 5-minute candle finished just now
        found.append(ema_setup(five, 5))
    return [s for s in found if s]


# ---------------------------------------------------------------- choosing and sizing the option

def pick_option(rows: list[OptionRow], up: bool, spot: float) -> tuple[OptionRow, str] | None:
    """The option to buy, with a note when it had to be out-of-the-money to fit the usual price of about 210."""
    side = "CALL" if up else "PUT"
    fits = [r for r in rows if r.side == side and PREMIUM_LOW <= r.price <= PREMIUM_HIGH and r.volume > 0]
    if not fits:
        return None

    def otm(r: OptionRow) -> bool:
        return (r.strike > spot + OTM_TOLERANCE) if up else (r.strike < spot - OTM_TOLERANCE)

    def closest(rs: list[OptionRow]) -> OptionRow:
        return min(rs, key=lambda r: (abs(r.price - PREMIUM_AIM), r.symbol))

    good = [r for r in fits if not otm(r)]
    if good:
        return closest(good), ""
    return closest(fits), "This option is out-of-the-money, because nearer ones cost more than your usual price."


def lots_for(price: float, lot_size: int, budget: float, max_lots: int) -> int:
    if price <= 0 or lot_size <= 0:
        return 0
    return max(0, min(max_lots, int(budget // (price * lot_size))))


# ---------------------------------------------------------------- charges and results

@dataclass(frozen=True)
class OptionCosts:
    """Approximate charges for buying and then selling an index option on BSE."""

    brokerage_per_order: float = 20.0
    stt_on_sell: float = 0.0015
    exchange_rate: float = 0.000325
    sebi_rate: float = 0.000001
    stamp_on_buy: float = 0.00003
    gst: float = 0.18


def exchange_rate(day: date) -> float:
    """BSE's fee on option premium. It rises on 1 January 2027 (Rs 3,250 to Rs 3,550 a crore)."""
    return 0.000355 if day >= date(2027, 1, 1) else 0.000325


def charges(buy: float, sell: float, qty: int, m: OptionCosts) -> float:
    bought, sold = buy * qty, sell * qty
    brokerage = 2 * m.brokerage_per_order
    exchange, sebi = (bought + sold) * m.exchange_rate, (bought + sold) * m.sebi_rate
    return brokerage + exchange + sebi + m.gst * (brokerage + exchange + sebi) + sold * m.stt_on_sell + bought * m.stamp_on_buy


def net_result(buy: float, sell: float, qty: int, m: OptionCosts) -> float:
    return (sell - buy) * qty - charges(buy, sell, qty, m)


def stop_now(entry: float, best: float, stop: float, trail: float) -> float:
    """Where the stop stands, given the highest selling price since buying. It never moves down."""
    return max(stop, best - trail) if trail and best - entry >= trail else stop


def exit_now(bid: float, target: float, stop: float) -> tuple[float, str] | None:
    """(price, reason) if the trade is over at this selling price. A stop gets the worse real price, a target only its own.
    A target of 0 means there is none."""
    if bid <= stop:
        return bid, "stop"
    if target and bid >= target:
        return target, "target"
    return None


def paper_fill(called: float, ask: float, lowest_bid: float, skip_above: float, stop: float) -> tuple[str, float, bool]:
    """What a call became one minute later: (status, paper buying price, bought at once). Built never to flatter the record:

    a stop touched within that minute counts as bought at once and lost, and a price that fell is not used, because someone who
    acted at once paid the called price. If the price ran away it "moved fast": it is followed as if bought at once, but scored
    apart, because most people would not have been quick enough.
    """
    if lowest_bid <= stop:
        return "bought", called, True
    if ask > skip_above:
        return "fast", called, True
    return "bought", max(ask, called), False


def break_even_rate(win: float, loss: float) -> float | None:
    """Share of trades that must win for an average win to cover an average loss (given as a positive number)."""
    return loss / (win + loss) if win > 0 and loss > 0 else None
