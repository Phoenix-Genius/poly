import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from poly_bot import prices
from poly_bot.prices import PriceFeed, Recorder

DAY = 1794700800          # a UTC midnight


class RecorderTest(unittest.TestCase):
    def test_writes_each_second_once_in_order_and_resumes(self):
        d = Path(tempfile.mkdtemp())
        r = Recorder(d)
        r.add("btc/usd", [(DAY + 5, 64700.1), (DAY + 6, 64701.25)])
        r.add("btc/usd", [(DAY + 4, 1.0), (DAY + 6, 2.0), (DAY + 7, 64702.123456)])   # a reconnect's backfill
        f = d / "btc" / "2026-11-15.csv"
        self.assertEqual(f.read_text().splitlines(),
                         ["unix_sec,price", f"{DAY + 5},64700.1", f"{DAY + 6},64701.25", f"{DAY + 7},64702.123456"])
        Recorder(d).add("btc/usd", [(DAY + 7, 9.0), (DAY + 8, 64703.0)])              # after a restart
        self.assertEqual(f.read_text().splitlines()[-2:], [f"{DAY + 7},64702.123456", f"{DAY + 8},64703.0"])

    def test_new_file_each_utc_day(self):
        d = Path(tempfile.mkdtemp())
        Recorder(d).add("eth/usd", [(DAY - 1, 3000.5), (DAY, 3001.0)])
        self.assertTrue((d / "eth" / "2026-11-14.csv.gz").exists())          # the finished day is gzipped
        self.assertFalse((d / "eth" / "2026-11-14.csv").exists())
        self.assertTrue((d / "eth" / "2026-11-15.csv").exists())

    def test_keeps_only_its_coins(self):
        d = Path(tempfile.mkdtemp())
        r = Recorder(d, coins=("btc",))
        r._handle('{"payload":{"symbol":"doge/usd","timestamp":%d000,"value":0.2}}' % DAY)
        r._handle('{"payload":{"symbol":"btc/usd","timestamp":%d000,"value":64000.5}}' % DAY)
        self.assertEqual([p.name for p in d.iterdir()], ["btc"])


def kline(pair, sec, close):
    return json.dumps({"stream": pair.lower() + "@kline_1s", "data": {"e": "kline", "k": {"s": pair, "t": sec * 1000,
                                                                                       "c": str(close), "x": True}}})


class PriceFeedTest(unittest.TestCase):
    def test_keeps_watched_coins_from_binance_klines(self):
        f = PriceFeed(clock=lambda: DAY + 1)
        f._symbols = {"btc/usd", "eth/usd"}           # watched (without starting the socket)
        for pair, v in (("BTCUSDT", 64000.5), ("ETHUSDT", 1800.25), ("DOGEUSDT", 0.2)):
            f._handle(kline(pair, DAY, v))
        f._handle('{"result": null, "id": 1}')        # a SUBSCRIBE answer
        self.assertEqual(f.price("BTC"), 64000.5)
        self.assertEqual(f.price("ETH"), 1800.25)
        self.assertNotIn("doge/usd", f._series)

    def test_backfill_from_rest_then_the_socket_wins(self):
        f = PriceFeed(clock=lambda: DAY + 10)
        f._symbols = {"btc/usd"}
        f._handle(kline("BTCUSDT", DAY + 9, 64009.0))
        rest = {DAY + i: 63000.0 + i for i in range(-990, 11)}
        with mock.patch.object(prices, "binance_seconds", lambda coin, a, b: rest):
            f._backfill(["btc/usd"])
        self.assertEqual(f._series["btc/usd"][DAY - 500], 62500.0)              # the minutes before: from REST
        self.assertEqual(f._series["btc/usd"][DAY + 9], 64009.0)                # the socket's own price is kept
        self.assertEqual(f.price("BTC"), 64009.0)

    def test_streams_and_pairs(self):
        self.assertEqual(prices._stream("btc/usd"), "btcusdt@kline_1s")
        self.assertEqual(prices.pair("xrp/usd"), "XRPUSDT")


class TwapTest(unittest.TestCase):
    def feed(self, now):
        f = PriceFeed(clock=lambda: now)
        f._symbols = {"btc/usd"}
        return f

    def test_twap_is_the_mean_from_62_to_3_seconds_before(self):
        f = self.feed(DAY + 100)
        f._series["btc/usd"] = {DAY + i: 64000.0 + i for i in range(-80, 101)}
        self.assertAlmostEqual(f.twap("BTC", DAY), 64000.0 + (-62 - 3) / 2)     # seconds -62 .. -3
        self.assertAlmostEqual(f.twap("BTC"), 64000.0 + (38 + 97) / 2)          # now = 100 s: 38 .. 97

    def test_a_gap_means_no_twap_and_the_spot_fallback(self):
        from types import SimpleNamespace
        f = self.feed(DAY + 100)
        f._series["btc/usd"] = {DAY + i: 64000.0 + i for i in range(-20, 101)}  # nothing before -20 s
        f._last["btc/usd"] = (DAY + 100, 64100.0)
        self.assertIsNone(f.twap("BTC", DAY))
        r = SimpleNamespace(slug="btc-updown-5m-x", start=DAY, end=DAY + 300)
        f._opens[r.slug] = 64000.0                                                # the spot Price To Beat
        with mock.patch.object(prices, "binance_seconds", mock.Mock(side_effect=prices.MarketError("offline"))):
            now, beat, exact = f.settle_prices("BTC", r, "5m")
        self.assertEqual((now, beat, exact), (64100.0, 64000.0, False))

    def test_an_old_start_comes_from_binance_rest_once(self):
        from types import SimpleNamespace
        f = self.feed(DAY + 3000)                                                  # a 1h round, 50 min in
        f._series["btc/usd"] = {DAY + 3000 - i: 65000.0 for i in range(0, 900)}
        r = SimpleNamespace(slug="btc-updown-1h-x", start=DAY, end=DAY + 3600)
        got = mock.Mock(return_value={DAY + i: 64000.0 + i for i in range(-62, -2)})
        with mock.patch.object(prices, "binance_seconds", got):
            self.assertAlmostEqual(f.twap_to_beat("BTC", r), 64000.0 + (-62 - 3) / 2)
            self.assertAlmostEqual(f.twap_to_beat("BTC", r), 64000.0 + (-62 - 3) / 2)   # kept
        self.assertEqual(got.call_count, 1)


if __name__ == "__main__":
    unittest.main()
