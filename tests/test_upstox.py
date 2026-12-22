from __future__ import annotations

import gzip
import json
from datetime import date, datetime
from pathlib import Path

import pytest

from stockresearch.adapters import upstox
from stockresearch.adapters.http import SourceUnavailable
from stockresearch.adapters.upstox import UpstoxData, UpstoxLoginError
from stockresearch.domain.options import Quote


class Reply:
    def __init__(self, body: object, status: int = 200) -> None:
        self.body, self.status_code = body, status
        self.content = gzip.compress(json.dumps(body).encode())

    def json(self) -> object:
        return self.body

    def raise_for_status(self) -> None:
        assert self.status_code == 200


class FakeHttp:
    def __init__(self, *replies: Reply) -> None:
        self.replies, self.seen = list(replies), []

    def get(self, url: str, **kw: object) -> Reply:
        self.seen.append((url, kw))
        return self.replies.pop(0)


def ok(data: object) -> Reply:
    return Reply({"status": "success", "data": data})


def client(tmp_path: Path, *replies: Reply) -> tuple[UpstoxData, FakeHttp]:
    http = FakeHttp(*replies)
    return UpstoxData("SECRET", tmp_path, http), http  # type: ignore[arg-type]


def test_prices(tmp_path: Path) -> None:
    both = {"instrument_token": "BSE_FO|1", "depth": {"buy": [{"price": 210.1}], "sell": [{"price": 210.6}]}}
    one_side = {"instrument_token": "BSE_FO|2", "depth": {"buy": [{"price": 5}], "sell": [{"price": 0}]}}
    side = {"instrument_key": "BSE_FO|1", "market_data": {"ltp": 212, "volume": 5}}
    u, http = client(tmp_path, ok({"BSE_INDEX:SENSEX": {"last_price": 82806.5, "instrument_token": "BSE_INDEX|SENSEX"}}),
                     ok({"a": both, "b": one_side}), ok([{"strike_price": 82800.0, "call_options": side, "put_options": {}}]))
    assert u.spot() == 82806.5
    assert u.quotes(["BSE_FO|1", "BSE_FO|2"]) == {"BSE_FO|1": Quote(210.1, 210.6)}
    assert [(r.symbol, r.side, r.strike) for r in u.chain(date(2026, 12, 24))] == [("BSE_FO|1", "CALL", 82800)]
    assert u.quotes([]) == {} and len(http.seen) == 3  # several options cost one request, none cost nothing


def test_candles_join_past_days_with_today_and_drop_after_hours(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return datetime(2026, 12, 22, 11, 0)

    monkeypatch.setattr(upstox, "datetime", Clock)
    def row(at: str) -> list:
        return [f"{at}:00+05:30", 1, 3, 0.5, 2, 0, 0]

    u, http = client(tmp_path, ok({"candles": [row("2026-12-21T15:38"), row("2026-12-21T15:29")]}),
                     ok({"candles": [row("2026-12-22T09:16"), row("2026-12-22T09:15")]}))
    got = u.candles(datetime(2026, 12, 21, 9, 15), datetime(2026, 12, 22, 9, 30))
    assert [f"{c.at:%d %H:%M}" for c in got] == ["21 15:29", "22 09:15", "22 09:16"]
    assert http.seen[0][0].endswith("/minutes/1/2026-12-21/2026-12-21") and "/intraday/" in http.seen[1][0]


def test_contract_list(tmp_path: Path) -> None:
    def item(key: str, expiry: int, lot: int, underlying: str = "BSE_INDEX|SENSEX") -> dict:
        return {"segment": "BSE_FO", "instrument_key": key, "expiry": expiry, "lot_size": lot, "instrument_type": "CE",
                "underlying_key": underlying}

    u, _ = client(tmp_path, Reply([item("BSE_FO|1", 1798136999000, 20), item("BSE_FO|2", 1799346599000, 25),
                                   item("BSE_FO|3", 1798136999000, 30, "BSE_INDEX|BANKEX")]))
    assert u.next_expiry(date(2026, 12, 23)) == date(2026, 12, 24)
    assert u.next_expiry(date(2026, 12, 25)) == date(2027, 1, 7)
    assert u.lot_size("BSE_FO|2") == 25
    with pytest.raises(SourceUnavailable):
        u.lot_size("BSE_FO|3")


def test_errors_are_clear_and_never_show_the_token(tmp_path: Path) -> None:
    u, _ = client(tmp_path, Reply({"status": "error"}, 401), Reply({"status": "error", "errors": [{"message": "Too many"}]}, 429))
    with pytest.raises(UpstoxLoginError) as e:
        u.spot()
    assert "Analytics Token" in str(e.value) and "SECRET" not in str(e.value)
    with pytest.raises(SourceUnavailable, match="Too many"):
        u.spot()


def test_refuses_everything_but_prices(tmp_path: Path) -> None:
    u, http = client(tmp_path)
    for path in ("/v2/order/place", "/v2/portfolio/long-term-holdings", "/v3/market-quote/../order/place"):
        with pytest.raises(PermissionError):
            u._get(path)
    assert http.seen == []
