"""side mode uses the conditions too (2026-11-23): the Side mode picks the side, and every condition that is on must
be true for it. Old side settings (Min/Max price, Entry window) become the same conditions."""
import json
import random
import tempfile
import unittest
from pathlib import Path

from poly_bot.config import BotConfig, load_config
from poly_bot.engine import Bot
from poly_bot.paper import PaperClient
from poly_bot.simulate import DEFAULT_GAP, default_gap, entry_for, needs_coin
from poly_bot.strategy import buy_cap, entry_span, side_blocked

from tests.fakes import Clock, FakePM


def side(**kw):
    return BotConfig(".", **{"entry_mode": "side", **kw})


class UpgradeTest(unittest.TestCase):
    def test_old_side_settings_become_conditions(self):
        c = side(min_price=0.40, max_price=0.60, entry_window_sec=60)
        self.assertEqual((c.conditions(), c.cond_price_min, c.cond_price_max, c.cond_time_sec, c.cond_time_min_sec),
                         ({"time": "and", "price": "and"}, 0.40, 0.60, 0, 240))
        self.assertEqual(entry_span(c, 300), (0.0, 60))
        auto = side(timeframe="15m", min_price=0, max_price=0.55, entry_window_sec=0)   # auto = the first third
        self.assertEqual((auto.cond_time_min_sec, auto.cond_price_min), (600, 0.01))  # Min 0 = no minimum
        self.assertEqual(entry_span(auto, 900), (0.0, 300))
        whole = side(entry_window_sec=300)                 # a window as long as the round: no time limit
        self.assertEqual(whole.conditions(), {"price": "and"})
        for x in (c, auto, whole):
            x.validate()

    def test_old_side_file_keeps_betting_the_same(self):
        """A saved side bot had the old conditions' values too (unused then): they are replaced, Move is off."""
        d = Path(tempfile.mkdtemp())
        (d / "config.json").write_text(json.dumps({"entry_mode": "side", "side_mode": "random", "min_price": 0.45,
                                                   "max_price": 0.55, "entry_window_sec": 0, "cond_time": "and",
                                                   "cond_time_sec": 90, "cond_move": "and", "cond_move_usd": 10}))
        c = load_config(d / "config.json")
        self.assertEqual((c.conditions(), entry_span(c, 300), buy_cap(c)), ({"time": "and", "price": "and"}, (0.0, 100), 0.55))
        self.assertNotIn("min_price", c.settings())

    def test_old_conditions_file_missing_keys_keeps_old_defaults(self):
        d = Path(tempfile.mkdtemp())
        (d / "config.json").write_text(json.dumps({"entry_mode": "conditions", "min_price": 0.45, "max_price": 0.55,
                                                   "cond_time": "and", "cond_time_sec": 120}))
        c = load_config(d / "config.json")
        self.assertEqual((c.cond_time_min_sec, c.cond_price_min, c.cond_price_max), (0, 0.0, 0.0))
        self.assertEqual(c.conditions(), {"move": "and", "price": "and", "time": "and"})   # Move mode: Move always


class SideBlockedTest(unittest.TestCase):
    def test_the_picked_side_must_pass_every_condition(self):
        c = side(cond_time="and", cond_time_sec=0, cond_time_min_sec=200, cond_move_usd=10,
                 cond_price="and", cond_price_min=0.45, cond_price_max=0.55)
        self.assertEqual(c.conditions(), {"price": "and", "time": "and"})   # no Move in side mode
        self.assertEqual(BotConfig(".", **{**c.settings(), "entry_mode": "conditions"}).conditions()["move"], "and")
        prices = {"up": 0.52, "down": 0.49}
        self.assertEqual(side_blocked(c, "up", 250, -12.0, prices), "")      # a move the other way doesn't matter
        self.assertIn("past the 200 s limit", side_blocked(c, "up", 150, 12.0, prices))
        self.assertIn("UP costs 0.6, outside 0.45-0.55", side_blocked(c, "up", 250, 12.0, {"up": 0.6, "down": 0.41}))

    def test_no_condition_bets_any_time_at_any_price(self):
        c = side(cond_time="off", cond_price="off")
        self.assertEqual(side_blocked(c, "down", 20, None, {"up": 0.9, "down": 0.1}), "")
        self.assertEqual((entry_span(c, 300), buy_cap(c)), ((0.0, 295), 0.99))


class SideEngineTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.clock = Clock(1_800_000_000)
        self.pm = FakePM(self.clock)

    def make(self, **kw):
        c = BotConfig(self.dir, **{"entry_mode": "side", "base_profit_usd": 2.5, **kw})
        return Bot(c, PaperClient(c.paper_file, 1000, self.pm), self.pm, clock=self.clock, rng=random.Random(1))

    def test_random_side_is_picked_once_per_round(self):
        """A coin flip at every check would bet whichever side first passes the price: one flip per round instead."""
        bot = self.make(side_mode="random", cond_price_min=0.45, cond_price_max=0.55)
        self.pm.prices.update(up=0.70, down=0.31)        # neither side in 0.45-0.55
        self.clock.t += 5
        bot.tick()
        picked = bot._picked[bot.pm.current_round("BTC", "5m")[0].slug]
        for _ in range(20):
            bot.tick()
            self.assertIsNone(bot.bet)
            self.assertEqual(bot._picked[bot.pm.current_round("BTC", "5m")[0].slug], picked)
        self.assertIn(f"Side mode picked {picked.upper()}", bot.message)
        self.pm.prices.update(up=0.50, down=0.51)
        bot.tick()
        self.assertEqual(bot.bet["side"], picked)

    def test_side_mode_with_a_late_time_window(self):
        """Side mode can now bet late in the round too, e.g. the last 90 s at any price."""
        bot = self.make(side_mode="up_only", cond_time="and", cond_time_sec=90, cond_time_min_sec=0, cond_price="off")
        self.clock.t += 5
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("Waiting until 1m 30s are left", bot.message)
        self.pm.prices.update(up=0.85, down=0.16)
        self.clock.t += 210
        bot.tick()
        self.assertEqual((bot.bet["side"], bot.bet["best_price"]), ("up", 0.85))


class SideReplayTest(unittest.TestCase):
    def test_replay_buys_the_picked_side_when_it_passes(self):
        c = side(cond_time="and", cond_time_sec=0, cond_time_min_sec=200, cond_price="and",
                 cond_price_min=0.45, cond_price_max=0.55)
        rnd = {"start": 0, "end": 300, "result": "up", "h": [[0, 0.62], [60, 0.50], [120, 0.7], [300, 0.9]]}
        t, s, price = entry_for(c, rnd, "up")[:3]
        self.assertEqual(s, "up")
        self.assertTrue(30 < t <= 100 and 0.45 <= price <= 0.55)
        self.assertIsNone(entry_for(c, {**rnd, "h": [[0, 0.8], [300, 0.9]]}, "up"))   # never in range in the window

    def test_gap_and_coin(self):
        self.assertEqual(default_gap(side()), DEFAULT_GAP["side"])
        self.assertTrue(needs_coin(side(entry_mode="conditions")))   # Move mode always needs the coin's price
        self.assertFalse(needs_coin(side()))


if __name__ == "__main__":
    unittest.main()
