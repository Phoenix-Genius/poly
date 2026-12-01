"""Live coin prices and each round's "Price To Beat", for the move Bet mode.

Polymarket's Up/Down rounds settle on Chainlink's price (a 60 s TWAP): Up wins if it is at the end >= at the start.
Until 2026-11-30 the bots read that Chainlink price from Polymarket's free real-time socket (ws-live-data). Polymarket
then moved price topics to PolyBolt (ws-live-v2), which needs CLOB API credentials and, for Chainlink, a paid
Chainlink Data Streams key; the old socket only answers "Price topics moved to PolyBolt". So the prices now come from
**Binance** (free, no key): its 1-second <COIN>USDT candles, live over one socket for the whole app
(`<coin>usdt@kline_1s`), and the last ~16 minutes from its REST klines on connecting (so a round's start is known
right after a restart). Both ends of a Move (the coin now and its Price To Beat) are Binance 60 s TWAPs, so the
USDT/USD gap between Binance and Chainlink cancels out; the move is very close to Chainlink's, but not exact on tiny
moves. A start or end older than the kept prices (1h+ rounds after a restart) is fetched from Binance's REST once.
The replay (history.py) already uses Binance's candles, so the simulation and the bots now agree.

Needs the `websockets` package (installed with the live-trading SDK); without it the move mode can't run.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

from .markets import MarketError, get_json, iso

URL = "wss://stream.binance.com:9443/stream"          # Binance's combined streams (free, no key)
KLINES = "https://api.binance.com/api/v3/klines"       # its REST candles: the backfill and old moments
BACKFILL = 1000                # 1 s candles asked on connecting (Binance's most per request: ~16 min)
OPEN_API = "https://polymarket.com/api/crypto/crypto-price"   # Polymarket's own (Chainlink) numbers: not used to trade
KEEP_SEC = 20 * 60             # a 15m round's TWAP Price To Beat needs the minute before it
PING_SEC = 5
FRESH_SEC = 15                 # a price older than this isn't "live" any more
STALL_SEC = 8                  # no price for this long on an open socket: it stalled (it happens), reconnect; the
                               # backfill sent on subscribing fills the gap
# Polymarket settles Up/Down rounds on Chainlink's 60 s TWAP: the mean of the per-second price from 62 to 3 s before
# the moment (checked 2026-11-16 against the events' eventMetadata priceToBeat/finalPrice: median error $0.00)
TWAP_FROM, TWAP_TO = 62, 3
TWAP_MIN_POINTS = 45           # fewer seconds than this in the window (a gap, a restart): no TWAP
VARIANT = {"5m": "fiveminute", "15m": "fifteen", "1h": "hourly", "4h": "fourhour", "daily": "daily"}

log = logging.getLogger("prices")


def symbol(coin: str) -> str:
    return f"{coin.lower()}/usd"


def pair(sym: str) -> str:
    """"btc/usd" -> Binance's "BTCUSDT"."""
    return sym.split("/")[0].upper() + "USDT"


