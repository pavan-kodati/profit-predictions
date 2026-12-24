"""Read-only Sensex option prices from Groww's Trading API.

A Groww key may also be able to place orders, so this client refuses every address that is not a price address.
There is no order code here, and tests fail if any is added.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import struct
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

from stockresearch.adapters.http import RateLimitedSession, SourceUnavailable
from stockresearch.domain.options import Candle, OptionRow, Quote

log = logging.getLogger(__name__)
BASE = "https://api.groww.in"
LOGIN_PATH = "/v1/token/api/access"
READ_ONLY_PATHS = ("/v1/live-data/", "/v1/option-chain/", "/v1/historical/")
CONTRACTS_URL = "https://growwapi-assets.groww.in/instruments/instrument.csv"
TIMEOUT = 8


class GrowwLoginError(SourceUnavailable):
    """Groww did not accept the key."""


def totp(secret: str, at: float | None = None) -> str:
    """The six-digit authenticator code for this moment (RFC 6238)."""
    clean = secret.replace(" ", "").upper()
    key = base64.b32decode(clean + "=" * (-len(clean) % 8))
    digest = hmac.new(key, struct.pack(">Q", int((time.time() if at is None else at) // 30)), hashlib.sha1).digest()
    start = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[start:start + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


class GrowwData:
    name = "Groww"

    def __init__(self, api_key: str, api_secret: str = "", totp_secret: str = "", data_dir: Path = Path("data"),
                 http: requests.Session | None = None) -> None:
        self._key, self._secret, self._totp = api_key, api_secret, totp_secret
        self._token = ""
        self._login_failed_at = 0.0
        self._dir = data_dir
        self._contracts: tuple[date, pd.DataFrame] | None = None
        if http is None:
            http = RateLimitedSession(0.22)  # under Groww's 300 a minute
            http.mount("https://", HTTPAdapter(max_retries=1))
            http.headers["User-Agent"] = "stockresearch/1.0"
        self.http = http

    # ------------------------------------------------------------ connection

    def _login(self) -> None:
        # Groww allows 150 logins a day, so after a refusal wait before trying again.
        if self._login_failed_at and time.monotonic() - self._login_failed_at < 60:
            raise GrowwLoginError("waiting a minute before trying to log in to Groww again")
        if self._totp:
            body = {"key_type": "totp", "totp": totp(self._totp)}
        else:
            stamp = str(int(time.time()))
            body = {"key_type": "approval", "timestamp": stamp,
                    "checksum": hashlib.sha256((self._secret + stamp).encode()).hexdigest()}
        try:
            r = self.http.post(BASE + LOGIN_PATH, json=body, timeout=TIMEOUT, allow_redirects=False,
                               headers={"Authorization": f"Bearer {self._key}", "Accept": "application/json",
                                        "X-API-VERSION": "1.0"})
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            raise SourceUnavailable(f"could not reach Groww: {type(e).__name__}") from None
        token = data.get("token") or (data.get("payload") or {}).get("token")
        if r.status_code != 200 or not token:
            self._login_failed_at = time.monotonic()
            hint = "" if self._totp else ". Has the key been approved today on Groww's API keys page?"
            raise GrowwLoginError(f"Groww refused the login (HTTP {r.status_code}, {_error(data)}){hint}")
        self._login_failed_at = 0.0
        self._token = str(token)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not path.startswith(READ_ONLY_PATHS) or ".." in path:
            raise PermissionError(f"not a price address: {path}")
        for attempt in (1, 2):
            if not self._token:
                self._login()
            try:
                r = self.http.get(BASE + path, params=params, timeout=TIMEOUT, allow_redirects=False,
                                  headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json",
                                           "X-API-VERSION": "1.0"})
                data = r.json()
            except (requests.RequestException, ValueError) as e:
                raise SourceUnavailable(f"Groww prices: {type(e).__name__}") from None
            if r.status_code in (401, 403) and attempt == 1:
                self._token = ""  # expires every day at 6 am
                continue
            if r.status_code != 200 or data.get("status") != "SUCCESS":
                raise SourceUnavailable(f"Groww prices: HTTP {r.status_code}, {_error(data)}")
            return data["payload"]
        raise SourceUnavailable("Groww prices: login did not last")

    # ------------------------------------------------------------ prices

    def spot(self) -> float:
        payload = self._get("/v1/live-data/ltp", {"segment": "CASH", "exchange_symbols": "BSE_SENSEX"})
        return _price(payload.get("BSE_SENSEX"), "Sensex")

    def quote(self, symbol: str) -> Quote:
        p = self._get("/v1/live-data/quote", {"exchange": "BSE", "segment": "FNO", "trading_symbol": symbol})
        depth = p.get("depth") or {}
        bid = p.get("bid_price") or _first(depth.get("buy"))
        ask = p.get("offer_price") or _first(depth.get("sell"))
        return Quote(_price(bid, f"{symbol} selling price"), _price(ask, f"{symbol} buying price"))

    def quotes(self, symbols: list[str]) -> dict[str, Quote]:
        out = {}
        for x in symbols:
            try:
                out[x] = self.quote(x)
            except SourceUnavailable as e:
                log.warning("%s", e)
        return out

    def candles(self, start: datetime, end: datetime) -> list[Candle]:
        p = self._get("/v1/historical/candles", {
            "exchange": "BSE", "segment": "CASH", "groww_symbol": "BSE-SENSEX", "candle_interval": "1minute",
            "start_time": f"{start:%Y-%m-%d %H:%M:%S}", "end_time": f"{end:%Y-%m-%d %H:%M:%S}"})
        out = []
        for row in p.get("candles") or []:
            if None in row[1:5]:
                continue
            at = datetime.fromisoformat(str(row[0])).replace(tzinfo=None, second=0, microsecond=0)
            out.append(Candle(at, *(float(v) for v in row[1:5])))
        return sorted(out, key=lambda c: c.at)

    def chain(self, expiry: date) -> list[OptionRow]:
        p = self._get("/v1/option-chain/exchange/BSE/underlying/SENSEX", {"expiry_date": expiry.isoformat()})
        rows = []
        for strike, sides in (p.get("strikes") or {}).items():
            for key, side in (("CE", "CALL"), ("PE", "PUT")):
                o = sides.get(key) or {}
                if o.get("trading_symbol") and o.get("ltp"):
                    rows.append(OptionRow(o["trading_symbol"], side, float(strike), float(o["ltp"]), float(o.get("volume") or 0)))
        if not rows:
            raise SourceUnavailable(f"Groww sent no Sensex options for {expiry}")
        return rows

    def option_minutes(self, expiry: date, low: float, high: float) -> list[dict[str, Any]]:
        raise SourceUnavailable("saving option prices is only built for Upstox")

    # ------------------------------------------------------------ contract list (public file, no key)

    def _contract_list(self) -> pd.DataFrame:
        today = date.today()
        if self._contracts is None or self._contracts[0] != today:
            path = self._dir / "sensex-contracts.csv"
            fresh = path.exists() and date.fromtimestamp(path.stat().st_mtime) == today
            if not fresh:
                try:
                    r = self.http.get(CONTRACTS_URL, timeout=60)
                    r.raise_for_status()
                except requests.RequestException as e:
                    raise SourceUnavailable(f"Groww contract list: {type(e).__name__}") from None
                import io

                df = pd.read_csv(io.StringIO(r.text), low_memory=False)
                df = df[(df["exchange"] == "BSE") & (df["segment"] == "FNO") & (df["underlying_symbol"] == "SENSEX")
                        & df["instrument_type"].isin(["CE", "PE"])]
                if df.empty:
                    raise SourceUnavailable("Groww contract list has no Sensex options")
                path.parent.mkdir(parents=True, exist_ok=True)
                df[["trading_symbol", "expiry_date", "lot_size"]].to_csv(path, index=False)
            self._contracts = (today, pd.read_csv(path, dtype={"trading_symbol": str, "expiry_date": str}))
        return self._contracts[1]

    def next_expiry(self, day: date) -> date:
        days = sorted(d for d in (date.fromisoformat(x) for x in self._contract_list()["expiry_date"].unique()) if d >= day)
        if not days or days[0] > day + timedelta(days=21):
            raise SourceUnavailable("no Sensex options expiring soon in the contract list")
        return days[0]

    def lot_size(self, symbol: str) -> int:
        df = self._contract_list()
        found = df.loc[df["trading_symbol"] == symbol, "lot_size"]
        if found.empty:
            raise SourceUnavailable(f"{symbol} is not in the contract list")
        return int(found.iloc[0])


def _error(data: Any) -> str:
    err = data.get("error") if isinstance(data, dict) else None
    return f"{err.get('code')}: {str(err.get('message'))[:120]}" if isinstance(err, dict) else "no reason given"


def _first(levels: Any) -> Any:
    return levels[0].get("price") if levels else None


def _price(value: Any, what: str) -> float:
    try:
        price = float(value)
    except (TypeError, ValueError):
        price = 0.0
    if price <= 0:
        raise SourceUnavailable(f"no price for {what}")
    return price
