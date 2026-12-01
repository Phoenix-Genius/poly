"""Held / Bet in count only while the bot runs (stopped time isn't counted)."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from poly_bot.config import BotConfig
from poly_bot.engine import Bot
from poly_bot.paper import PaperClient
from poly_bot.strategy import Ladder

from tests.fakes import Clock, FakePM

T0 = 1_800_000_000          # a round start (multiple of 300)


class LadderRunTest(unittest.TestCase):
    def test_counts_only_running_time_and_rounds(self):
        lad = Ladder(since=T0)
        lad.run_start(T0)
        lad.run_stop(T0 + 600, 300)                    # 10 min: rounds T0, T0+300, T0+600
        self.assertEqual((lad.held_secs(T0 + 99999), lad.held_rounds(T0 + 99999, 300)), (600, 3))
        lad.run_start(T0 + 86400)                      # a day stopped, then running again for 5 min
        self.assertEqual(lad.held_secs(T0 + 86400 + 300), 900)
        self.assertEqual(lad.held_rounds(T0 + 86400 + 300, 300), 5)

    def test_a_restart_in_the_same_round_counts_it_once(self):
        lad = Ladder(since=T0)
        lad.run_start(T0 + 10)
        lad.run_stop(T0 + 20, 300)
        lad.run_start(T0 + 30)
        lad.run_stop(T0 + 40, 300)
        self.assertEqual((lad.held_secs(T0), lad.held_rounds(T0, 300)), (20, 1))

    def test_never_started(self):
        self.assertIsNone(Ladder().held_secs(T0))
        self.assertIsNone(Ladder().held_rounds(T0, 300))


class EngineRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock(T0)
        self.pm = FakePM(self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self):
        c = BotConfig(self.tmp.name, entry_mode="side", side_mode="up_only", base_profit_usd=2.5)
        return Bot(c, PaperClient(c.paper_file, 1000, self.pm), self.pm, clock=self.clock)

    def test_stopped_time_isnt_held(self):
        bot = self.make()
        stop = threading.Event()
        stop.set()
        bot.on_start()
        self.clock.t += 3600
        bot.run(stop)                                  # stopped after an hour
        self.clock.t += 10 * 86400                     # ten days stopped
        self.assertEqual(bot.ladder.held_secs(self.clock()), 3600)
        again = self.make()                            # saved: the same after the app restarts
        self.assertEqual(again.ladder.held_secs(self.clock()), 3600)
        self.assertEqual(again.ladder.held_rounds(self.clock(), 300), 13)

    def test_old_state_rebuilt_from_bot_log(self):
        c = BotConfig(self.tmp.name)
        Path(c.state_file).write_text(json.dumps({"ladder": {"since": 1_795_000_000.0}}))
        # JST lines: two runs since the Reset (1 h and 30 min), one before it (not counted)
        (Path(c.folder) / "bot.log").write_text(
            "2026-11-17 00:00:00 INFO    Started: old\n"
            "2026-11-17 01:00:00 INFO    Stopped\n"
            "2026-11-21 10:00:00 INFO    Started: BTC 5m\n"
            "2026-11-21 10:30:00 INFO    some line\n"
            "2026-11-21 11:00:00 INFO    Started: BTC 5m\n"   # no Stopped before it: the app was killed at 10:30
            "2026-11-21 11:00:00 INFO    Stopped\n"
            "2026-11-25 09:00:00 INFO    Started: BTC 5m\n"
            "2026-11-25 10:00:00 INFO    Stopped\n")
        bot = Bot(c, PaperClient(c.paper_file, 1000, self.pm), self.pm, clock=self.clock)
        self.assertEqual(bot.ladder.held_secs(self.clock()), 5400)


if __name__ == "__main__":
    unittest.main()
