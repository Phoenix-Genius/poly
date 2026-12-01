"""Price entry: bet only when a side's price came into the Price range from below or from above."""
import json
import tempfile
import unittest
from types import SimpleNamespace

from poly_bot.config import BotConfig
from poly_bot.engine import Bot
from poly_bot.paper import PaperClient
from poly_bot.strategy import EntryTracker, conditions_text, side_blocked, sides_allowed
from poly_bot.volume import VolumeFeed

from tests.fakes import Clock, FakePM


def rnd(start=1000.0):
    return SimpleNamespace(up_token="U", down_token="D", start=start, end=start + 300)


def cfg(entry, **kw):
    return BotConfig(".", **{"entry_mode": "side", "side_mode": "up_only", "cond_time": "off", "cond_price": "and",
                             "cond_price_min": 0.30, "cond_price_max": 0.40, "cond_price_entry": entry, **kw})


class TrackerTest(unittest.TestCase):
    def test_from_above_and_from_below(self):
        t = EntryTracker()
        t.watch_round(rnd(), 1000)
        self.assertEqual(t.came_from("U", 0.30, 0.40), "above")     # opens near 0.50: a range under it, from above
        self.assertEqual(t.came_from("U", 0.60, 0.70), "below")     # a range over it, from below
        t.note("U", 0.25, 1010)
        t.note("U", 0.35, 1011)
        self.assertEqual(t.came_from("U", 0.30, 0.40), "below")     # dipped under, came back up
        t.note("U", 0.45, 1020)
        t.note("U", 0.38, 1021)
        self.assertEqual(t.came_from("U", 0.30, 0.40), "above")     # the latest way in counts

    def test_edge_jitter_isnt_a_new_entry(self):
        t = EntryTracker()
        t.watch_round(rnd(), 1000)
        for i, p in enumerate([0.35, 0.29, 0.31, 0.29, 0.30]):      # 0.29 is inside the 0.02 margin
            t.note("U", p, 1001 + i)
        self.assertEqual(t.came_from("U", 0.30, 0.40), "above")
        t.note("U", 0.27, 1010)                                    # clearly under: now it counts
        t.note("U", 0.31, 1011)
        self.assertEqual(t.came_from("U", 0.30, 0.40), "below")

    def test_unknown_after_a_restart_mid_round(self):
        t = EntryTracker()
        t.watch_round(rnd(), 1100)                                 # first seen 100 s in: no 0.50 seed
        t.note("U", 0.35, 1100)
        self.assertIsNone(t.came_from("U", 0.30, 0.40))
        t.note("U", 0.50, 1101)
        t.note("U", 0.36, 1102)
        self.assertEqual(t.came_from("U", 0.30, 0.40), "above")

    def test_a_range_around_050_starts_unknown(self):
        t = EntryTracker()
        t.watch_round(rnd(), 1000)
        self.assertIsNone(t.came_from("U", 0.45, 0.55))
        self.assertIsNone(t.came_from("unseen", 0.30, 0.40))

    def test_forget_and_the_token_cap(self):
        from poly_bot import strategy
        t = EntryTracker()
        t.watch_round(rnd(), 1000)
        t.forget(["U"])
        self.assertIsNone(t.came_from("U", 0.30, 0.40))
        old, strategy.MAX_TOKENS = strategy.MAX_TOKENS, 3
        try:
            for i in range(5):
                t.note(f"T{i}", 0.2, 1000)
            self.assertIsNone(t.came_from("T0", 0.30, 0.40))
            self.assertEqual(t.came_from("T4", 0.30, 0.40), "below")
        finally:
            strategy.MAX_TOKENS = old


class RuleTest(unittest.TestCase):
    prices = {"up": 0.35, "down": 0.66}

    def test_any_ignores_the_way(self):
        self.assertEqual(sides_allowed(cfg("any"), 100, None, self.prices)[0], ["up"])

    def test_needs_the_right_way(self):
        c = cfg("from_below")
        self.assertEqual(sides_allowed(c, 100, None, self.prices, {"up": "below", "down": None})[0], ["up"])
        sides, why = sides_allowed(c, 100, None, self.prices, {"up": "above", "down": None})
        self.assertEqual(sides, [])
        self.assertIn("UP is in 0.30-0.40, but came from above; needs from below", why)
        sides, why = sides_allowed(c, 100, None, self.prices, {"up": None, "down": None})
        self.assertIn("isn't known yet", why)
        self.assertIn("came from above; needs from below", side_blocked(c, "up", 100, None, self.prices, {"up": "above"}))
        self.assertEqual(side_blocked(c, "up", 100, None, self.prices, {"up": "below"}), "")

    def test_off_with_price_off_and_in_the_text(self):
        self.assertEqual(sides_allowed(cfg("from_above", cond_price="off"), 100, None, self.prices)[0], ["down", "up"])
        self.assertIn("price 0.30-0.40 from above", conditions_text(cfg("from_above")))

    def test_bad_value(self):
        with self.assertRaises(ValueError):
            cfg("sideways").validate()


