"""Paper balance empty or 0 = unlimited paper money: the ladder never ends for lack of money."""
import tempfile
import unittest
from pathlib import Path

from poly_bot.config import UNLIMITED, BotConfig
from poly_bot.engine import Bot
from poly_bot.paper import PaperClient
from tests.fakes import Clock, FakePM
from tests.test_engine import bot_round_end


class UnlimitedPaperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.clock = Clock(1_800_000_000.0)
        self.pm = FakePM(self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, balance: float, **settings) -> Bot:
        cfg = BotConfig(self.dir, **{"side_mode": "up_only", "base_profit_usd": 2.5, "paper_balance_usd": balance,
                                     "on_ladder_end": "stop", **settings})
        client = PaperClient(cfg.paper_file, cfg.paper_balance_usd, self.pm)
        client.unlimited = cfg.paper_unlimited
        return Bot(cfg, client, self.pm, clock=self.clock)

    def lose(self, bot: Bot) -> None:
        self.clock.t += 5
        bot.tick()
        self.assertIsNotNone(bot.bet, bot.message)
        slug = bot.bet["slug"]
        self.clock.t = bot.bet["end"] + 1
        bot.tick()
        self.pm.results[slug] = "down"
        bot._next_settle_check = 0
        bot.tick()
        self.clock.t = bot_round_end(slug)

    def test_zero_is_unlimited_paper_only(self):
        self.assertTrue(BotConfig(self.dir, paper_balance_usd=0).paper_unlimited)
        self.assertFalse(BotConfig(self.dir, paper_balance_usd=1000).paper_unlimited)
        self.assertFalse(BotConfig(self.dir, paper_balance_usd=0, network="live").paper_unlimited)
        BotConfig(self.dir, paper_balance_usd=0).validate()
        with self.assertRaises(ValueError):
            BotConfig(self.dir, paper_balance_usd=-1).validate()

    def test_needs_a_balance_for_percent_and_steps_to_survive(self):
        with self.assertRaisesRegex(ValueError, "percent"):
            BotConfig(self.dir, paper_balance_usd=0, sizing="percent").validate()
        with self.assertRaisesRegex(ValueError, "Steps to survive"):
            BotConfig(self.dir, paper_balance_usd=0, entry_mode="side", target_steps=7).validate()

    def test_ladder_goes_past_what_a_balance_could_pay(self):
        small = self.make(30)                         # $30 pays steps 1-3 (about $19), not step 4
        for _ in range(3):
            self.lose(small)
        self.clock.t += 5
        small.tick()
        self.assertIsNone(small.bet)
        self.assertTrue(small.halted, "the $30 bot should have hit a ladder end")
        self.tmp.cleanup(); self.tmp = tempfile.TemporaryDirectory(); self.dir = Path(self.tmp.name)
        bot = self.make(0)
        self.assertEqual(bot.budget_left(), UNLIMITED)
        for _ in range(8):
            self.lose(bot)
        self.assertFalse(bot.halted, bot.halt_message)
        self.assertEqual(bot.ladder.step, 9)
        self.assertLess(bot.client.balance(), 0)      # the balance is then the profit: below 0 after losses
        self.assertAlmostEqual(bot.client.balance(), bot.ladder.pnl, places=4)

    def test_set_start_to_unlimited_keeps_the_profit(self):
        c = PaperClient(self.dir / "p.json", 1000, self.pm)
        c.data["balance"] = 990.0                     # lost $10
        self.assertAlmostEqual(c.set_start(0), -10.0)
        c.unlimited = True
        self.assertAlmostEqual(c.set_start(500), 490.0)


if __name__ == "__main__":
    unittest.main()


class UnlimitedAppTest(unittest.TestCase):
    def test_status_plan_switch_and_bulk(self):
        from poly_bot.web import App
        with tempfile.TemporaryDirectory() as tmp:
            app = App(Path(tmp) / "profiles", FakePM(Clock()))
            bot_id = app.create({"coin": "BTC", "timeframe": "5m", "name": "u"})["id"]
            c = app.get(bot_id)
            s = c.put_settings({"paper_balance_usd": 0, "target_steps": 0})
            self.assertTrue(c.bot.client.unlimited)
            self.assertEqual(s["budget_left"], UNLIMITED)
            self.assertEqual(s["balance"], UNLIMITED)                # the page shows it as ∞
            view = c.plan({"price": 0.5})
            self.assertTrue(all(r["fits"] for r in view["rows"]))
            c.put_settings({"paper_balance_usd": 1000})             # back to a balance: limited again
            self.assertFalse(c.bot.client.unlimited)
            self.assertAlmostEqual(c.bot.client.balance(), 1000)
            d = app.bulk_create({"copy_from": bot_id, "paper_balance_usd": 0,
                                 "bots": [{"name": "b1", "settings": {}}]})
            self.assertTrue(app.get(d["ids"][0]).cfg.paper_unlimited)
