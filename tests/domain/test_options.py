from __future__ import annotations

import ast
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from stockresearch.domain import options as o

START = datetime(2026, 12, 23, 9, 15)


def series(closes: list[float], start: datetime = START, wick: float = 2.0) -> list[o.Candle]:
    out, prev = [], closes[0] - 1
    for i, c in enumerate(closes):
        out.append(o.Candle(start + timedelta(minutes=i), prev, max(prev, c) + wick, min(prev, c) - wick, c))
        prev = c
    return out


def rising(n: int = 20, step: float = 6.0) -> list[o.Candle]:
    return series([78000 + i * step for i in range(n)])


def with_last(cs: list[o.Candle], open_: float, high: float, low: float, close: float) -> list[o.Candle]:
    return [*cs, o.Candle(cs[-1].at + timedelta(minutes=1), open_, high, low, close)]


def mirror(cs: list[o.Candle]) -> list[o.Candle]:
    f = 156000
    return [o.Candle(c.at, f - c.open, f - c.low, f - c.high, f - c.close) for c in cs]


def touching(cs: list[o.Candle]) -> list[o.Candle]:
    line = o.ema([c.close for c in cs])[-1]
    top = cs[-1].close
    return with_last(cs, top - 4, top + 6, line - 1, top + 5)


def test_ema_matches_hand_calculation() -> None:
    assert o.ema([10, 20], 9) == [10, pytest.approx(12)]


def test_ema_setup_up_uses_the_candles_high_and_low() -> None:
    cs = touching(rising())
    s = o.ema_setup(cs, 1)
    assert s and s.up and s.strategy == "ema9"
    assert (s.trigger, s.cancel) == (cs[-1].high, cs[-1].low)
    assert not s.crossed(s.trigger) and s.crossed(s.trigger + 0.05) and s.broken(s.cancel - 0.05)
    assert s.expires == cs[-1].at + timedelta(minutes=4)


def test_ema_setup_is_the_mirror_image_when_falling() -> None:
    cs = mirror(touching(rising()))
    s = o.ema_setup(cs, 1)
    assert s and not s.up and (s.trigger, s.cancel) == (cs[-1].low, cs[-1].high)
    assert "falling" in s.why[0] and "below" in s.why[1]


def test_no_setup_when_the_line_is_flat() -> None:
    cs = series([78000 + (3 if i % 2 else -3) for i in range(25)])
    assert o.ema_setup(touching(cs), 1) is None


def test_no_setup_without_touching_the_line() -> None:
    cs = rising()
    top = cs[-1].close
    assert o.ema_setup(with_last(cs, top, top + 9, top - 1, top + 8), 1) is None


def test_no_setup_across_a_gap_in_the_candles() -> None:
    cs = touching(rising())
    assert o.ema_setup([*cs[:-3], *cs[-2:]], 1) is None


def test_candle_kinds() -> None:
    at = START
    assert o.candle_kind(o.Candle(at, 100, 121, 99, 120), True, 10) == "big"
    assert o.candle_kind(o.Candle(at, 109, 111, 100, 110), True, 10) == "hammer"
    assert o.candle_kind(o.Candle(at, 102, 110, 100, 108), True, 10) == "normal"
    assert o.candle_kind(o.Candle(at, 108, 110, 100, 102), True, 10) is None
    assert o.candle_kind(o.Candle(at, 100, 100, 100, 100), True, 10) is None


def opening(last_close: float) -> list[o.Candle]:
    cs = series([78000 + (8 if i % 2 else -8) for i in range(17)])
    prev = cs[-1].close
    return with_last(cs, prev, max(prev, last_close) + 1, min(prev, last_close) - 1, last_close)


def test_opening_range_breakout_both_ways_and_only_once() -> None:
    up, down = o.range_setup(opening(78030)), o.range_setup(opening(77970))
    assert up and up.up and down and not down.up
    assert o.range_setup(opening(78002)) is None
    twice = opening(78030)
    assert o.range_setup(with_last(twice, 78030, 78051, 78029, 78050)) is None


def quiet(n: int = 20, level: float = 78000) -> list[o.Candle]:
    return series([level + (3 if i % 2 else -3) for i in range(n)])


def test_burst_needs_three_strong_candles_the_same_way() -> None:
    base = [c.close for c in quiet()]
    strong = series([*base, *(base[-1] + 12 * i for i in (1, 2, 3))])
    s = o.burst_setup(strong)
    assert s and s.up and s.strategy == "burst" and (s.trigger, s.cancel) == (strong[-1].high, strong[-1].low)
    down = o.burst_setup(mirror(strong))
    assert down and not down.up
    assert o.burst_setup(quiet(25)) is None
    assert o.burst_setup(series([*base, base[-1] + 12, base[-1] + 24, base[-1] + 20])) is None  # the last one fell back


LEVEL = [o.Level(78000, "yesterday's low")]


def falling_to_level() -> list[o.Candle]:
    return series([78100 - 6 * i for i in range(16)])  # ends at 78010


