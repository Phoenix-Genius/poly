"""Selling a bet before its round ends (paper): take profit, stop loss, time left, move against."""
import tempfile
import unittest
from pathlib import Path

from poly_bot.config import BotConfig
from poly_bot.engine import Bot
from poly_bot.paper import PaperClient
from poly_bot.strategy import fee_per_share, sell_reason, walk_bids
from poly_bot.trades import read_trades

from tests.fakes import Clock, FakePM


class BidsPM(FakePM):
    """FakePM with bids: bids[side] = the best bid (deep)."""
    def __init__(self, clock):
        super().__init__(clock)
        self.bids = {"up": 0.49, "down": 0.50}

    def book(self, token):
        b = super().book(token)
        p = self.bids.get(token.rsplit(":", 1)[1])
        b["bids"] = [] if p is None else [(p, 1e6)]
        return b


class WalkBidsTest(unittest.TestCase):
    def test_best_bids_first_fee_taken_all_or_nothing(self):
        f = walk_bids([(0.80, 5), (0.85, 5)], 8)
        self.assertAlmostEqual(f.avg_price, (5 * 0.85 + 3 * 0.80) / 8)
        fee = 5 * fee_per_share(0.85) + 3 * fee_per_share(0.80)
        self.assertAlmostEqual(f.cost, 5 * 0.85 + 3 * 0.80 - fee, places=6)
        self.assertIsNone(walk_bids([(0.80, 5)], 8))       # too thin: no sale


class SellReasonTest(unittest.TestCase):
    def test_each_condition(self):
        c = BotConfig(".", sell_tp=0.85, sell_sl=0.35, sell_time_sec=30, sell_move_usd=20)
        self.assertEqual(sell_reason(c, "up", 200, 0.60, 5.0), "")
        self.assertIn("take profit", sell_reason(c, "up", 200, 0.86, 5.0))
        self.assertIn("stop loss", sell_reason(c, "up", 200, 0.30, 5.0))
        self.assertIn("time", sell_reason(c, "up", 25, 0.60, 5.0))
        self.assertIn("move against", sell_reason(c, "up", 200, 0.60, -21.0))   # Up bet, coin $21 below
        self.assertEqual(sell_reason(c, "down", 200, 0.60, -21.0), "")          # Down bet: that's its way
        self.assertIn("move against", sell_reason(c, "down", 200, 0.60, 25.0))
        self.assertEqual(sell_reason(BotConfig("."), "up", 1, 0.99, -500.0), "")  # all off: hold to the end

    def test_validation(self):
        with self.assertRaises(ValueError):
            BotConfig(".", sell_tp=0.5, sell_sl=0.6).validate()               # stop loss above take profit
        with self.assertRaises(ValueError):
            BotConfig(".", sell_tp=1.5).validate()
        with self.assertRaises(ValueError):
            BotConfig(".", network="live", sell_tp=0.85).validate()           # paper only for now
        BotConfig(".", sell_tp=0.85, sell_sl=0.35, sell_time_sec=30, sell_move_usd=20).validate()


class SellEngineTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.clock = Clock(1_800_000_000)
        self.pm = BidsPM(self.clock)

    def make(self, **kw):
        c = BotConfig(self.dir, **{"side_mode": "up_only", "sizing": "multiply", "start_usd": 10, "multiplier": 2, **kw})
        return Bot(c, PaperClient(c.paper_file, 1000, self.pm), self.pm, clock=self.clock)

    def bet(self, bot):
        self.clock.t += 5
        bot.tick()
        self.assertIsNotNone(bot.bet, bot.message)
        return bot.bet

    def test_take_profit_sells_and_counts_a_win(self):
        bot = self.make(sell_tp=0.85)
        b = self.bet(bot)
        self.clock.t += 30
        self.pm.bids["up"] = 0.70
        bot.tick()
        self.assertIsNotNone(bot.bet)                     # not yet
        self.pm.bids["up"] = 0.86
        bot.tick()
        self.assertIsNone(bot.bet)
        row = read_trades(bot.cfg.trade_log)[-1]
        self.assertEqual((row["exit"], row["result"], row["result_by"]), ("sold", "up", "sold"))
        self.assertIn("take profit", row["sell_reason"])
        got = b["shares"] * 0.86 - b["shares"] * fee_per_share(0.86)
        self.assertAlmostEqual(float(row["payout"]), got, places=3)
        self.assertAlmostEqual(float(row["pnl"]), got - b["cost"], places=3)
        self.assertEqual((bot.ladder.step, bot.ladder.wins), (1, 1))
        self.assertAlmostEqual(bot.client.balance(), 1000 - b["cost"] + got, places=3)
        self.assertEqual(bot.client.positions(), {})
        bot.tick()                                        # the same round: no second bet
        self.assertIsNone(bot.bet)

    def test_stop_loss_counts_a_loss_and_steps_up(self):
        bot = self.make(sell_sl=0.35)
        b = self.bet(bot)
        self.pm.bids["up"] = 0.30
        self.clock.t += 60
        bot.tick()
        row = read_trades(bot.cfg.trade_log)[-1]
        self.assertEqual((row["exit"], row["result"]), ("sold", "down"))   # counted as a loss
        self.assertLess(float(row["pnl"]), 0)
        self.assertGreater(float(row["payout"]), 0)       # but not the whole bet lost
        self.assertEqual((bot.ladder.step, bot.ladder.losses), (2, 1))
        self.assertAlmostEqual(bot.ladder.streak_lost, b["cost"] - float(row["payout"]), places=3)

    def test_time_left_and_thin_bids(self):
        bot = self.make(sell_time_sec=30)
        self.bet(bot)
        self.pm.bids["up"] = None                         # no buyers: wait
        self.clock.t = bot.bet["end"] - 20
        bot.tick()
        self.assertIsNotNone(bot.bet)
        self.assertIn("bids can't take", bot.message)
        self.pm.bids["up"] = 0.55
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("time", read_trades(bot.cfg.trade_log)[-1]["sell_reason"])

    def test_take_profit_dollars(self):
        """Take profit $1: sells once a sale now (every share into the bids, both fees) makes $1 or more."""
        bot = self.make(sell_profit_usd=1)
        self.bet(bot)                                       # $10 at 0.50: about 19 shares
        self.clock.t += 20
        self.pm.bids["up"] = 0.52
        bot.tick()
        self.assertIsNotNone(bot.bet)                       # +2 cents a share isn't $1 after fees
        self.pm.bids["up"] = 0.60
        bot.tick()
        self.assertIsNone(bot.bet)
        row = read_trades(bot.cfg.trade_log)[-1]
        self.assertGreaterEqual(float(row["pnl"]), 1.0)
        self.assertIn("makes $", row["sell_reason"])
        self.assertEqual(row["result"], "up")

    def test_no_sell_setting_holds_to_the_end(self):
        bot = self.make()
        self.bet(bot)
        self.pm.bids["up"] = 0.99
        self.clock.t += 60
        bot.tick()
        self.assertIsNotNone(bot.bet)


if __name__ == "__main__":
    unittest.main()