class FeedTest(unittest.TestCase):
    def test_price_messages_go_to_the_tracker(self):
        clock = Clock(1000.0)
        f = VolumeFeed(clock)
        f.available = False                                        # no socket in tests; watch() still seeds
        f.watch(SimpleNamespace(slug="r", up_token="U", down_token="D", start=1000.0, end=1300.0))
        f._token_slug.update(U="r", D="r")
        clock.t = 1005
        f._handle(json.dumps({"event_type": "best_bid_ask", "asset_id": "U", "best_ask": "0.25"}))
        clock.t = 1006
        f._handle(json.dumps([{"event_type": "price_change", "price_changes": [
            {"asset_id": "U", "best_ask": "0.33"}, {"asset_id": "D", "best_ask": "0.68"}]}]))
        f._handle(json.dumps({"event_type": "book", "asset_id": "D", "asks": [{"price": "0.70"}, {"price": "0.69"}]}))
        f._handle(json.dumps({"event_type": "best_bid_ask", "asset_id": "other", "best_ask": "0.1"}))   # not watched
        self.assertEqual(f.entries.came_from("U", 0.30, 0.40), "below")
        self.assertEqual(f.entries.came_from("D", 0.60, 0.70), "below")
        self.assertIsNone(f.entries.came_from("other", 0.30, 0.40))


class BotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()                                       # a round's start
        self.pm = FakePM(self.clock, up=0.50, down=0.51)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, entry):
        c = BotConfig(self.tmp.name, entry_mode="side", side_mode="up_only", base_profit_usd=2.5, cond_time="off",
                      cond_price="and", cond_price_min=0.30, cond_price_max=0.40, cond_price_entry=entry)
        return Bot(c, PaperClient(c.paper_file, 1000, self.pm), self.pm, clock=self.clock)

    def step(self, bot, up, secs=2):
        self.clock.t += secs
        self.pm.prices.update(up=up, down=round(1.01 - up, 2))
        bot.tick()

    def test_from_below_waits_for_a_dip_under_the_range(self):
        bot = self.make("from_below")
        self.step(bot, 0.50)
        self.step(bot, 0.36)                                       # fell in from 0.50: from above
        self.assertIsNone(bot.bet)
        self.assertIn("came from above; needs from below", bot.message)
        self.step(bot, 0.26)                                       # under 0.28
        self.assertIsNone(bot.bet)
        self.step(bot, 0.33)                                       # and back up into the range
        self.assertEqual((bot.bet["side"], bot.bet["price"]), ("up", 0.33))
        self.assertEqual(bot.bet["entry"], "below")                # kept for History's Entry column

    def test_from_above_bets_the_first_fall_into_the_range(self):
        self.clock.t -= 20                                         # running in the round before: the next is watched
        bot = self.make("from_above")
        self.step(bot, 0.50, secs=0)
        self.step(bot, 0.37, secs=25)                              # first check of the round 5 s in, already inside
        self.assertEqual(bot.bet["side"], "up")                    # the 0.50 seed at the start: from above
        self.assertEqual(bot.bet["entry"], "above")

    def test_started_mid_round_the_way_is_unknown(self):
        bot = self.make("from_above")
        self.step(bot, 0.37, secs=5)
        self.assertIsNone(bot.bet)
        self.assertIn("isn't known yet", bot.message)


class ReplayTest(unittest.TestCase):
    def test_simulation_uses_the_same_rule(self):
        from poly_bot.simulate import entry_for
        fall = {"start": 0, "end": 300, "result": "up", "h": [[0, 0.5], [60, 0.35], [120, 0.2], [180, 0.36], [300, 0.4]]}
        t, side, _ = entry_for(cfg("from_above"), fall, "up")[:3]
        self.assertLess(t, 70)                                     # the first fall from 0.50
        self.assertEqual(entry_for(cfg("from_above"), fall, "up")[3], "above")   # History's Entry column
        t, side, _, came = entry_for(cfg("from_below"), fall, "up")
        self.assertEqual(came, "below")
        self.assertGreater(t, 150)                                 # after the dip to 0.20, on the way back up
        self.assertIsNone(entry_for(cfg("from_below"), {**fall, "h": [[0, 0.5], [300, 0.33]]}, "up"))


if __name__ == "__main__":
    unittest.main()
