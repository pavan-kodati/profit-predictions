from __future__ import annotations

import gzip
import json
import math
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from stockresearch import cli
from stockresearch.adapters.gemini import GeminiAdvisor, parse_opinion
from stockresearch.adapters.groww import GrowwData, GrowwLoginError, totp
from stockresearch.adapters.http import SourceUnavailable
from stockresearch.container import Container
from stockresearch.db import models as m
from stockresearch.db.session import session_scope
from stockresearch.domain import options as rules
from stockresearch.domain.options import Opinion, Quote, Setup
from stockresearch.services import options_report, options_watch, repo
from stockresearch.services.options_watch import AlreadyWatching, Watcher, main_result
from stockresearch.web.app import create_app
from tests.fake_options import BASE, DAY, FakeOptions, flat_history, full_day_history


class Phone:
    name = "telegram"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, subject: str, html: str, text: str) -> None:
        self.sent.append((subject, text))


class Mailbox(Phone):
    name = "email"


def at(h: int, mi: int, s: int = 0) -> datetime:
    return datetime.combine(DAY, time(h, mi, s))


def breakout(sign: int, after: float):
    """Quiet until 9:32, then a clear one-minute move of 20 points; `after` is the drift per minute from there."""
    def path(now: datetime) -> float:
        mins = (now - at(9, 15)).total_seconds() / 60
        quiet = 6 * math.sin(mins * 2.1)
        if mins < 17:
            return BASE + quiet
        burst = min(mins - 17, 1.1) * 18
        return BASE + sign * (burst + max(0.0, mins - 18.1) * after) + quiet * 0.1
    return path


def turning(path, when: datetime, drift: float):
    """`path` until `when`, then a steady `drift` per minute."""
    return lambda now: path(min(now, when)) + max(0.0, (now - when).total_seconds() / 60) * drift


def drive(c: Container, data: FakeOptions, start: datetime, end: datetime, w: Watcher | None = None, every: int = 4) -> Watcher:
    w = w or Watcher(c, data, submit=lambda fn: fn())
    now = start
    while now <= end:
        data.now = now
        if not w.step(now):
            break
        now += timedelta(seconds=every)
    return w


@pytest.fixture()
def phone(container: Container) -> Phone:
    p = Phone()
    container.notifiers = [p, Mailbox()]
    return p


def calls(c: Container) -> list[m.OptionCall]:
    with session_scope(c.sessions) as s:
        return list(s.scalars(select(m.OptionCall).order_by(m.OptionCall.id)))


def test_a_winning_call_from_pattern_to_result(container: Container, phone: Phone) -> None:
    path = breakout(1, 4)  # up for 30 minutes, then back down
    data = FakeOptions(turning(path, at(10, 2), -12), flat_history())
    drive(container, data, at(9, 14), at(10, 15))
    call = calls(container)[0]
    assert call.side == "CALL" and call.status == "bought" and call.lots == 7 and len(call.why) == 3
    assert call.entry_at and call.entry_at - call.called_at >= timedelta(seconds=60)  # not the price at the alert
    r = main_result(call)
    assert r.reason == "trail" and r.best and r.exit_price and r.net is not None and call.entry_price is not None
    assert r.best - 22 < r.exit_price <= r.best - 20 and r.exit_price > call.entry_price + 25  # let the winner run past 10 points
    assert 0 < r.net < (r.exit_price - call.entry_price) * 140  # charges taken off
    old = next(x for x in call.results if x.plan == "10 up, 10 down")
    assert old.reason == "target" and old.net and old.net < r.net
    assert phone.sent[0][0].startswith("📝 PRACTICE: buy Sensex") and "Not proven" in phone.sent[0][1]
    assert any(x[0].startswith("PRACTICE ✅ Moving stop hit") for x in phone.sent)
    assert container.notifiers[1].sent == []  # type: ignore[attr-defined]  # never by email


