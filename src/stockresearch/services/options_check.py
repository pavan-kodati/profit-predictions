"""Step-by-step check of the price feed and Telegram connections. Never prints keys or tokens."""

from __future__ import annotations

import time as clock
from datetime import datetime, timedelta

import requests

from stockresearch.config import Settings
from stockresearch.container import Container
from stockresearch.domain import options as rules
from stockresearch.services import repo
from stockresearch.services.feasibility import Check, _try
from stockresearch.services.options_watch import AI_WAIT, phone


def run(c: Container) -> list[Check]:
    data = c.options
    if data is None:
        checks = [Check("Price feed", False, "not set: put UPSTOX_TOKEN (free) in .env")]
    else:
        now = repo.now_ist()

        def option() -> str:
            spot, expiry = data.spot(), data.next_expiry(now.date())
            rows = data.chain(expiry)
            picked = rules.pick_option(rows, True, spot)
            if picked is None:
                return f"{len(rows)} options for {expiry:%d %b}, none near the usual price right now"
            q = data.quote(picked[0].symbol)
            return (f"{len(rows)} options for {expiry:%d %b}. {picked[0].strike:.0f} CALL: buy {q.ask:.2f}, sell {q.bid:.2f}, "
                    f"{data.lot_size(picked[0].symbol)} a lot")

        def history() -> str:
            start = datetime.combine(now.date() - timedelta(days=6), rules.OPEN)
            got = data.candles(start, now)
            if not got:
                raise RuntimeError("no candles sent")
            return f"{len(got)} one-minute candles, newest {got[-1].at:%d %b %H:%M}"

        checks = [_try(f"{data.name}: Sensex price", lambda: f"{data.spot():,.2f}"), _try(f"{data.name}: Sensex options", option),
                  _try(f"{data.name}: earlier candles", history)]
    if c.advisor is None:
        checks.append(Check("AI second opinion", False, "not set: add GEMINI_API_KEY (the watcher works without it)", False))
    else:
        checks.append(_try(f"AI: {c.advisor.model_name}", lambda: _ask(c), required=False))
    if phone(c):
        checks += [_try("Telegram", lambda n=n: _hello(n)) for n in phone(c)]  # type: ignore[misc]
    else:
        checks.append(Check("Telegram", False, "not set: add TELEGRAM_BOT_TOKEN, then run: stockresearch telegram-setup", False))
    return checks


def _ask(c: Container) -> str:
    assert c.advisor is not None
    rows = [[f"10:{i:02d}", 78000 + i * 8, 78010 + i * 8, 77998 + i * 8, 78008 + i * 8] for i in range(20)]
    began = clock.monotonic()
    o = c.advisor.opinion({"proposed": "rise", "last_30_one_minute_candles": rows})
    took = clock.monotonic() - began
    return f"{o.model} answered in {took:.1f}s" + ("" if took < AI_WAIT else f", but alerts wait only {AI_WAIT:.0f}s") + (
        f" ({'agrees' if o.agrees else 'disagrees'})")


def _hello(n) -> str:
    text = "Test message. Sensex calls will arrive here."
    n.send("Sensex Watcher is connected", f"<p>{text}</p>", text)
    return "test message sent"


def report(c: Container) -> int:
    checks = run(c)
    for x in checks:
        print(f"{'OK  ' if x.ok else 'FAIL' if x.required else 'WARN'}  {x.name.ljust(24)}  {x.detail}")
    return 1 if any(x.required and not x.ok for x in checks) else 0


def telegram_setup(cfg: Settings) -> int:
    token = cfg.telegram_bot_token.get_secret_value()
    if not token:
        print("Add TELEGRAM_BOT_TOKEN to .env first (from @BotFather).")
        return 1
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=15)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        print(f"Could not reach Telegram: {type(e).__name__}")  # the address holds the token, so it is not shown
        return 1
    if not data.get("ok"):
        print("Telegram did not accept the token. Copy it again from @BotFather.")
        return 1
    chats = {m["chat"]["id"]: m["chat"].get("first_name") or m["chat"].get("title") or "?"
             for u in data.get("result", []) if (m := u.get("message"))}
    if not chats:
        print("No messages yet. Open your bot in Telegram, press Start, send it 'hi', then run this again.")
        return 1
    print("Put the line that is your own chat in .env, then run: stockresearch options-check")
    for chat_id, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={chat_id}    ({name})")
    return 0
