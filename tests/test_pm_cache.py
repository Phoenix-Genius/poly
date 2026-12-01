"""Polymarket answers shared by every bot (one request for 200 bots), so the app stays under its rate limit (429)."""
import threading
import unittest
from unittest import mock

from poly_bot import markets
from poly_bot.markets import MarketError, Polymarket

from tests.fakes import Clock


def rnd(start):
    return markets.Round(slug=f"btc-updown-5m-{int(start)}", title="r", start=start, end=start + 300, up_token="U",
                         down_token="D", accepting=True, closed=False, result=None, up_price=None)


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(1_800_000_010.0)
        self.pm = Polymarket(self.clock)
        self.pm._series[("BTC", "5m")] = "1"
        self.calls = []

    def fake_get(self, answer):
        def get(url, params=None, **kw):
            self.calls.append(url)
            if isinstance(answer, Exception):
                raise answer
            return answer(url) if callable(answer) else answer
        return mock.patch.object(markets, "get_json", get)

    def test_many_bots_one_request_until_the_round_ends(self):
        start = 1_800_000_000.0
        def fetch(coin, tf, limit):
            self.calls.append("events")
            return [rnd(start), rnd(start + 300)]
        with mock.patch.object(self.pm, "_open_rounds", fetch):
            out = []
            threads = [threading.Thread(target=lambda: out.append(self.pm.current_round("BTC", "5m"))) for _ in range(200)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(self.calls), 1)
            self.assertTrue(all(cur.start == start for cur, _ in out))
            self.clock.t += markets.ROUNDS_TTL + 0.1                 # stale: asked again
            self.pm.open_rounds("BTC", "5m")
            self.assertEqual(len(self.calls), 2)
            self.clock.t = start + 300                               # the first round ended: asked at once
            self.pm.open_rounds("BTC", "5m")
            self.assertEqual(len(self.calls), 3)

    def test_best_asks_shared_for_a_second(self):
        r = markets.Round(slug="s", title="t", start=0, end=300, up_token="U", down_token="D", accepting=True,
                          closed=False, result=None, up_price=None)
        with self.fake_get({"asks": [{"price": "0.40", "size": "10"}], "bids": []}):
            a = self.pm.best_asks(r)
            a["up"] = 0.99                                           # a copy: the shared answer isn't changed
            self.assertEqual(self.pm.best_asks(r), {"up": 0.40, "down": 0.40})
            self.assertEqual(len(self.calls), 2)                     # one book per side, once
            self.clock.t += markets.ASKS_TTL + 0.1
            self.pm.best_asks(r)
            self.assertEqual(len(self.calls), 4)

    def test_a_refusal_isnt_asked_again_by_every_bot(self):
        with self.fake_get(MarketError("HTTP Error 429: Too Many Requests")):
            for _ in range(50):
                with self.assertRaises(MarketError):
                    self.pm.last_result("BTC", "5m")
            self.assertEqual(len(self.calls), 1)
        self.clock.t += markets.ERROR_TTL + 0.1
        with self.fake_get([]):
            self.assertIsNone(self.pm.last_result("BTC", "5m"))


if __name__ == "__main__":
    unittest.main()