def test_a_falling_market_calls_a_put(container: Container, phone: Phone) -> None:
    drive(container, FakeOptions(breakout(-1, 6), flat_history()), at(9, 14), at(9, 40))
    assert calls(container)[0].side == "PUT"


def test_a_losing_call_hits_the_stop(container: Container, phone: Phone) -> None:
    drive(container, FakeOptions(breakout(1, -5), flat_history()), at(9, 14), at(9, 58))
    call = calls(container)[0]
    r = main_result(call)
    assert r.reason == "stop" and r.net is not None and r.net < 0 and r.exit_price is not None and r.exit_price <= r.stop
    tight = next(x for x in call.results if x.plan == "10 up, 10 down")
    assert tight.exit_at and r.exit_at and tight.exit_at < r.exit_at


def test_a_stop_within_the_first_minute_is_a_loss(container: Container, phone: Phone) -> None:
    drive(container, FakeOptions(breakout(1, -80), flat_history()), at(9, 14), at(9, 36))
    call = calls(container)[0]
    r = main_result(call)
    assert call.entry_price == call.price and r.reason == "stop" and r.net is not None and r.net < -2800
    assert r.exit_at and r.exit_at - call.called_at < timedelta(seconds=60)  # when it touched the stop, not a minute later


def test_a_fast_winner_is_scored_apart(container: Container, phone: Phone) -> None:
    path = breakout(1, 40)
    data = FakeOptions(turning(path, at(9, 40), -60), flat_history())
    drive(container, data, at(9, 14), at(9, 43))
    call = calls(container)[0]
    r = main_result(call)
    assert call.status == "fast" and call.entry_price == call.price and r.reason == "trail" and r.net and r.net > 0
    assert any(x[0].startswith("PRACTICE ⚡ moved fast") and "Too late to buy" in x[1] for x in phone.sent)
    with session_scope(container.sessions) as s:
        t, p = options_report.today(s, at(9, 43)), options_report.progress(s)
        assert t.fast.calls == p.fast.calls >= 1 and call.id not in [v.call.id for v in t.calls if v.state in ("win", "loss")]
        assert p.total.net == t.score.net == sum(options_watch.nets(s, DAY))  # the fast winner is in neither


def test_flat_market_sends_no_alerts_and_one_summary(container: Container, phone: Phone) -> None:
    data = FakeOptions(lambda now: BASE + 5 * math.sin(now.minute * 60 + now.second), flat_history())
    w = drive(container, data, at(9, 14), at(15, 31), every=20)
    w.step(at(15, 31, 30))
    assert not [x for x in calls(container) if x.alerted]
    assert sum("day finished" in x[0] for x in phone.sent) == 1 and not any(x[0].startswith("🟢") for x in phone.sent)
    saved = container.settings.data_dir / "backups" / "option-prices" / f"{DAY}.json.gz"
    assert json.loads(gzip.decompress(saved.read_bytes()))["options"][0]["strike"] == 78000


def test_open_trade_is_closed_before_the_market_ends(container: Container, phone: Phone) -> None:
    drive(container, FakeOptions(breakout(1, 0), flat_history()), at(9, 14), at(15, 31), every=10)
    first = calls(container)[0]
    r = main_result(first)
    assert r.reason == "time" and r.exit_at and r.exit_at.time() >= time(15, 15) and r.net is not None
    assert sum(x.strategy == first.strategy for x in calls(container)) == 1  # one open trade at a time for each strategy


def test_restart_carries_on_with_the_open_trade(container: Container, phone: Phone) -> None:
    data = FakeOptions(breakout(1, 1), flat_history())
    drive(container, data, at(9, 14), at(9, 38))
    assert main_result(calls(container)[0]).reason is None
    with pytest.raises(AlreadyWatching):
        Watcher(container, data).start(at(9, 38, 10))
    before = main_result(calls(container)[0]).best
    drive(container, data, at(9, 39, 30), at(10, 20))
    after = main_result(calls(container)[0])
    assert len(calls(container)) == 1 and before and after.best and after.best > before + 15  # the highest price is remembered
    assert next(x for x in calls(container)[0].results if x.plan == "10 up, 10 down").reason == "target"