def binance_seconds(coin: str, start: float, end: float) -> dict[int, float]:
    """{unix second: close} of Binance's 1 s candles from start to end (REST; at most BACKFILL seconds)."""
    rows = get_json(KLINES, {"symbol": pair(symbol(coin)), "interval": "1s", "startTime": int(start) * 1000,
                             "endTime": int(end) * 1000, "limit": BACKFILL})
    return {int(r[0]) // 1000: float(r[4]) for r in rows or []}


class PriceFeed:
    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._symbols: set[str] = set()
        self._series: dict[str, dict[int, float]] = {}    # symbol -> {unix second: price}
        self._last: dict[str, tuple[float, float]] = {}   # symbol -> (unix time, price)
        self._opens: dict[str, float] = {}                # round slug -> Price To Beat (once known)
        self._asked: dict[str, float] = {}                # round slug -> when the endpoint was last asked
        self._ws = None
        self._got = 0.0                                   # when the socket last brought a watched coin's price
        self._thread: Optional[threading.Thread] = None
        try:
            from websockets.sync.client import connect  # noqa: F401
            self.available = True
        except ImportError:
            self.available = False

    def watch(self, coin: str) -> None:
        if not self.available:
            return
        sym = symbol(coin)
        with self._lock:
            new = sym not in self._symbols
            self._symbols.add(sym)
            ws = self._ws
        if new and ws is not None:
            try:
                ws.send(json.dumps({"method": "SUBSCRIBE", "params": [_stream(sym)], "id": 1}))
            except Exception:  # noqa: BLE001 - the reader thread reconnects with every symbol
                pass
            threading.Thread(target=self._backfill, args=([sym],), daemon=True).start()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="price-feed", daemon=True)
            self._thread.start()

    def twap(self, coin: str, at: Optional[float] = None) -> Optional[float]:
        """The 60 s TWAP Polymarket settles on, at time `at` (default now): the mean of the feed's prices from
        TWAP_FROM to TWAP_TO seconds before it. None when the feed doesn't cover that minute."""
        t = int(self.clock() if at is None else at)
        with self._lock:
            series = self._series.get(symbol(coin)) or {}
            vals = [series[s] for s in range(t - TWAP_FROM, t - TWAP_TO + 1) if s in series]
        return sum(vals) / len(vals) if len(vals) >= TWAP_MIN_POINTS else None

    def twap_to_beat(self, coin: str, r) -> Optional[float]:
        """Round r's real Price To Beat: the TWAP at its start (kept once known)."""
        key = "twap:" + r.slug
        with self._lock:
            if key in self._opens:
                return self._opens[key]
        if self.clock() < r.start - TWAP_TO:
            return None
        value = self.twap(coin, r.start)
        if value is None:
            value = self._rest_twap(coin, r.start, key)
        if value is not None:
            with self._lock:
                self._opens[key] = value
        return value

    def _rest_twap(self, coin: str, at: float, key: str) -> Optional[float]:
        """The 60 s TWAP at `at` from Binance's REST candles (a moment older than the kept prices); asked at most
        once a minute per key."""
        if self.clock() < at + 5:
            return None                               # still being streamed: wait for the socket
        with self._lock:
            if self.clock() - self._asked.get(key, 0) < 60:
                return None
            self._asked[key] = self.clock()
        try:
            got = binance_seconds(coin, at - TWAP_FROM, at - TWAP_TO)
        except (MarketError, TypeError, ValueError, IndexError):
            return None
        vals = [got[s] for s in range(int(at) - TWAP_FROM, int(at) - TWAP_TO + 1) if s in got]
        return sum(vals) / len(vals) if len(vals) >= TWAP_MIN_POINTS else None

    def settle_prices(self, coin: str, r, timeframe: str) -> tuple[Optional[float], Optional[float], bool]:
        """(coin now, Price To Beat, exact): the 60 s TWAPs the round settles on when the feed covers them, else
        the spot price and spot Price To Beat (exact False), e.g. in the first minutes after a restart."""
        now, beat = self.twap(coin), self.twap_to_beat(coin, r)
        if now is not None and beat is not None:
            return now, beat, True
        return self.price(coin), self.price_to_beat(coin, r, timeframe), False

    def last_second(self, coin: str) -> int:
        """The unix second of the newest price received for the coin (0 = none)."""
        with self._lock:
            return int(self._last.get(symbol(coin), (0, 0))[0])

    def price(self, coin: str) -> Optional[float]:
        """The latest price, if it is live (younger than FRESH_SEC)."""
        with self._lock:
            got = self._last.get(symbol(coin))
        if got and self.clock() - got[0] <= FRESH_SEC:
            return got[1]
        return None

    def price_to_beat(self, coin: str, r, timeframe: str) -> Optional[float]:
        """Round r's Price To Beat: the price at its start second, from the feed, else Binance's candle for that
        second (asked at most once a minute per round)."""
        with self._lock:
            if r.slug in self._opens:
                return self._opens[r.slug]
            series = self._series.get(symbol(coin)) or {}
            start = int(r.start)
            value = series.get(start)
            if value is None and series and min(series) < start and any(start < s <= start + 2 for s in series):
                value = series[max(s for s in series if s <= start)]     # a second missing: the one before
            if value is not None:
                self._opens[r.slug] = value
                return value
            if self.clock() - self._asked.get(r.slug, 0) < 60:
                return None
            self._asked[r.slug] = self.clock()
        try:
            got = binance_seconds(coin, r.start, r.start)
            value = got.get(int(r.start))
        except (MarketError, KeyError, TypeError, ValueError, IndexError):
            value = None
        if value is not None:
            with self._lock:
                self._opens[r.slug] = value
        return value

    def close_price(self, coin: str, start: float, end: float, timeframe: str) -> Optional[float]:
        """The coin's price at a round's end: the feed's price at the end second (kept 20 min), else Binance's
        candle for that second."""
        with self._lock:
            series = self._series.get(symbol(coin)) or {}
            for s in range(int(end), int(end) - 3, -1):
                if s in series:
                    return series[s]
        if self.clock() < end + 2:
            return None
        try:
            return binance_seconds(coin, end, end).get(int(end))
        except (MarketError, KeyError, TypeError, ValueError, IndexError):
            return None

    # --- the socket ---------------------------------------------------------------------------------------
    def _run(self) -> None:
        from websockets.sync.client import connect
        while True:
            try:
                with self._lock:
                    syms = sorted(self._symbols)
                with connect(URL + "?streams=" + "/".join(_stream(x) for x in syms), open_timeout=10) as ws:
                    with self._lock:
                        self._ws = ws
                    self._backfill(syms)                     # the minutes before: Price To Beat right away
                    next_ping = time.time() + PING_SEC
                    self._got = time.time()
                    while True:
                        if time.time() >= next_ping:          # Binance pings us; the library answers
                            next_ping = time.time() + PING_SEC
                            self._prune()
                        if time.time() - self._got > STALL_SEC:
                            log.info("price feed: no price for %ds, reconnecting", STALL_SEC)
                            break
                        try:
                            msg = ws.recv(timeout=PING_SEC)
                        except TimeoutError:
                            continue
                        self._handle(msg)
            except Exception as e:  # noqa: BLE001 - network: try again shortly
                log.debug("price feed reconnecting: %s", e)
            with self._lock:
                self._ws = None
            time.sleep(3)

    def _handle(self, msg) -> None:
        """A Binance kline message: {"stream": "btcusdt@kline_1s", "data": {"e": "kline", "k": {"s": "BTCUSDT",
        "t": open ms, "c": "close", ...}}}; the second's close is the price at that second."""
        if not isinstance(msg, str) or not msg.startswith("{"):
            return
        try:
            data = json.loads(msg)
            k = (data.get("data") or data).get("k") or {}
            sym = str(k["s"]).lower().removesuffix("usdt") + "/usd"
            sec, v = int(k["t"]) // 1000, float(k["c"])
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        self._add(sym, {sec: v})

    def _add(self, sym: str, points: dict) -> None:
        with self._lock:
            if sym not in self._symbols:
                return
            series = self._series.setdefault(sym, {})
            self._got = time.time()
            for sec, v in points.items():
                series[sec] = v
                if sec >= self._last.get(sym, (0, 0))[0]:
                    self._last[sym] = (sec, v)

    def _backfill(self, syms) -> None:
        """The last BACKFILL seconds of each coin from Binance's REST candles (after a connect or a new coin)."""
        now = int(self.clock())
        for sym in syms:
            try:
                got = binance_seconds(sym.split("/")[0], now - BACKFILL, now)
            except (MarketError, TypeError, ValueError, IndexError) as e:
                log.info("price feed: no backfill for %s: %s", sym, e)
                continue
            with self._lock:                          # the socket's newer prices win over the REST candles
                last = self._last.get(sym, (0, 0))[0]
            self._add(sym, {s: v for s, v in got.items() if s < last or not last})

    def _prune(self) -> None:
        cut = self.clock() - KEEP_SEC
        with self._lock:
            for series in self._series.values():
                for s in [s for s in series if s < cut]:
                    del series[s]


