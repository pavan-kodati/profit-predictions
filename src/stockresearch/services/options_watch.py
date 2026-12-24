"""The all-day Sensex watcher (plans v6 and v7): reads prices, paper trades every strategy side by side, tells Telegram about
each trade (MAIN for the tested strategy, PRACTICE for the rest), and asks the AI for a second opinion.

`Watcher.step(now)` does one look at the market; `run` repeats it every few seconds until the market closes. Everything is
saved as it happens, so the watcher can be restarted at any time.
"""

from __future__ import annotations

import gzip
import json
import logging
import time as clock
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any

from markupsafe import escape
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from stockresearch.config import Settings
from stockresearch.container import Container
from stockresearch.db import models as m
from stockresearch.db.session import session_scope
from stockresearch.domain import options as rules
from stockresearch.domain.options import Candle, Opinion, OptionRow, Quote, Setup
from stockresearch.formatting import inr
from stockresearch.ports import Notifier, OptionsData
from stockresearch.services import repo

log = logging.getLogger(__name__)
LOOK_EVERY = 4.0  # seconds
TICK_EVERY = timedelta(seconds=12)  # how often a followed price is stored
MISSED = timedelta(minutes=3)  # longer without prices and a trade can no longer be scored fairly
STALE = timedelta(minutes=5)  # the Sensex not moving at all this long means a holiday or a dead feed
OTHER_WATCHER = timedelta(seconds=45)
AI_WAIT = 6.0  # seconds an alert waits for the AI before going out without it


NOT_PROVEN = "in the five-year test this strategy did no better than chance"
PRICES_WITHIN = 1000.0  # option prices are kept for strikes this far beyond the day's range


class AlreadyWatching(RuntimeError):
    pass


def costs(s: Settings, day: date) -> rules.OptionCosts:
    return rules.OptionCosts(brokerage_per_order=s.brokerage_per_order, exchange_rate=rules.exchange_rate(day))


def phone(c: Container) -> list[Notifier]:
    """Calls go to Telegram only, never by email."""
    return [n for n in c.notifiers if n.name == "telegram"]


def main_result(call: m.OptionCall) -> m.OptionResult:
    return next(r for r in call.results if r.is_main)


def nets(s: Session, day: date, alerted: bool | None = None, status: str = "bought") -> list[float]:
    """Results after charges of the day's scored calls: MAIN alerts, practice only, or both."""
    q = (select(m.OptionResult.net).join(m.OptionCall, m.OptionCall.id == m.OptionResult.call_id)
         .where(m.OptionCall.day == day, m.OptionResult.is_main.is_(True), m.OptionResult.net.is_not(None),
                m.OptionCall.status == status))
    if alerted is not None:
        q = q.where(m.OptionCall.alerted.is_(alerted))
    return [n for n in s.scalars(q) if n is not None]


FOLLOWED = ("bought", "fast")


def is_open(call: m.OptionCall) -> bool:
    return call.status == "called" or (call.status in FOLLOWED and main_result(call).reason is None)