def test_missing_prices_are_never_scored(container: Container, phone: Phone) -> None:
    data = FakeOptions(breakout(1, 1), flat_history())
    w = drive(container, data, at(9, 14), at(9, 38))
    data.down = True
    drive(container, data, at(9, 38, 4), at(9, 43), w)
    data.down = False
    drive(container, data, at(9, 43, 4), at(9, 44), w)
    r = main_result(calls(container)[0])
    assert r.reason == "lost" and r.net is None
    subjects = [x[0] for x in phone.sent]
    assert sum(x.startswith("⚠ No prices") for x in subjects) == 1
    assert any(x.startswith("PRACTICE ⚠ Lost track") for x in subjects)


def test_break_of_yesterdays_low_is_the_main_call_once_a_day(container: Container, phone: Phone) -> None:
    drive(container, FakeOptions(breakout(-1, 3), full_day_history()), at(9, 14), at(11, 0), every=8)
    main = [x for x in calls(container) if x.alerted]
    assert [(x.strategy, x.side, x.lots) for x in main] == [("lowbreak", "PUT", 2)]
    assert main_result(main[0]).trail == 30 and all(not x.alerted for x in calls(container) if x.strategy != "lowbreak")
    sent = [x for x in phone.sent if x[0].startswith("🟢 MAIN: buy")]
    assert f"Too late above {main[0].price + 30:.2f}" in sent[0][1]
    assert len(sent) == 1 and "Yesterday the Sensex never went below 77,990" in sent[0][1]
    assert sum("broke yesterday's low" in x[0] for x in phone.sent) == 1


def test_loss_limit_ends_main_alerts_and_is_said_once(container: Container, phone: Phone) -> None:
    container.settings.options_day_loss_limit = 500
    path = breakout(-1, 0)  # falls through the low, then climbs back until the stop is hit
    data = FakeOptions(lambda now: path(now) + max(0.0, (now - at(9, 38)).total_seconds() / 60) * 10, full_day_history())
    drive(container, data, at(9, 14), at(10, 30), every=8)
    over = [x for x in phone.sent if x[0].startswith("🔕 No more MAIN alerts")]
    assert len(over) == 1 and "loss limit" in over[0][1]
    assert any(x[0].startswith("MAIN ❌ Stop hit") for x in phone.sent)


def test_messages_say_when_it_is_too_late_and_the_log_says_how_long_they_took(
        container: Container, phone: Phone, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="stockresearch.services.options_watch")
    drive(container, FakeOptions(breakout(1, 4), flat_history()), at(9, 14), at(9, 36))
    call = calls(container)[0]
    first = phone.sent[0][1].splitlines()[0]
    assert first == f"Called at {call.called_at:%I:%M:%S %p}. Too late above {call.price + 5:.2f}."
    assert "telegram accepted it after" in caplog.text


def test_practice_messages_can_be_switched_off(container: Container, phone: Phone) -> None:
    container.settings.options_practice_messages = False
    drive(container, FakeOptions(breakout(1, -5), flat_history()), at(9, 14), at(9, 58))
    assert calls(container) and not any("PRACTICE" in x[0] for x in phone.sent)


def test_wide_price_gap_is_refused(container: Container, phone: Phone) -> None:
    data = FakeOptions(breakout(1, 6), flat_history())
    data.spread = 5
    drive(container, data, at(9, 14), at(9, 45))
    assert calls(container) == []


def test_holiday_feed_that_never_moves(container: Container, phone: Phone) -> None:
    drive(container, FakeOptions(lambda now: BASE), at(9, 14), at(9, 40), every=20)
    with session_scope(container.sessions) as s:
        day = s.get(m.WatchDay, DAY)
        assert day and day.state == "no-data" and "closed today" in day.detail