class Recorder:
    """Keeps every Chainlink price Polymarket streams for `coins`, for research: <folder>/<coin>/<UTC day>.csv
    ("unix_sec,price"), each second once and in order; past days are gzipped. Its own socket, subscribed with no
    symbol filter (a filtered subscription only streams one symbol live per connection), so it can't disturb the
    feed the bots trade on."""

    def __init__(self, folder: Path, coins=("btc", "eth", "sol", "xrp")):
        self.folder = Path(folder)
        self.coins = {c.lower() for c in coins}
        self._last: dict[str, int] = {}          # symbol -> last second written
        self._lock = threading.Lock()

    def start(self) -> None:
        # Off since 2026-11-30: Polymarket's free socket stopped streaming Chainlink prices (moved to PolyBolt, which
        # needs a Chainlink Data Streams key). The files recorded so far stay; _run is kept for a future key.
        log.info("price recorder: off (Polymarket's Chainlink prices now need a key); the recorded files stay")

    def _run(self) -> None:
        try:
            from websockets.sync.client import connect
        except ImportError:
            log.warning("price recorder: the websockets package is missing, not recording")
            return
        while True:
            try:
                with connect(URL, open_timeout=10) as ws:
                    ws.send(json.dumps({"action": "subscribe", "subscriptions": [ALL]}))
                    next_ping = time.time() + PING_SEC
                    while True:
                        if time.time() >= next_ping:
                            ws.send("PING")
                            next_ping = time.time() + PING_SEC
                        try:
                            msg = ws.recv(timeout=PING_SEC)
                        except TimeoutError:
                            continue
                        self._handle(msg)
            except Exception as e:  # noqa: BLE001 - network or disk: try again shortly
                log.debug("price recorder reconnecting: %s", e)
            time.sleep(3)

    def _handle(self, msg) -> None:
        if not isinstance(msg, str) or not msg.startswith("{"):
            return
        try:
            p = json.loads(msg).get("payload") or {}
        except ValueError:
            return
        sym = (p.get("symbol") or "").lower()
        if sym.split("/")[0] not in self.coins:
            return
        points = p["data"] if isinstance(p.get("data"), list) else [p] if "value" in p else []
        got = []
        for d in points:
            try:
                got.append((int(d["timestamp"]) // 1000, float(d["value"])))
            except (KeyError, TypeError, ValueError):
                continue
        if got:
            self.add(sym, got)

    def _path(self, sym: str, sec: int) -> Path:
        day = time.strftime("%Y-%m-%d", time.gmtime(sec))
        return self.folder / sym.split("/")[0] / f"{day}.csv"

    def _last_written(self, sym: str, sec: int) -> int:
        path = self._path(sym, sec)               # after a restart: carry on from today's file
        try:
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - 64))
                tail = f.read().decode(errors="ignore").strip().splitlines()
            return int(tail[-1].split(",")[0]) if tail and tail[-1][:1].isdigit() else 0
        except (OSError, ValueError):
            return 0

    def add(self, sym: str, points: list) -> None:
        with self._lock:
            if sym not in self._last:
                self._last[sym] = self._last_written(sym, max(s for s, _ in points))
            lines: dict[Path, list] = {}
            for sec, v in sorted(points):
                if sec <= self._last[sym]:
                    continue
                self._last[sym] = sec
                lines.setdefault(self._path(sym, sec), []).append(f"{sec},{v!r}\n")
            for path, rows in lines.items():
                new = not path.exists()
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a") as f:
                    if new:
                        f.write("unix_sec,price\n")
                    f.writelines(rows)
                if new:
                    self._compress_before(path)

    @staticmethod
    def _compress_before(today: Path) -> None:
        """gzip the coin's finished days (every .csv older than today's)."""
        import gzip
        import shutil
        for old in today.parent.glob("*.csv"):
            if old.name < today.name:
                with open(old, "rb") as src, gzip.open(str(old) + ".gz.tmp", "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(str(old) + ".gz.tmp", str(old) + ".gz")
                old.unlink()


# Every coin's live price. A symbol-filtered subscription streams live prices for only one symbol per connection
# (a second coin gets its backfill, then nothing), so live prices come from this unfiltered one; the filtered
# ones (_sub) are still sent for the last minute of prices they backfill on subscribing.
def _stream(sym: str) -> str:
    """"btc/usd" -> Binance's 1 s candle stream "btcusdt@kline_1s"."""
    return pair(sym).lower() + "@kline_1s"
