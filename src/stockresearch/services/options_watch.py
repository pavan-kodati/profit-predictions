"""The all-day Sensex watcher (plan v6): reads prices, paper trades five strategies side by side, sends the best-suited
calls to Telegram, and asks the AI for a second opinion.

`Watcher.step(now)` does one look at the market; `run` repeats it every few seconds until the market closes. Everything is
saved as it happens, so the watcher can be restarted at any time.
"""

from __future__ import annotations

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


class AlreadyWatching(RuntimeError):
    pass


def costs(s: Settings, day: date) -> rules.OptionCosts:
    return rules.OptionCosts(brokerage_per_order=s.brokerage_per_order, exchange_rate=rules.exchange_rate(day))


def phone(c: Container) -> list[Notifier]:
    """Calls go to Telegram only, never by email."""
    return [n for n in c.notifiers if n.name == "telegram"]


def main_result(call: m.OptionCall) -> m.OptionResult:
    return next(r for r in call.results if r.is_main)


def nets(s: Session, day: date, alerted_only: bool = False) -> list[float]:
    """Results after charges of the day's scored calls."""
    q = (select(m.OptionResult.net).join(m.OptionCall, m.OptionCall.id == m.OptionResult.call_id)
         .where(m.OptionCall.day == day, m.OptionResult.is_main.is_(True), m.OptionResult.net.is_not(None)))
    if alerted_only:
        q = q.where(m.OptionCall.alerted.is_(True))
    return [n for n in s.scalars(q) if n is not None]