def test_pages_show_the_call_and_the_score(container: Container, phone: Phone, monkeypatch: pytest.MonkeyPatch) -> None:
    container.settings.stock_jobs_enabled = False
    data = FakeOptions(breakout(1, 4), flat_history())
    container.options = data
    drive(container, data, at(9, 14), at(9, 55))
    with session_scope(container.sessions) as s:  # one finished trade, so that every part of the pages is shown
        call = calls(container)[0]
        same = {c.name: getattr(call, c.name) for c in m.OptionCall.__table__.columns if c.name != "id"}
        s.add(m.OptionCall(**same, results=[m.OptionResult(
            plan=main_result(call).plan, is_main=True, target=0, stop=190, trail=20, best=240, exit_price=219.5,
            exit_at=at(9, 50), reason="trail", net=1200)]))
    monkeypatch.setattr(repo, "now_ist", lambda: at(9, 55, 10))
    web = TestClient(create_app(container), base_url="http://testserver")
    assert web.get("/options", follow_redirects=False).status_code == 303
    web.post("/login", data={"username": "pavan", "password": "correct-horse-battery"})
    page = web.get("/").text
    assert "Why I called it" in page and "Open now" in page and "Practice" in page
    assert 'data-live="1"' in page and "Stocks (paused)" in page
    assert web.get("/options/progress").status_code == 200
    assert web.get("/picks").status_code == 200
    assert web.get("/options?day=2026-12-01").status_code == 200
    with session_scope(container.sessions) as s:
        first = calls(container)[0].id
        t = options_report.today(s, at(9, 55, 10), call_id=first)
        chart = json.loads(t.sensex_chart)
        call = calls(container)[0]
        assert chart["candles"][chart["marks"][2]][0] == f"{call.called_at:%H:%M}"
        p = options_report.progress(s)
        assert p.total.calls >= 1 and p.total.net == pytest.approx(sum(x.score.net for x in p.strategies))
        assert p.total.calls == sum(x.calls for _, x in p.ai) and len(p.strategies) == 6


def test_pages_before_the_first_day(container: Container) -> None:
    web = TestClient(create_app(container), base_url="http://testserver")
    web.post("/login", data={"username": "pavan", "password": "correct-horse-battery"})
    assert "Not connected to a price feed yet" in web.get("/options").text
    assert "No finished trades yet" in web.get("/options/progress").text


class FakeAdvisor:
    model_name = "test-model"

    def __init__(self, error: bool = False) -> None:
        self.error, self.seen = error, []

    def opinion(self, facts: dict) -> Opinion:
        self.seen.append(facts)
        if self.error:
            raise SourceUnavailable("busy")
        return Opinion(False, "flat", "The move looks tired.")


def test_ai_opinion_is_saved_and_sent_but_changes_nothing(container: Container, phone: Phone) -> None:
    ai = container.advisor = FakeAdvisor()
    drive(container, FakeOptions(breakout(-1, 4), full_day_history()), at(9, 14), at(9, 40))
    call = next(x for x in calls(container) if x.strategy == "lowbreak")
    assert call.ai_agrees is False and call.ai_market == "flat" and call.ai_model == "test-model"
    assert call.alerted and call.status == "bought"  # it disagreed, and the trade still went ahead
    assert "AI DISAGREES: The move looks tired." in next(x[1] for x in phone.sent if x[0].startswith("🟢 MAIN"))
    sent = json.dumps(ai.seen[0])
    assert "sensex_now" in sent and not [x for x in (call.symbol, "lots", "pavan", "30000") if x in sent]


def test_a_failing_or_used_up_ai_never_stops_an_alert(container: Container, phone: Phone) -> None:
    ai = container.advisor = FakeAdvisor(error=True)
    drive(container, FakeOptions(breakout(-1, 4), full_day_history()), at(9, 14), at(9, 36))
    sent = next(x for x in phone.sent if x[0].startswith("🟢 MAIN"))
    assert calls(container)[0].ai_agrees is None and "AI" not in sent[1]
    asked, container.settings.gemini_daily_call_budget = len(ai.seen), 0
    options_watch.Watcher(container, FakeOptions(lambda now: BASE), submit=lambda fn: fn())._ask_ai(1, {})
    assert len(ai.seen) == asked


