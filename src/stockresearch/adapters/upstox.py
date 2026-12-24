"""Read-only Sensex and Sensex option prices from Upstox. Free.

Uses Upstox's "Analytics Token": it lasts a year, only reads, and cannot place orders. Even so, this client refuses every
address that is not a price address, and tests fail if order code is added.
"""

from __future__ import annotations

import gzip
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

from stockresearch.adapters.http import RateLimitedSession, SourceUnavailable
from stockresearch.domain.options import CLOSE, OPEN, Candle, OptionRow, Quote

BASE = "https://api.upstox.com"
READ_ONLY_PATHS = ("/v3/market-quote/", "/v2/market-quote/", "/v2/option/chain", "/v3/historical-candle/")
CONTRACTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz"
SENSEX = "BSE_INDEX|SENSEX"
IST = ZoneInfo("Asia/Kolkata")
TIMEOUT = 8


class UpstoxLoginError(SourceUnavailable):
    """Upstox did not accept the token."""


class UpstoxData:
    name = "Upstox"

    def __init__(self, token: str, data_dir: Path = Path("data"), http: requests.Session | None = None) -> None:
        self._token, self._dir = token, data_dir
        self._contracts: tuple[date, pd.DataFrame] | None = None
        if http is None:
            http = RateLimitedSession(0.13)  # under Upstox's 500 a minute
            http.mount("https://", HTTPAdapter(max_retries=1))
            http.headers["User-Agent"] = "stockresearch/1.0"
        self.http = http

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not path.startswith(READ_ONLY_PATHS) or ".." in path:
            raise PermissionError(f"not a price address: {path}")
        try:
            r = self.http.get(BASE + path, params=params, timeout=TIMEOUT, allow_redirects=False,
                              headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"})
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            raise SourceUnavailable(f"Upstox prices: {type(e).__name__}") from None
        if r.status_code == 401:
            raise UpstoxLoginError("Upstox refused the token. It lasts a year: make a new Analytics Token and put it in .env")
        if r.status_code != 200 or data.get("status") != "success":
            raise SourceUnavailable(f"Upstox prices: HTTP {r.status_code}, {_error(data)}")
        return data["data"]

    # ------------------------------------------------------------ prices

    def spot(self) -> float:
        for x in self._get("/v3/market-quote/ltp", {"instrument_key": SENSEX}).values():
            if x.get("instrument_token") == SENSEX:
                return _price(x.get("last_price"), "Sensex")
        raise SourceUnavailable("no price for Sensex")

    def quotes(self, symbols: list[str]) -> dict[str, Quote]:
        """Several options in one request, to stay well inside Upstox's limits. Options without both prices are left out."""
        if not symbols:
            return {}
        out = {}
        for x in self._get("/v2/market-quote/quotes", {"instrument_key": ",".join(symbols)}).values():
            depth = x.get("depth") or {}
            bid, ask = _first(depth.get("buy")), _first(depth.get("sell"))
            if bid and ask:
                out[str(x.get("instrument_token"))] = Quote(float(bid), float(ask))
        return out

    def quote(self, symbol: str) -> Quote:
        found = self.quotes([symbol]).get(symbol)
        if found is None:
            raise SourceUnavailable(f"no buying and selling price for {symbol}")
        return found

    def candles(self, start: datetime, end: datetime) -> list[Candle]:
        key, rows, today = SENSEX.replace("|", "%7C"), [], datetime.now(IST).date()
        if start.date() < today:
            last = min(end.date(), today - timedelta(days=1))
            rows += self._get(f"/v3/historical-candle/{key}/minutes/1/{last}/{start.date()}")["candles"]
        if end.date() >= today:
            rows += self._get(f"/v3/historical-candle/intraday/{key}/minutes/1")["candles"]
        found: dict[datetime, Candle] = {}
        for row in rows:
            at = datetime.fromisoformat(str(row[0])).replace(tzinfo=None, second=0, microsecond=0)
            if None not in row[1:5] and start <= at <= end and OPEN <= at.time() < CLOSE:  # it also sends after-hours rows
                found[at] = Candle(at, *(float(v) for v in row[1:5]))
        return [found[k] for k in sorted(found)]

    def chain(self, expiry: date) -> list[OptionRow]:
        rows = []
        for x in self._get("/v2/option/chain", {"instrument_key": SENSEX, "expiry_date": expiry.isoformat()}):
            for key, side in (("call_options", "CALL"), ("put_options", "PUT")):
                o = x.get(key) or {}
                price = o.get("market_data") or {}
                if o.get("instrument_key") and price.get("ltp"):
                    rows.append(OptionRow(o["instrument_key"], side, float(x["strike_price"]), float(price["ltp"]),
                                          float(price.get("volume") or 0)))
        if not rows:
            raise SourceUnavailable(f"Upstox sent no Sensex options for {expiry}")
        return rows

    def option_minutes(self, expiry: date, low: float, high: float) -> list[dict[str, Any]]:
        out = []
        for x in self.chain(expiry):
            if low <= x.strike <= high:
                key = x.symbol.replace("|", "%7C")
                rows = self._get(f"/v3/historical-candle/intraday/{key}/minutes/1")["candles"]
                out.append({"symbol": x.symbol, "side": x.side, "strike": x.strike, "minutes": sorted(rows)})
        return out

    # ------------------------------------------------------------ contract list (public file, no token)

    def _contract_list(self) -> pd.DataFrame:
        today = date.today()
        if self._contracts is None or self._contracts[0] != today:
            path = self._dir / "sensex-contracts-upstox.csv"
            if not (path.exists() and date.fromtimestamp(path.stat().st_mtime) == today):
                try:
                    r = self.http.get(CONTRACTS_URL, timeout=60)
                    r.raise_for_status()
                    listed = json.loads(gzip.decompress(r.content))
                except (requests.RequestException, OSError, ValueError) as e:
                    raise SourceUnavailable(f"Upstox contract list: {type(e).__name__}") from None
                rows = [(x["instrument_key"], datetime.fromtimestamp(x["expiry"] / 1000, IST).date().isoformat(),
                         int(x["lot_size"]))
                        for x in listed if x.get("segment") == "BSE_FO" and x.get("underlying_key") == SENSEX
                        and x.get("instrument_type") in ("CE", "PE")]
                if not rows:
                    raise SourceUnavailable("Upstox contract list has no Sensex options")
                path.parent.mkdir(parents=True, exist_ok=True)
                pd.DataFrame(rows, columns=["symbol", "expiry", "lot_size"]).to_csv(path, index=False)
            self._contracts = (today, pd.read_csv(path, dtype={"symbol": str, "expiry": str}))
        return self._contracts[1]

    def next_expiry(self, day: date) -> date:
        days = sorted(d for d in (date.fromisoformat(x) for x in self._contract_list()["expiry"].unique()) if d >= day)
        if not days or days[0] > day + timedelta(days=21):
            raise SourceUnavailable("no Sensex options expiring soon in the contract list")
        return days[0]

    def lot_size(self, symbol: str) -> int:
        df = self._contract_list()
        found = df.loc[df["symbol"] == symbol, "lot_size"]
        if found.empty:
            raise SourceUnavailable(f"{symbol} is not in the contract list")
        return int(found.iloc[0])


def _error(data: Any) -> str:
    errors = data.get("errors") if isinstance(data, dict) else None
    return str(errors[0].get("message"))[:120] if errors else "no reason given"


def _first(levels: Any) -> Any:
    return levels[0].get("price") if levels else None


def _price(value: Any, what: str) -> float:
    if not isinstance(value, int | float) or value <= 0:
        raise SourceUnavailable(f"no price for {what}")
    return float(value)