def is_open(call: m.OptionCall) -> bool:
    return call.status == "called" or (call.status == "bought" and main_result(call).reason is None)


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
        why_silent = self._alerts_off(now, calls)
        # Only strategies that suit the market have a say: an unsuited background trade must not block a good alert.
        sides = {x.up for k, x in ready.items() if rules.suits(k, market)} | {
            x.side == "CALL" for x in calls if is_open(x) and rules.suits(x.strategy, x.market)}
        for key, setup in ready.items():
            own = [x for x in calls if x.strategy == key and x.status != "skipped"]  # a skipped call was never a trade
            if any(is_open(x) for x in own) or len(own) >= self.c.settings.options_trades_per_strategy:
                continue
            silent = why_silent or (
                "it does not suit this kind of market" if not rules.suits(key, market)
                else "the strategies disagree about the direction" if len(sides) > 1 else "")
            try:
                if self._call(now, setup, spot, market, silent) and not silent:
                    why_silent = "you already have an alert to follow"
            except Exception as e:
                log.warning("call not made: %s", e)

    def _alerts_off(self, now: datetime, calls: list[m.OptionCall]) -> str:
        """Why calls are only traded in the background for now, or an empty string."""
        if any(is_open(x) for x in calls if x.alerted):
            return "you already have an alert to follow"
        with session_scope(self.c.sessions) as s:
            return self._alerts_over(s, now.date())

    def _alerts_over(self, s: Session, day: date) -> str:
        """Why no more alerts will be sent today, or an empty string."""
        cfg = self.c.settings
        sent = s.scalar(select(func.count()).select_from(m.OptionCall).where(
            m.OptionCall.day == day, m.OptionCall.alerted.is_(True))) or 0
        if sent >= cfg.options_max_calls:
            return "today's number of alerts was reached"
        if sum(nets(s, day, alerted_only=True)) <= -cfg.options_day_loss_limit:
            return f"today's alerts reached the {inr(cfg.options_day_loss_limit)} paper loss limit"
        return ""

    def _quote(self, symbol: str) -> Quote:
        if symbol not in self._quotes:
            self._quotes[symbol] = self.data.quote(symbol)
        return self._quotes[symbol]

    def _call(self, now: datetime, setup: Setup, spot: float, market: str, silent: str) -> bool:
        """Save a paper call, and send it if it is not `silent` (the reason for staying silent). False if none fits."""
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
        lots = rules.lots_for(q.ask, lot, cfg.options_budget, cfg.options_max_lots)
        if lots == 0:
            log.info("pattern seen, but one lot costs more than the budget")
            return False
        candle = f"{'high' if setup.up else 'low'} of {setup.trigger:,.0f}"
        call = m.OptionCall(
            day=now.date(), called_at=now, strategy=setup.strategy, rules_version=rules.RULES_VERSION,
            side="CALL" if setup.up else "PUT", symbol=row.symbol, strike=row.strike, expiry=expiry, lot_size=lot, lots=lots,
            spot=spot, price=q.ask, skip_above=q.ask + rules.SKIP_POINTS, candle_minutes=setup.minutes,
            why=[*setup.why, f"The Sensex then crossed that candle's {candle}, so I called it."],
            marks=[x.isoformat() for x in (*setup.marks, now.replace(second=0, microsecond=0))],
            note=" ".join(x for x in (note, f"Paper only, no alert: {silent}." if silent else "") if x),
            market=market, alerted=not silent, ai_reason="", status="called",
            results=[m.OptionResult(plan=p.name, is_main=i == 0, target=q.ask + p.target, stop=q.ask - p.stop)
                     for i, p in enumerate(rules.exit_plans(cfg.options_target_points, cfg.options_stop_points))])
        with session_scope(self.c.sessions) as s:
            s.add(call)
            s.flush()
            s.add(m.OptionTick(call_id=call.id, at=now, bid=q.bid, ask=q.ask))
            call_id, main = call.id, main_result(call)
            lines = [f"Buy near {q.ask:.2f} (skip it if above {call.skip_above:.2f})",
                     f"Sell at {main.target:.2f} | Stop at {main.stop:.2f}",
                     f"Strategy: {rules.STRATEGIES[setup.strategy]}. {setup.why[0]} {setup.why[1]}", *([note] if note else []),
                     f"{now:%I:%M %p}, {expiry:%d %b} expiry. Paper: {lots} lots ({call.qty} units).",
                     "Paper trade, not advice."]
        facts = self._facts(now, setup, market, spot)

        def go() -> None:
            opinion = self._ask_ai(call_id, facts)
            if silent:
                return
            if opinion:
                lines.insert(2, f"AI {'agrees' if opinion.agrees else 'DISAGREES'}: {opinion.reason}")
            self._deliver(f"🟢 BUY {title(call)}", "\n".join(lines))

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
                     if x.status == "called" or (x.status == "bought" and any(r.reason is None for r in x.results))]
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
        """Say so when the alert that just ended was the day's last. Later calls are silent, so this is sent once."""
        s.flush()
        why = self._alerts_over(s, now.date())
        self._send(bool(why) and now.time() < rules.LAST_CALL, "🔕 No more alerts today",
                   f"Reason: {why}. I keep trading on paper without messages, so silence does not mean the market is quiet.\n"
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
            lowest = s.scalar(select(func.min(m.OptionTick.bid)).where(m.OptionTick.call_id == call.id)) or q.bid
            fill = rules.paper_fill(call.price, q.ask, q.bid, lowest, call.skip_above, main.target, main.stop)
            if fill is None:
                call.status = "skipped"
                self._send(call.alerted, f"⏭ Skip {title(call)}", f"The price moved to {q.ask:.2f} within a minute, too far from "
                                                                  f"{call.price:.2f}. Not bought on paper, so not scored.")
                return
            call.status, call.entry_price, call.entry_at = "bought", fill, now
            for r in call.results:
                if lowest <= r.stop:  # already stopped out during that first minute
                    self._end(s, call, r, lowest, "stop", now)
        assert call.entry_price is not None
        ending = now.time() >= rules.SQUARE_OFF
        for r in call.results:
            if r.reason is not None:
                continue
            done = rules.exit_now(q.bid, r.target, r.stop) or ((q.bid, "time") if ending else None)
            if done is None:
                continue
            self._end(s, call, r, done[0], done[1], now)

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
            self._send(call.alerted, f"⚠ Lost track of {title(call)}",
                       "Prices were missing for more than 3 minutes. If you hold it, check your broker app now. "
                       "This one is not scored.")

    def _tell_result(self, s: Session, call: m.OptionCall, r: m.OptionResult) -> None:
        words = {"target": "✅ Target hit", "stop": "❌ Stop hit", "time": "⏹ Closed, market is ending"}
        got = nets(s, call.day, alerted_only=True)
        self._send(call.alerted, f"{words[r.reason or 'time']}: {title(call)}", "\n".join([
            f"Bought {call.entry_price:.2f}, sold {r.exit_price:.2f}: {inr(r.net, signed=True)} on paper after charges.",
            f"Alerts today: {sum(n > 0 for n in got)} right out of {len(got)}, {inr(sum(got), signed=True)}"]))

    # ------------------------------------------------------------ messages and status

    def _send(self, wanted: bool, subject: str, body: str) -> None:
        """Send in the background. Calls that were never sent as alerts stay quiet to the end."""
        if wanted:
            self._submit(lambda: self._deliver(subject, body))

    def _deliver(self, subject: str, body: str) -> None:
        log.info("message: %s", subject)
        for n in phone(self.c):
            try:
                n.send(subject, f"<p>{escape(body)}</p>", body)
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
                if call.status == "called" or any(r.reason is None for r in call.results if call.status == "bought"):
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

    def _summary(self, s: Session, day: date) -> str:
        def line(name: str, got: list[float]) -> str:
            return f"{name}: {sum(n > 0 for n in got)} of {len(got)} right, {inr(sum(got), signed=True)}"

        by: dict[str, list[float]] = {k: [] for k in rules.STRATEGIES}
        for call in s.scalars(select(m.OptionCall).where(m.OptionCall.day == day, m.OptionCall.status == "bought")):
            net = main_result(call).net
            if net is not None:
                by.setdefault(call.strategy, []).append(net)
        if not any(by.values()):
            return f"No scored trades today.\nDetails: {self.c.settings.app_url}/options"
        rows = sorted(((rules.STRATEGIES.get(k, k), v) for k, v in by.items()), key=lambda x: -sum(x[1]))
        return "\n".join([line("Alerts sent to you", nets(s, day, alerted_only=True)), "", "All paper trades, best first:",
                          *(line(n, v) for n, v in rows), "", f"Details: {self.c.settings.app_url}/options"])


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