class Watcher:
    def __init__(self, c: Container, data: OptionsData, submit: Callable[[Callable[[], None]], object] | None = None) -> None:
        self.c, self.data = c, data
        # Messages go out on their own thread, so a slow phone network never delays watching the prices.
        self._submit = submit or ThreadPoolExecutor(max_workers=4).submit
        self._ai = ThreadPoolExecutor(max_workers=4)
        self._quotes: dict[str, Quote] = {}  # prices already read in this look, shared by the strategies
        self._chain: tuple[date, list[OptionRow]] | None = None
        self.day: date | None = None
        self.candles: list[Candle] = []  # finished 1-minute candles, previous days included
        self.forming: Candle | None = None
        self.setups: list[Setup] = []
        self.last_price: tuple[float, datetime] | None = None  # price and when it last changed
        self.last_ok: datetime | None = None
        self.warned = False
        self.half_seen: datetime | None = None  # a minute joined part-way through

    # ------------------------------------------------------------ starting

    def start(self, now: datetime) -> None:
        """Load earlier candles and note the day. Refuses if another watcher is already running."""
        self.day = now.date()
        with session_scope(self.c.sessions) as s:
            row = s.get(m.WatchDay, self.day)
            if row and row.state != "done" and timedelta(0) <= now - row.last_seen < OTHER_WATCHER:
                raise AlreadyWatching("another watcher is already running (or stopped less than a minute ago)")
            if row is None:
                s.add(m.WatchDay(day=self.day, started_at=now, last_seen=now, state="waiting", detail="", market="early"))
            else:
                row.last_seen = now
            self._close_old_days(s, self.day)
        self._load_candles(now)

    def _load_candles(self, now: datetime) -> None:
        since = datetime.combine(now.date() - timedelta(days=6), rules.OPEN)
        minute = now.replace(second=0, microsecond=0)
        try:
            history = [x for x in self.data.candles(since, now) if x.at < minute]
        except Exception as e:
            log.warning("earlier candles not available: %s", e)
            history = []
        with session_scope(self.c.sessions) as s:
            for x in history:
                if s.get(m.IndexCandle, x.at) is None:
                    s.add(m.IndexCandle(at=x.at, open=x.open, high=x.high, low=x.low, close=x.close, source="history"))
            s.flush()
            rows = s.scalars(select(m.IndexCandle).where(m.IndexCandle.at >= since, m.IndexCandle.at < minute)
                             .order_by(m.IndexCandle.at))
            self.candles = [Candle(r.at, r.open, r.high, r.low, r.close) for r in rows]

    def _close_old_days(self, s: Session, today: date) -> None:
        """Trades left open when the watcher stopped before the close cannot be scored."""
        for r in s.scalars(select(m.OptionResult).join(m.OptionCall, m.OptionCall.id == m.OptionResult.call_id)
                           .where(m.OptionCall.day < today, m.OptionResult.reason.is_(None))):
            r.reason = "lost"
        for call in s.scalars(select(m.OptionCall).where(m.OptionCall.day < today, m.OptionCall.status == "called")):
            call.status = "skipped"

    # ------------------------------------------------------------ one look at the market

    def step(self, now: datetime) -> bool:
        """One look. Returns False when the day is finished."""
        if self.day != now.date():
            self.start(now)
        self._quotes, self._chain = {}, None
        t = now.time()
        if t < rules.OPEN:
            self._note(now, "waiting", "The market opens at 9:15 am.")
            return True
        if t >= rules.CLOSE:
            self._finish(now)
            return False
        try:
            spot = self.data.spot()
        except Exception as e:
            self._no_price(now, str(e))
            self._follow(now)
            return True
        finished = self._add_price(now, spot)
        self._follow(now)
        if finished:
            self.setups = [x for x in self.setups if x.expires > now]
            self.setups += rules.find_setups(self.candles, now.date())
            for headline, detail in rules.heads_up(self.candles, now.date()):
                self._send(True, f"👀 {headline}", detail)
        why_not = self._why_not(now)
        if why_not:
            self.setups = []
        else:
            self._check_triggers(now, spot)
        self._note(now, "no-data" if self._stale(now) else "watching", why_not or "", spot,
                   rules.market_type(self.candles, now.date()))
        return True

    def _add_price(self, now: datetime, spot: float) -> bool:
        """Put the price into the current candle. True if a candle was finished by it."""
        if self.last_ok and now - self.last_ok > timedelta(minutes=2):
            self.forming = None  # the half-seen candle before a gap is not a real candle
            self._load_candles(now)
        if self.last_price is None or spot != self.last_price[0]:
            self.last_price = (spot, now)
        self.last_ok, self.warned = now, False
        minute = now.replace(second=0, microsecond=0)
        f = self.forming
        if f and f.at == minute:
            self.forming = Candle(f.at, f.open, max(f.high, spot), min(f.low, spot), spot)
            return False
        self.forming = Candle(minute, spot, spot, spot, spot)
        if f is None and now.second > 10:
            self.half_seen = minute
        if f is None or f.at == self.half_seen or (self.candles and self.candles[-1].at >= f.at):
            return False
        self.candles.append(f)
        with session_scope(self.c.sessions) as s:
            if s.get(m.IndexCandle, f.at) is None:
                s.add(m.IndexCandle(at=f.at, open=f.open, high=f.high, low=f.low, close=f.close, source="live"))
        return True

    def _stale(self, now: datetime) -> bool:
        return self.last_price is None or now - self.last_price[1] > STALE

    def _why_not(self, now: datetime) -> str | None:
        """Why no new call can be made right now, in plain words, or None."""
        if self._stale(now):
            return "The Sensex price is not moving. The market may be closed today."
        if now.time() < rules.FIRST_CALL:
            return "Letting the market settle for the first 5 minutes."
        if now.time() >= rules.LAST_CALL:
            return "No new calls in the last 20 minutes."
        return None

    # ------------------------------------------------------------ making a call

    def _check_triggers(self, now: datetime, spot: float) -> None:
        self.setups = [x for x in self.setups if now < x.expires and not x.broken(spot)]
        ready: dict[str, Setup] = {}
        for x in self.setups:
            if x.crossed(spot) and (x.strategy not in ready or x.minutes > ready[x.strategy].minutes):
                ready[x.strategy] = x  # a 5-minute pattern outranks a 1-minute one
        if not ready:
            return
        self.setups = [x for x in self.setups if x.strategy not in ready]
        with session_scope(self.c.sessions) as s:
            calls = list(s.scalars(select(m.OptionCall).where(m.OptionCall.day == now.date())))
        market = rules.market_type(self.candles, now.date())
        with session_scope(self.c.sessions) as s:
            over = self._alerts_over(s, now.date())
        for key, setup in ready.items():
            own = [x for x in calls if x.strategy == key]
            counted = [x for x in own if x.status not in ("skipped", "fast")]  # those were never real trades
            if any(is_open(x) for x in own) or len(counted) >= self.c.settings.options_trades_per_strategy:
                continue
            practice = over if key in rules.MAIN else NOT_PROVEN
            try:
                self._call(now, setup, spot, market, practice)
            except Exception as e:
                log.warning("call not made: %s", e)

    def _alerts_over(self, s: Session, day: date) -> str:
        """Why no more MAIN alerts will be sent today, or an empty string."""
        cfg = self.c.settings
        sent = s.scalar(select(func.count()).select_from(m.OptionCall).where(
            m.OptionCall.day == day, m.OptionCall.alerted.is_(True))) or 0
        if sent >= cfg.options_max_calls:
            return "today's number of MAIN alerts was reached"
        if sum(nets(s, day, alerted=True)) <= -cfg.options_day_loss_limit:
            return f"today's MAIN alerts reached the {inr(cfg.options_day_loss_limit)} paper loss limit"
        return ""

    def _quote(self, symbol: str) -> Quote:
        if symbol not in self._quotes:
            self._quotes[symbol] = self.data.quote(symbol)
        return self._quotes[symbol]

    def _call(self, now: datetime, setup: Setup, spot: float, market: str, practice: str) -> bool:
        """Save a paper call and tell the phone: as MAIN, or as PRACTICE if a reason for that is given. False if none fits."""
        cfg = self.c.settings
        if self._chain is None:
            expiry = self.data.next_expiry(now.date())
            self._chain = (expiry, self.data.chain(expiry))
        expiry, rows = self._chain
        picked = rules.pick_option(rows, setup.up, spot)
        if picked is None:
            log.info("pattern seen, but no option near the usual price")
            return False
        row, note = picked
        q = self._quote(row.symbol)
        if q.ask - q.bid > rules.MAX_SPREAD or q.ask < q.bid:
            log.info("pattern seen, but the buying and selling prices are too far apart: %s", row.symbol)
            return False
        lot = self.data.lot_size(row.symbol)
        main_strategy = setup.strategy in rules.MAIN
        lots = rules.lots_for(q.ask, lot, cfg.options_budget, cfg.options_main_lots if main_strategy else cfg.options_max_lots)
        if lots == 0:
            log.info("pattern seen, but one lot costs more than the budget")
            return False
        candle = f"{'high' if setup.up else 'low'} of {setup.trigger:,.0f}"
        crossed = ("The Sensex was still below that low, so I called it." if main_strategy
                   else f"The Sensex then crossed that candle's {candle}, so I called it.")
        plans = rules.exit_plans(setup.strategy)
        call = m.OptionCall(
            day=now.date(), called_at=now, strategy=setup.strategy, rules_version=rules.RULES_VERSION,
            side="CALL" if setup.up else "PUT", symbol=row.symbol, strike=row.strike, expiry=expiry, lot_size=lot, lots=lots,
            spot=spot, price=q.ask, skip_above=q.ask + rules.skip_room(setup.strategy), candle_minutes=setup.minutes,
            why=[*setup.why, crossed],
            marks=[x.isoformat() for x in (*setup.marks, now.replace(second=0, microsecond=0))],
            note=" ".join(x for x in (note, f"Practice: {practice}." if practice else "") if x),
            market=market, alerted=not practice, ai_reason="", status="called",
            results=[m.OptionResult(plan=p.name, is_main=i == 0, target=q.ask + p.target if p.target else 0.0,
                                    stop=q.ask - p.stop, trail=p.trail or None) for i, p in enumerate(plans)])
        with session_scope(self.c.sessions) as s:
            s.add(call)
            s.flush()
            s.add(m.OptionTick(call_id=call.id, at=now, bid=q.bid, ask=q.ask))
            call_id, main = call.id, main_result(call)
            trail = f"{plans[0].trail:g}"
            stop = f"Stop at {main.stop:.2f}. Once the price is {trail} up, the stop follows {trail} below the highest price."
            late = f"Called at {now:%I:%M:%S %p}. Too late above {call.skip_above:.2f}."
            lines = [f"Buy near {q.ask:.2f}. {late}", stop,
                     f"Strategy: {rules.STRATEGIES[setup.strategy]}. {setup.why[0]} {setup.why[1]}", *([note] if note else []),
                     f"{expiry:%d %b} expiry. Paper: {lots} lots ({call.qty} units).",
                     "Paper trade, not advice."]
            short = (f"{late}\n{rules.STRATEGIES[setup.strategy]}. {stop}\n"
                     "Not proven, paper only: do not follow it with real money.")
        facts = self._facts(now, setup, market, spot)
        if practice:
            self._send(cfg.options_practice_messages, f"📝 PRACTICE: buy {title(call)} at {q.ask:.2f}", short)

        def go() -> None:
            opinion = self._ask_ai(call_id, facts)
            if practice:
                return
            if opinion:
                lines.insert(2, f"AI {'agrees' if opinion.agrees else 'DISAGREES'}: {opinion.reason}")
            self._deliver(f"🟢 MAIN: buy {title(call)}", "\n".join(lines))

        self._submit(go)
        return True

    # ------------------------------------------------------------ the AI's second opinion

    def _facts(self, now: datetime, setup: Setup, market: str, spot: float) -> dict[str, Any]:
        """What the AI is shown: Sensex prices and the proposed direction. Nothing about the owner, the money or the option."""
        today = now.date()
        five = [x for x in rules.resample(self.candles, 5) if x.at.date() == today]
        return {
            "time": f"{now:%H:%M}", "sensex_now": round(spot), "proposed": "rise" if setup.up else "fall",
            "strategy": f"{rules.STRATEGIES[setup.strategy]}: {rules.STRATEGY_HINT[setup.strategy]}",
            "why": list(setup.why), "market_according_to_rules": rules.MARKETS[market],
            "levels": {x.name: round(x.price) for x in rules.key_levels(self.candles, today)},
            "candle_format": "time, open, high, low, close",
            "last_30_one_minute_candles": [_row(x) for x in self.candles[-30:]],
            "five_minute_candles_today": [_row(x) for x in five[-40:]],
        }

    def _ask_ai(self, call_id: int, facts: dict[str, Any]) -> Opinion | None:
        """Ask and store. Returns the opinion if it came within a few seconds; a later one is still stored for scoring."""
        advisor = self.c.advisor
        if advisor is None:
            return None

        def ask() -> Opinion | None:
            try:
                with session_scope(self.c.sessions) as s:
                    if repo.ai_calls_today(s) >= self.c.settings.gemini_daily_call_budget:
                        return None
                    repo.record_ai_call(s)
                found = advisor.opinion(facts)
                with session_scope(self.c.sessions) as s:
                    call = s.get(m.OptionCall, call_id)
                    if call:
                        call.ai_agrees, call.ai_market, call.ai_reason = found.agrees, found.market, found.reason
                        call.ai_model = found.model or advisor.model_name
                return found
            except Exception as e:
                log.warning("no AI opinion: %s", e)
                return None

        try:
            return self._ai.submit(ask).result(timeout=AI_WAIT)
        except TimeoutError:
            return None

    # ------------------------------------------------------------ following calls

    def _follow(self, now: datetime) -> None:
        with session_scope(self.c.sessions) as s:
            calls = [x for x in s.scalars(select(m.OptionCall).where(m.OptionCall.day == now.date()))
                     if x.status == "called" or (x.status in FOLLOWED and any(r.reason is None for r in x.results))]
            try:
                self._quotes.update(self.data.quotes([x.symbol for x in calls]))
            except Exception as e:
                log.warning("prices of open trades: %s", e)
            for call in calls:
                was_open = is_open(call)
                self._follow_one(s, call, now)
                if call.alerted and was_open and not is_open(call):
                    self._tell_if_over(s, now)

    def _tell_if_over(self, s: Session, now: datetime) -> None:
        """Say so when the MAIN alert that just ended was the day's last. Later ones are practice, so this is sent once."""
        s.flush()
        why = self._alerts_over(s, now.date())
        self._send(bool(why) and now.time() < rules.LAST_CALL, "🔕 No more MAIN alerts today",
                   f"Reason: {why}. Practice trades carry on.\n"
                   f"See the trades: {self.c.settings.app_url}/options")

    def _follow_one(self, s: Session, call: m.OptionCall, now: datetime) -> None:
        last = s.scalar(select(m.OptionTick).where(m.OptionTick.call_id == call.id).order_by(m.OptionTick.at.desc()).limit(1))
        try:
            q = self._quote(call.symbol)
        except Exception as e:
            log.warning("no price for %s: %s", call.symbol, e)
            return
        if last and now - last.at > MISSED:
            self._lost(call)
            return
        if last is None or call.status == "called" or now - last.at >= TICK_EVERY:
            s.add(m.OptionTick(call_id=call.id, at=now, bid=q.bid, ask=q.ask))
        main = main_result(call)
        if call.status == "called":
            if now - call.called_at < rules.FILL_DELAY:
                return
            s.flush()
            minute = list(s.scalars(select(m.OptionTick).where(m.OptionTick.call_id == call.id).order_by(m.OptionTick.at)))
            call.status, call.entry_price, at_once = rules.paper_fill(
                call.price, q.ask, min(x.bid for x in minute), call.skip_above, main.stop)
            call.entry_at = call.called_at if at_once else now
            if call.status == "fast":
                self._tell_fast(call, q.ask)
            if at_once:  # live through that first minute as someone who bought immediately
                for x in minute:
                    self._look(s, call, x.bid, x.at)
                return
            for r in call.results:
                if r.trail:
                    r.stop = call.entry_price - (call.price - r.stop)  # a moving stop is measured from the price really paid
                elif touched := next((x for x in minute if x.bid <= r.stop), None):
                    self._end(s, call, r, touched.bid, "stop", now)
        self._look(s, call, q.bid, now)

    def _look(self, s: Session, call: m.OptionCall, bid: float, at: datetime) -> None:
        """Hold one selling price against every exit that is still open."""
        assert call.entry_price is not None
        for r in call.results:
            if r.reason is not None:
                continue
            best = r.best if r.best is not None else call.entry_price
            stop = rules.stop_now(call.entry_price, best, r.stop, r.trail or 0.0)
            done = rules.exit_now(bid, r.target, stop) or ((bid, "time") if at.time() >= rules.SQUARE_OFF else None)
            if done:
                self._end(s, call, r, done[0], "trail" if done[1] == "stop" and stop > r.stop else done[1], at)
            else:
                r.best = max(best, bid)

    def _tell_fast(self, call: m.OptionCall, ask: float) -> None:
        self._tell(call, f"⚡ moved fast: {title(call)}",
                   f"It went from {call.price:.2f} to {ask:.2f} within a minute. "
                   f"Too late to buy: it now costs {ask - call.price:.2f} more than the call. "
                   "I follow it as if bought at once and score it apart from the rest.")

    def _end(self, s: Session, call: m.OptionCall, r: m.OptionResult, price: float, reason: str, now: datetime) -> None:
        assert call.entry_price is not None
        r.exit_price, r.reason, r.exit_at = price, reason, now
        r.net = rules.net_result(call.entry_price, price, call.qty, costs(self.c.settings, call.day))
        if r.is_main:
            s.flush()
            self._tell_result(s, call, r)

    def _lost(self, call: m.OptionCall) -> None:
        if call.status == "called":
            call.status = "skipped"
            return
        was_open = main_result(call).reason is None
        for r in call.results:
            if r.reason is None:
                r.reason = "lost"
        if was_open:
            self._tell(call, f"⚠ Lost track of {title(call)}",
                       "Prices were missing for more than 3 minutes. If you hold it, check your broker app now. "
                       "This one is not scored.")

    def _tell_result(self, s: Session, call: m.OptionCall, r: m.OptionResult) -> None:
        words = {"target": "Target hit", "stop": "Stop hit", "trail": "Moving stop hit", "time": "Closed, market is ending"}
        fast = call.status == "fast"
        got = nets(s, call.day, alerted=call.alerted, status=call.status)
        kind = "Moved-fast trades" if fast else "MAIN" if call.alerted else "Practice"
        self._tell(call, f"{'✅' if (r.net or 0) > 0 else '❌'} {words[r.reason or 'time']}: {title(call)}", "\n".join([
            f"{'If bought at once: b' if fast else 'B'}ought {call.entry_price:.2f}, sold {r.exit_price:.2f}: "
            f"{inr(r.net, signed=True)} on paper after charges.",
            f"{kind} today: {sum(n > 0 for n in got)} right out of {len(got)}, {inr(sum(got), signed=True)}"]))

    # ------------------------------------------------------------ messages and status

    def _tell(self, call: m.OptionCall, subject: str, body: str) -> None:
        """A later message about a call, with the same label as its first one."""
        self._send(call.alerted or self.c.settings.options_practice_messages,
                   f"{'MAIN' if call.alerted else 'PRACTICE'} {subject}", body)

    def _send(self, wanted: bool, subject: str, body: str) -> None:
        """Send in the background."""
        if wanted:
            self._submit(lambda: self._deliver(subject, body))

    def _deliver(self, subject: str, body: str) -> None:
        """The log shows how long the messenger took to accept it. A longer wait than that happened on the phone's side."""
        log.info("message: %s", subject)
        for n in phone(self.c):
            began = clock.monotonic()
            try:
                n.send(subject, f"<p>{escape(body)}</p>", body)
                log.info("%s accepted it after %.1f s", n.name, clock.monotonic() - began)
            except Exception as e:
                log.error("%s message failed: %s", n.name, e)

    def _no_price(self, now: datetime, error: str) -> None:
        log.warning("no Sensex price: %s", error)
        since = self.last_ok or now
        self.last_ok = since
        if now - since > timedelta(minutes=1):
            self.setups = []
            if not self.warned:
                self.warned = True
                self._send(True, f"⚠ No prices from {self.data.name}",
                           f"I cannot see the market, so I am making no calls. {error}")
        self._note(now, "no-data", f"No prices from {self.data.name}: {error}")

    def _note(self, now: datetime, state: str, detail: str, spot: float | None = None, market: str | None = None) -> None:
        with session_scope(self.c.sessions) as s:
            row = s.get(m.WatchDay, now.date())
            if row:
                row.last_seen, row.state, row.detail = now, state, detail
                row.spot = spot if spot is not None else row.spot
                row.market = market if market is not None else row.market

    def _finish(self, now: datetime) -> None:
        with session_scope(self.c.sessions) as s:
            for call in s.scalars(select(m.OptionCall).where(m.OptionCall.day == now.date())):
                if call.status == "called" or any(r.reason is None for r in call.results if call.status in FOLLOWED):
                    self._lost(call)
            s.flush()
            row = s.get(m.WatchDay, now.date())
            if row is None:
                return
            row.last_seen, row.state, row.detail = now, "done", "The market has closed."
            saw_market = s.scalar(select(m.IndexCandle.at).where(m.IndexCandle.at >= datetime.combine(now.date(), rules.OPEN))
                                  .limit(1)) is not None
            if row.summary_sent or not saw_market:
                return
            row.summary_sent = True
            self._send(True, f"📋 {now:%a %d %b}: day finished", self._summary(s, now.date()))
        self._keep_prices(now)

    def _keep_prices(self, now: datetime) -> None:
        """Save the day's option prices, so later tests need no estimates. In the backups folder, so they are copied to S3."""
        today = [x for x in self.candles if x.at.date() == now.date()]
        path = self.c.settings.data_dir / "backups" / "option-prices" / f"{now:%Y-%m-%d}.json.gz"
        if not today or path.exists():
            return
        try:
            expiry = self.data.next_expiry(now.date())
            rows = self.data.option_minutes(expiry, min(x.low for x in today) - PRICES_WITHIN,
                                            max(x.high for x in today) + PRICES_WITHIN)
            if rows:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(gzip.compress(json.dumps({"day": f"{now:%Y-%m-%d}", "expiry": expiry.isoformat(),
                                                           "columns": "time, open, high, low, close, volume, open interest",
                                                           "options": rows}).encode()))
                log.info("saved minute prices of %d options", len(rows))
        except Exception as e:
            log.warning("option prices of the day not saved: %s", e)

    def _summary(self, s: Session, day: date) -> str:
        def line(name: str, got: list[float]) -> str:
            return f"{name}: {sum(n > 0 for n in got)} of {len(got)} right, {inr(sum(got), signed=True)}"

        by: dict[str, list[float]] = {k: [] for k in rules.STRATEGIES}
        for call in s.scalars(select(m.OptionCall).where(m.OptionCall.day == day, m.OptionCall.status == "bought")):
            net = main_result(call).net
            if net is not None:
                by.setdefault(call.strategy, []).append(net)
        if not any(by.values()) and not nets(s, day, status="fast"):
            return f"No scored trades today.\nDetails: {self.c.settings.app_url}/options"
        rows = sorted(((rules.STRATEGIES.get(k, k), v) for k, v in by.items() if k not in rules.MAIN), key=lambda x: -sum(x[1]))
        fast = nets(s, day, status="fast")
        extra = [line("Moved fast, if bought at once (not counted above)", fast)] if fast else []
        return "\n".join([line("MAIN", nets(s, day, alerted=True)), "", "Practice, best first:",
                          *(line(n, v) for n, v in rows), *extra, "", f"Details: {self.c.settings.app_url}/options"])


def _row(c: Candle) -> list[str | int]:
    return [f"{c.at:%H:%M}", round(c.open), round(c.high), round(c.low), round(c.close)]


def title(call: m.OptionCall) -> str:
    return f"Sensex {call.strike:.0f} {call.side}"


def run(c: Container) -> str:
    """Watch until the market closes. Returns a line describing how it ended."""
    if c.options is None:
        return "No price feed is connected: set UPSTOX_TOKEN in .env"
    now = repo.now_ist()
    if now.weekday() >= 5:
        return "The market is closed at the weekend"
    if now.time() >= rules.CLOSE:
        return "The market has closed for today (it is open 9:15 am to 3:30 pm)"
    w = Watcher(c, c.options)
    w.start(now)
    if not phone(c):
        log.warning("Telegram is not set up: calls will only show on the website")
    while True:
        began = clock.monotonic()
        try:
            if not w.step(repo.now_ist()):
                return "The market has closed"
        except AlreadyWatching:
            raise
        except Exception:
            log.exception("one look at the market failed; carrying on")
        clock.sleep(max(0.5, LOOK_EVERY - (clock.monotonic() - began)))