def test_ai_replies_are_checked() -> None:
    good = parse_opinion('```json\n{"market": "up", "agrees": true, "reason": "Steady  rise."}\n```')
    assert good == Opinion(True, "up", "Steady rise.")
    for bad in ("", '{"market": "moon", "agrees": true, "reason": "x"}', '{"market": "up", "reason": "x"}'):
        with pytest.raises(ValueError):
            parse_opinion(bad)


def test_the_next_model_is_asked_when_one_is_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    def ask(self: GeminiAdvisor, model: str, prompt: str) -> str:
        if model != "lite" or not works:
            raise RuntimeError("503 UNAVAILABLE")
        return '{"market": "up", "agrees": true, "reason": "Steady."}'

    monkeypatch.setattr(GeminiAdvisor, "_ask", ask)
    works, ai = True, GeminiAdvisor("k", "main, lite")
    assert ai.opinion({}).model == "lite"
    works = False
    with pytest.raises(SourceUnavailable, match=r"main.*lite"):
        ai.opinion({})


def setup(strategy: str, up: bool, now: datetime) -> Setup:
    return Setup(strategy, up, BASE - 1 if up else BASE + 1, BASE - 50 if up else BASE + 50, now + timedelta(minutes=3), 1,
                 ("First.", "Second."), (now, now))


def ready(container: Container, monkeypatch: pytest.MonkeyPatch, market: str, *made: tuple[str, bool]) -> Watcher:
    """A watcher whose patterns are all about to be crossed, in the given kind of market."""
    monkeypatch.setattr(rules, "market_type", lambda *_: market)
    data, now = FakeOptions(lambda now: BASE), at(10, 0)
    data.now = now
    w = Watcher(container, data, submit=lambda fn: fn())
    w.setups = [setup(k, up, now) for k, up in made]
    w._check_triggers(now, BASE)
    return w


def test_only_the_tested_strategy_is_sent_as_main(
        container: Container, phone: Phone, monkeypatch: pytest.MonkeyPatch) -> None:
    ready(container, monkeypatch, "up", ("burst", True), ("lowbreak", False), ("failed", False))
    got = {x.strategy: x for x in calls(container)}
    assert set(got) == {"burst", "lowbreak", "failed"} and [k for k, x in got.items() if x.alerted] == ["lowbreak"]
    assert "no better than chance" in got["burst"].note and not got["lowbreak"].note
    assert sorted(x[0].split(":")[0] for x in phone.sent) == ["📝 PRACTICE", "📝 PRACTICE", "🟢 MAIN"]


def test_each_strategy_stops_at_its_own_daily_limit(
        container: Container, phone: Phone, monkeypatch: pytest.MonkeyPatch) -> None:
    container.settings.options_trades_per_strategy = 2
    w = ready(container, monkeypatch, "up", ("ema9", True))
    for _ in range(3):
        with session_scope(container.sessions) as s:
            for x in s.scalars(select(m.OptionCall)):
                x.status = "bought"
                main_result(x).reason = "target"
        w.setups = [setup("ema9", True, at(10, 0)), setup("burst", True, at(10, 0))]
        w._check_triggers(at(10, 0), BASE)
    names = [x.strategy for x in calls(container)]
    assert names.count("ema9") == 2 and names.count("burst") == 2


def test_skipped_calls_do_not_use_up_the_daily_limit(
        container: Container, phone: Phone, monkeypatch: pytest.MonkeyPatch) -> None:
    container.settings.options_trades_per_strategy = 1
    w = ready(container, monkeypatch, "up", ("ema9", True))
    with session_scope(container.sessions) as s:
        for x in s.scalars(select(m.OptionCall)):
            x.status = "skipped"
    w.setups = [setup("ema9", True, at(10, 0))]
    w._check_triggers(at(10, 0), BASE)
    assert len(calls(container)) == 2