def test_bounce_turns_at_a_level_it_did_not_break() -> None:
    cs = with_last(falling_to_level(), 78004, 78016, 78000, 78015)
    s = o.bounce_setup(cs, LEVEL)
    assert s and s.up and s.strategy == "bounce" and "yesterday's low" in s.why[0]
    top = o.bounce_setup(mirror(cs), [o.Level(78000, "yesterday's high")])
    assert top and not top.up
    assert o.bounce_setup(cs, [o.Level(77900, "far away")]) is None
    assert o.bounce_setup(with_last(falling_to_level(), 78004, 78006, 77985, 77990), LEVEL) is None  # broke through


def test_failed_breakout_trades_the_way_back() -> None:
    inside = [77985 + (3 if i % 2 else -3) for i in range(16)]
    cs = series([*inside, 78006, 78008, 77992])
    s = o.failed_setup(cs, LEVEL)
    assert s and not s.up and s.strategy == "failed" and "broke above" in s.why[0]
    back_up = o.failed_setup(mirror(cs), LEVEL)
    assert back_up and back_up.up
    assert o.failed_setup(series([*inside, 78006, 78008, 78012]), LEVEL) is None  # the break held


def test_levels_come_only_from_what_was_already_known() -> None:
    yesterday = series([77900, 77950, 77920], START - timedelta(days=1))
    today = series([78000 + i for i in range(40)])
    names = {x.name: x.price for x in o.key_levels([*yesterday, *today], START.date())}
    assert names["yesterday's high"] == 77952 and names["yesterday's close"] == 77920
    assert names["today's earlier high"] == today[24].high  # the last 15 minutes are not a level yet
    assert "today's earlier high" not in {x.name for x in o.key_levels(today[:20], START.date())}


def test_kinds_of_market() -> None:
    day = START.date()
    assert o.market_type(quiet(10), day) == "early"
    assert o.market_type(quiet(40), day) == "flat"
    assert o.market_type(rising(40, 3), day) == "up"
    assert o.market_type(mirror(rising(40, 3)), day) == "down"
    base = [c.close for c in quiet(30)]
    assert o.market_type(series([*base, *(base[-1] + 14 * i for i in (1, 2, 3))]), day) == "sudden"
    wave = [78000 + 5 * (i % 12 if i % 12 <= 6 else 12 - i % 12) for i in range(37)]
    assert o.market_type(series(wave), day) == "between"


def test_each_market_has_its_strategies() -> None:
    assert o.suits("ema9", "up") and not o.suits("ema9", "between")
    assert o.suits("bounce", "between") and o.suits("failed", "between") and o.suits("burst", "sudden")
    assert not [k for k in o.STRATEGIES if k != "orb" and o.suits(k, "flat")]
    assert set(o.SUITS) == set(o.MARKETS) and set(o.STRATEGY_HINT) == set(o.STRATEGIES)


def test_resample_keeps_only_finished_groups() -> None:
    five = o.resample(rising(12), 5)
    assert [c.at.minute for c in five] == [15, 20]
    assert five[0].open == rising(12)[0].open and five[0].close == rising(12)[4].close


def test_setups_ignore_other_days() -> None:
    assert o.find_setups(touching(rising()), date(2026, 12, 24)) == []


def row(strike: float, price: float, side: str = "CALL", volume: float = 10) -> o.OptionRow:
    return o.OptionRow(f"{strike}{side}", side, strike, price, volume)


def test_picks_an_option_near_210_that_is_not_out_of_the_money() -> None:
    picked = o.pick_option([row(78000, 240), row(78100, 205), row(77900, 300)], True, 78010)
    assert picked and picked[0].strike == 78000 and picked[1] == ""


def test_out_of_the_money_only_when_nothing_else_fits_and_it_says_so() -> None:
    picked = o.pick_option([row(78000, 400), row(78400, 212)], True, 78010)
    assert picked and picked[0].strike == 78400 and "out-of-the-money" in picked[1]
    assert o.pick_option([row(78000, 400), row(79000, 60)], True, 78010) is None
    assert o.pick_option([row(78000, 210, volume=0)], True, 78010) is None


def test_lots_follow_the_budget_and_the_lot_size() -> None:
    assert o.lots_for(210, 20, 30000, 7) == 7
    assert o.lots_for(220, 20, 30000, 7) == 6
    assert o.lots_for(210, 25, 30000, 7) == 5
    assert o.lots_for(2000, 20, 30000, 7) == 0


def test_charges_and_results_for_the_usual_trade() -> None:
    m = o.OptionCosts()
    # 7 lots of 20 at 210 -> 220: brokerage 40, exchange 19.6, sebi 0.1, GST 10.7, STT 46.2, stamp 0.9
    assert o.charges(210, 220, 140, m) == pytest.approx(117.4, abs=0.5)
    assert o.net_result(210, 220, 140, m) == pytest.approx(1282.6, abs=0.5)
    assert o.net_result(210, 200, 140, m) == pytest.approx(-1512, abs=2)


def test_exchange_fee_rises_in_january() -> None:
    assert o.exchange_rate(date(2026, 12, 31)) == 0.000325
    assert o.exchange_rate(date(2027, 1, 1)) == 0.000355