def test_stock_jobs_do_nothing_while_paused(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from stockresearch import config

    monkeypatch.setattr(config, "get_settings", lambda: config.Settings(_env_file=None))  # type: ignore[call-arg]
    monkeypatch.setattr(cli, "_container", lambda: pytest.fail("a paused job must not start"))
    for job in ("publish", "market-close", "practice-weekly"):
        assert cli.main([job]) == 0
    assert "paused" in capsys.readouterr().out


def test_not_connected_message(container: Container) -> None:
    assert "UPSTOX_TOKEN" in options_watch.run(container)


# ---------------------------------------------------------------- Groww client

class Reply:
    def __init__(self, body: dict, status: int = 200) -> None:
        self.body, self.status_code = body, status

    def json(self) -> dict:
        return self.body


class FakeHttp:
    def __init__(self, replies: list[Reply]) -> None:
        self.replies, self.seen = replies, []

    def get(self, url: str, **kw) -> Reply:
        self.seen.append(("GET", url, kw))
        return self.replies.pop(0)

    def post(self, url: str, **kw) -> Reply:
        self.seen.append(("POST", url, kw))
        return self.replies.pop(0)


def ok(payload: dict) -> Reply:
    return Reply({"status": "SUCCESS", "payload": payload})


def client(tmp_path: Path, *replies: Reply, **kw) -> tuple[GrowwData, FakeHttp]:
    http = FakeHttp([Reply({"token": "T1"}), *replies])
    return GrowwData("key", data_dir=tmp_path, http=http, **({"api_secret": "sec"} | kw)), http  # type: ignore[arg-type]


def test_totp_matches_the_published_example() -> None:
    assert totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", at=59) == "287082"


def test_groww_prices(tmp_path: Path) -> None:
    g, http = client(tmp_path, ok({"BSE_SENSEX": 78123.4}), ok({"bid_price": 210.1, "offer_price": 210.6}),
                     ok({"strikes": {"78100": {"CE": {"trading_symbol": "X", "ltp": 212, "volume": 5}, "PE": {}}}}),
                     ok({"candles": [["2026-12-23T09:15:00", 1, 3, 0.5, 2, 0, None], ["2026-12-23 09:16:00", None, 1, 1, 1, 0]]}))
    assert g.spot() == 78123.4 and g.quote("X") == Quote(210.1, 210.6)
    assert [(r.side, r.strike) for r in g.chain(DAY)] == [("CALL", 78100)]
    assert [c.at for c in g.candles(at(9, 15), at(9, 20))] == [at(9, 15)]
    assert [x[0] for x in http.seen] == ["POST", "GET", "GET", "GET", "GET"]  # one login


def test_groww_logs_in_again_when_the_token_expires(tmp_path: Path) -> None:
    g, http = client(tmp_path, Reply({}, 401), Reply({"token": "T2"}), ok({"BSE_SENSEX": 5.0}))
    assert g.spot() == 5.0
    assert http.seen[-1][2]["headers"]["Authorization"] == "Bearer T2"


def test_groww_refuses_everything_but_prices(tmp_path: Path) -> None:
    g, http = client(tmp_path)
    for path in ("/v1/order/create", "/v1/holdings/user", "/v1/live-data/../order/create", "https://evil.example/"):
        with pytest.raises(PermissionError):
            g._get(path)
    assert http.seen == []


def test_groww_errors_never_show_the_key(tmp_path: Path) -> None:
    http = FakeHttp([Reply({"status": "FAILURE", "error": {"code": "GA005", "message": "Not authorised"}}, 403)])
    g = GrowwData("SECRETKEY", "SECRETVALUE", data_dir=tmp_path, http=http)  # type: ignore[arg-type]
    with pytest.raises(GrowwLoginError) as e:
        g.spot()
    assert "approved today" in str(e.value) and "SECRET" not in str(e.value)
    with pytest.raises(SourceUnavailable, match="waiting a minute"):
        g.spot()
    assert len(http.seen) == 1