def test_exits_give_the_worse_price_on_a_stop_and_no_bonus_on_a_target() -> None:
    assert o.exit_now(195, 220, 200) == (195, "stop")
    assert o.exit_now(228, 220, 200) == (220, "target")
    assert o.exit_now(210, 220, 200) is None


def test_a_trailing_stop_only_moves_up() -> None:
    assert o.stop_now(200, 229, 170, 30) == 170  # not 30 up yet
    assert o.stop_now(200, 230, 170, 30) == 200
    assert o.stop_now(200, 260, 170, 30) == 230
    assert o.stop_now(200, 260, 170, 0) == 170  # a fixed stop never moves
    assert o.exit_now(300, 0, 170) is None  # no target


def test_paper_fill_never_flatters_the_record() -> None:
    def fill(ask: float, lowest: float) -> tuple[str, float, bool]:
        return o.paper_fill(210, ask, lowest, skip_above=215, stop=190)

    assert fill(211, 209) == ("bought", 211, False)
    assert fill(203, 202) == ("bought", 210, False)  # fell: the called price is used, not the cheaper one
    assert fill(216, 209) == ("fast", 210, True)  # ran away: followed, but scored apart
    assert fill(216, 189) == ("bought", 210, True)  # touched the stop first: that is a loss, not a fast winner


def full_day(day: date, level: float) -> list[o.Candle]:
    start = datetime.combine(day, o.OPEN)
    return [o.Candle(start + timedelta(minutes=i), level, level + 10, level - 10, level) for i in range(375)]


def closes(day: date, *values: float) -> list[o.Candle]:
    start = datetime.combine(day, o.OPEN)
    return [o.Candle(start + timedelta(minutes=i), v, v + 5, v - 5, v) for i, v in enumerate(values)]


def test_break_of_yesterdays_low_fires_once_on_the_first_close() -> None:
    day, yesterday = date(2026, 12, 23), full_day(date(2026, 12, 22), 80000)
    s = o.low_break_setup([*yesterday, *closes(day, *[80000] * 8, 79980)], day)
    assert s and s.strategy == "lowbreak" and not s.up and s.trigger == 79990 and s.crossed(79985) and not s.crossed(79995)
    assert o.low_break_setup([*yesterday, *closes(day, *[80000] * 8, 79980, 79970)], day) is None  # already broken
    assert o.low_break_setup([*yesterday, *closes(day, 79980)], day) is None  # not in the first five minutes
    assert o.low_break_setup([*yesterday, *closes(day, *[79980] * 6)], day)  # opened below: fires at 9:20
    assert o.low_break_setup([*yesterday[-60:], *closes(day, *[80000] * 8, 79980)], day) is None  # yesterday's low not known
    late = [*yesterday, *closes(day, *[80000] * 300, 79980)]
    assert late[-1].at.time() == time(14, 15) and o.low_break_setup(late, day) is None


def test_heads_ups_are_said_once() -> None:
    day, yesterday = date(2026, 12, 23), full_day(date(2026, 12, 22), 80000)

    def said(*values: float) -> list[str]:
        return [x[0] for x in o.heads_up([*yesterday, *closes(day, *values)], day)]

    assert said(80200, 80200) == [] == said(80200)
    assert said(80400, 80400) == []  # above since the open: nothing new
    assert said(79800, 79800, 80000)[0].startswith("Sensex is close to yesterday's high")
    assert said(79800, 79800, 80000, 80005) == []
    assert "Sensex broke yesterday's high" in said(79800, 79800, 80000, 80020)
    jump = [80200] * 11
    assert said(*jump, 80390) == [] and said(*jump, 80410) == ["Big move up: 210 points in 10 minutes"]
    assert said(*jump, 80410, 80420) == []  # quiet for the next 15 minutes


def test_plans_and_break_even() -> None:
    assert [p.name for p in o.exit_plans("ema9")] == ["20 trailing stop", "30 trailing stop", "10 up, 10 down", "20 up, 10 down"]
    assert o.exit_plans("lowbreak")[0].name == "30 trailing stop" and o.skip_room("lowbreak") == 30 and o.skip_room("orb") == 5
    assert o.break_even_rate(1275, 1525) == pytest.approx(0.545, abs=0.001)
    assert o.break_even_rate(0, 100) is None


@pytest.mark.parametrize(("feed", "posts_allowed"), [("groww", 1), ("upstox", 0)])  # one post: the Groww login
def test_no_order_code_anywhere_near_a_broker(feed: str, posts_allowed: int) -> None:
    """A key may be able to trade, so the clients must not contain a way to."""
    path = Path(o.__file__).parents[1] / "adapters" / f"{feed}.py"
    tree = ast.parse(path.read_text("utf-8"))
    addresses = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                 and n.value.startswith(("/v1/", "/v2/", "/v3/"))]
    assert addresses and not [a for a in addresses if "order" in a or "position" in a or "margin" in a]
    senders = ("post", "put", "delete", "patch", "request")
    posts = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in senders]
    assert len(posts) == posts_allowed
