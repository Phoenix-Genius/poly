import json
import tempfile
import threading
import unittest
from pathlib import Path

from poly_bot.config import BotConfig
from poly_bot.engine import Bot
from poly_bot.paper import PaperClient
from poly_bot.charts import jst_unix
from poly_bot.trades import read_events, read_trades
from tests.fakes import Clock, FakePM


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.clock = Clock(1_800_000_000.0)          # a round boundary (divisible by 300)
        self.pm = FakePM(self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **settings) -> Bot:
        cfg = BotConfig(self.dir, **{"side_mode": "up_only", "base_profit_usd": 2.5, **settings})
        client = PaperClient(cfg.paper_file, 1000, self.pm)
        return Bot(cfg, client, self.pm, clock=self.clock)

    def play(self, bot: Bot, result: str) -> None:
        """Bet in the round now running, let it end with `result`, settle, and move to the next round's start."""
        self.clock.t += 5
        bot.tick()
        self.assertIsNotNone(bot.bet, bot.message)
        slug = bot.bet["slug"]
        self.clock.t = bot.bet["end"] + 1
        bot.tick()                                   # ended, no result yet
        self.assertEqual(bot.phase, "settling")
        self.pm.results[slug] = result
        bot._next_settle_check = 0
        bot.tick()
        self.assertIsNone(bot.bet)
        self.clock.t = bot_round_end(slug)           # the next round's start

    def test_loss_loss_win_recovers(self):
        bot = self.make()
        self.play(bot, "down")
        self.play(bot, "down")
        self.assertEqual(bot.ladder.step, 3)
        lost = bot.ladder.streak_lost
        self.play(bot, "up")
        self.assertEqual(bot.ladder.step, 1)
        self.assertGreaterEqual(bot.ladder.pnl, 2.5 - 0.05)    # one win paid back both losses plus the profit
        self.assertLess(bot.ladder.pnl, 2.5 + 0.1)
        self.assertAlmostEqual(bot.client.balance(), 1000 + bot.ladder.pnl, places=4)
        rows = read_trades(bot.cfg.trade_log)
        self.assertEqual([r["result"] for r in rows], ["down", "down", "up"])
        self.assertEqual([r["step"] for r in rows], ["1", "2", "3"])
        self.assertGreater(lost, 8)

    def test_stop_after_win(self):
        bot = self.make()
        bot.stop_after_win = True
        self.play(bot, "down")                       # a loss: keeps going
        self.assertEqual(bot.halted, "")
        self.play(bot, "up")                         # the win: stops, back at step 1, flag cleared
        self.assertEqual(bot.halted, "after_win")
        self.assertEqual(bot.ladder.step, 1)
        self.assertFalse(bot.stop_after_win)
        bot.on_start()                               # a plain Start, no Reset needed
        self.assertEqual(bot.halted, "")
        self.assertTrue(json.loads(bot.state_path.read_text()).get("stop_after_win") is False)

    def test_stop_after_win_waits_for_the_debt_to_clear(self):
        bot = self.make(sizing="recover", recover_wins=2)
        bot.stop_after_win = True
        self.play(bot, "down")                       # a loss: owes
        self.play(bot, "up")                         # one win pays half: still owed, keeps going
        self.assertEqual(bot.halted, "")
        self.assertTrue(bot.stop_after_win)
        self.assertGreater(bot.ladder.streak_lost, 0)
        self.play(bot, "up")                         # the 2nd win in a row clears it: stops
        self.assertEqual(bot.halted, "after_win")
        self.assertEqual(bot.ladder.streak_lost, 0)
        self.assertFalse(bot.stop_after_win)

    def test_one_bet_per_round(self):
        bot = self.make()
        self.clock.t += 5
        bot.tick()
        slug = bot.bet["slug"]
        self.pm.results[slug] = "up"
        self.clock.t = bot.bet["end"] + 1
        bot.tick()
        self.assertIsNone(bot.bet)
        bot.tick()                         # same round slug is done; the clock is in the next round (fresh)
        self.assertIsNotNone(bot.bet)
        self.assertNotEqual(bot.bet["slug"], slug)

    def test_too_late_waits_for_next_round(self):
        bot = self.make(entry_window_sec=60)
        self.clock.t += 120
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("Too late", bot.message)

    def test_price_above_max_waits(self):
        self.pm.prices["up"] = 0.7
        bot = self.make(max_price=0.6)
        self.clock.t += 5
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("above the max price", bot.message)
        self.pm.prices["up"] = 0.55
        bot.tick()
        self.assertIsNotNone(bot.bet)

    # the old hit, time and move Bet modes: a bot saved with them is converted to conditions that bet the same
    def test_old_hit_mode_buys_first_side_to_reach_hit_price(self):
        self.pm.prices.update(up=0.52, down=0.49)
        bot = self.make(entry_mode="hit", hit_price=0.75, hit_max_price=0.80)
        self.assertEqual((bot.cfg.entry_mode, bot.cfg.conditions()), ("conditions", {"price": "and"}))
        self.clock.t += 5
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("no side at 0.75-0.80", bot.message)
        self.clock.t += 200                         # past the side mode's entry window: the whole round
        self.pm.prices.update(up=0.24, down=0.77)
        bot.tick()
        self.assertIsNotNone(bot.bet, bot.message)
        self.assertEqual(bot.bet["side"], "down")   # side_mode up_only isn't used
        self.assertAlmostEqual(bot.bet["price"], 0.77)
        # recover sizing at 0.77: one win pays the Profit per win after fees
        win = bot.bet["shares"] - bot.bet["cost"]
        self.assertGreaterEqual(win, 2.5 - 0.01)

    def test_old_hit_mode_waits_when_price_jumped_past_cap(self):
        self.pm.prices.update(up=0.90, down=0.11)
        bot = self.make(entry_mode="hit", hit_price=0.75, hit_max_price=0.80)
        self.clock.t += 5
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("UP costs 0.90, above Price to 0.80", bot.message)
        self.pm.prices.update(up=0.79, down=0.22)
        bot.tick()
        self.assertEqual(bot.bet["side"], "up")

    def test_old_time_mode_buys_leader_when_time_left(self):
        self.pm.prices.update(up=0.40, down=0.61)
        bot = self.make(entry_mode="time", time_left_sec=120)
        self.clock.t += 60
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("Waiting until 2m 00s are left", bot.message)
        self.clock.t += 125                          # 185 s in: 115 s left
        bot.tick()
        self.assertEqual(bot.bet["side"], "down")    # the leader; side_mode up_only isn't used
        self.assertAlmostEqual(bot.bet["price"], 0.61)

    def test_old_time_mode_leader_price_limits(self):
        self.pm.prices.update(up=0.55, down=0.46)
        bot = self.make(entry_mode="time", time_left_sec=120, time_min_price=0.60, hit_max_price=0.90)
        self.clock.t += 185
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("no side at 0.60-0.90", bot.message)        # the leader below Leader at least
        self.pm.prices.update(up=0.95, down=0.06)
        bot.tick()
        self.assertIn("UP costs 0.95, above Price to 0.90", bot.message)
        self.pm.prices.update(up=0.70, down=0.31)
        bot.tick()
        self.assertEqual(bot.bet["side"], "up")
        self.clock.t = 1_800_000_300 + 296           # next round, 4 s before its end: too late
        bot.bet, bot.done_round = None, ""
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("Too late", bot.message)

    def move_feed(self, now: float, beat: float):
        class Feed:
            available = True

            def watch(self, coin):
                pass

            def price(self, coin):
                return self.now

            def price_to_beat(self, coin, r, tf):
                return self.beat

            def settle_prices(self, coin, r, tf):     # (now, Price To Beat, exact): the TWAPs in the real feed
                return self.now, self.beat, True

            def twap(self, coin, at=None):
                return None
        feed = Feed()
        feed.now, feed.beat = now, beat
        self.pm.coin_prices = feed
        return feed

    def test_old_move_mode_bets_the_way_the_coin_moved(self):
        feed = self.move_feed(71500.0, 71540.08)     # $40.08 below: not yet
        bot = self.make(entry_mode="move", move_usd=50)
        self.clock.t += 30
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("moved $40.08 down, needs $50.00", bot.message)
        feed.now = 71489.0                           # $51.08 below: bet Down (side_mode up_only is ignored)
        bot.tick()
        self.assertEqual(bot.bet["side"], "down")
        self.assertAlmostEqual(bot.bet["price_to_beat"], 71540.08)

    def test_old_move_mode_respects_pay_at_most(self):
        self.move_feed(71700.0, 71540.0)             # $160 above: Up
        self.pm.prices["up"] = 0.85
        bot = self.make(entry_mode="move", move_usd=50, hit_max_price=0.8)
        self.clock.t += 30
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("UP costs 0.85, above Price to 0.80", bot.message)
        self.pm.prices["up"] = 0.78
        bot.tick()
        self.assertEqual(bot.bet["side"], "up")

    def test_price_below_min_waits(self):
        self.pm.prices["up"] = 0.2
        bot = self.make(min_price=0.3)
        self.clock.t += 5
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertIn("below the min price", bot.message)
        self.pm.prices["up"] = 0.45
        bot.tick()
        self.assertIsNotNone(bot.bet)

    def test_steps_to_survive(self):
        bot = self.make(target_steps=5, budget_usd=300, max_price=0.6)
        self.play(bot, "down")                          # step 1 lost
        base = bot.ladder.base
        self.assertGreater(base, 0)
        self.play(bot, "down")                          # step 2 lost: same base
        self.assertEqual(bot.ladder.base, base)
        self.play(bot, "up")                            # a win: next streak works it out again
        self.assertEqual((bot.ladder.step, bot.ladder.base), (1, 0.0))
        bets = read_trades(bot.cfg.trade_log)
        self.assertAlmostEqual(float(bets[2]["shares"]) - float(bets[2]["cost"]) - float(bets[0]["cost"])
                               - float(bets[1]["cost"]), base, delta=0.05)   # the win earned the worked-out profit

    def test_steps_to_survive_too_few_funds(self):
        bot = self.make(target_steps=12, budget_usd=20, max_price=0.6, on_ladder_end="stop")
        self.clock.t += 5
        bot.tick()
        self.assertIsNone(bot.bet)
        self.assertEqual(bot.halted, "budget")
        self.assertIn("Steps to survive", bot.halt_message)

    def test_state_survives_restart(self):
        bot = self.make()
        self.play(bot, "down")
        self.clock.t += 5
        bot.tick()
        slug = bot.bet["slug"]
        again = self.make()                # a new process: same folder
        self.assertEqual(again.ladder.step, 2)
        self.assertEqual(again.bet["slug"], slug)
        self.pm.results[slug] = "up"
        self.clock.t = again.bet["end"] + 1
        again.tick()
        self.assertEqual(again.ladder.step, 1)
        self.assertGreater(again.ladder.pnl, 0)

    def test_budget_ends_ladder(self):
        bot = self.make(on_ladder_end="stop")                   # 2.69 + 5.56 fit, the 11.53 step 3 doesn't
        bot.client.reset(10.0)                                  # a paper bot's budget is its Paper balance
        self.play(bot, "down")
        self.play(bot, "down")
        self.clock.t += 5
        bot.tick()
        self.assertEqual(bot.halted, "ladder")
        self.assertIsNone(bot.bet)
        with self.assertRaises(ValueError):
            bot.on_start()
        ev = read_events(bot.cfg.folder)
        self.assertEqual([e["kind"] for e in ev], ["ladder_end"])          # logged in History once
        self.assertIn("The bot stopped", ev[0]["text"])
        bot.reset()
        bot.on_start()
        self.assertEqual(bot.ladder.step, 1)

    def test_reset_settles_ended_bet_while_stopped(self):
        bot = self.make()
        self.clock.t += 5
        bot.tick()
        slug = bot.bet["slug"]
        with self.assertRaises(ValueError):          # round still running
            bot.reset()
        self.clock.t = bot.bet["end"] + 1
        with self.assertRaises(ValueError):          # ended, no result yet
            bot.reset()
        self.pm.results[slug] = "up"
        bot.reset()                                  # result in: settled, then reset
        self.assertIsNone(bot.bet)
        self.assertEqual(bot.ladder.step, 1)
        self.assertEqual(bot.ladder.pnl, 0)
        self.assertEqual(len(read_trades(bot.cfg.trade_log)), 1)

    def test_ladder_end_reset_mode(self):
        bot = self.make(max_steps=2, on_ladder_end="reset")
        self.play(bot, "down")
        self.play(bot, "down")
        self.assertEqual(bot.ladder.step, 1)
        self.assertFalse(bot.halted)
        self.assertLess(bot.ladder.pnl, 0)
        ev = read_events(bot.cfg.folder)
        self.assertEqual([e["kind"] for e in ev], ["ladder_end"])
        self.assertIn("Reset by itself", ev[0]["text"])

    def test_held_time_and_ladder_ends(self):
        bot = self.make(max_steps=2, on_ladder_end="reset")
        self.assertEqual((bot.ladder.since, bot.ladder.ends), (0.0, 0))
        start = self.clock.t
        bot.on_start()                                # held time counts from the first Start
        self.assertEqual(bot.ladder.since, start)
        self.play(bot, "down")
        self.play(bot, "down")                        # 2 losses = Max losses in a row: ends by itself
        self.assertEqual(bot.ladder.ends, 1)
        bot.on_start()                                # a later Start keeps the held time
        self.assertEqual(bot.ladder.since, start)
        bot.reset(keep_counts=True)                   # Reset only ladder keeps both
        self.assertEqual((bot.ladder.since, bot.ladder.ends), (start, 1))
        again = Bot(bot.cfg, bot.client, self.pm, clock=self.clock)   # kept in the state file
        self.assertEqual((again.ladder.since, again.ladder.ends), (start, 1))
        bot.reset()                                   # a full Reset starts both again
        self.assertEqual((bot.ladder.since, bot.ladder.ends), (0.0, 0))
        self.clock.t += 600
        bot.on_start()
        self.assertEqual(bot.ladder.since, self.clock.t)

    def test_idle_stop(self):
        bot = self.make(idle_stop_hours=24)
        bot.on_start()
        self.clock.t += 23 * 3600
        self.assertFalse(bot._idle_stop())
        self.play(bot, "up")                          # a bet: the 24 h count again from it
        self.clock.t += 23 * 3600
        self.assertFalse(bot._idle_stop())
        self.clock.t += 2 * 3600
        self.assertTrue(bot._idle_stop())
        self.assertEqual(bot.halted, "idle")
        again = Bot(bot.cfg, bot.client, self.pm, clock=self.clock)
        again.on_start(resumed=True)                  # an app restart doesn't restart the count...
        self.assertTrue(again._idle_stop())
        again.on_start()                              # ...pressing Start does
        self.assertFalse(again._idle_stop())
        off = self.make(idle_stop_hours=0)
        off.on_start()
        self.clock.t += 100 * 3600
        self.assertFalse(off._idle_stop())

    def test_longest_ladder(self):
        bot = self.make(recover_wins=2)
        for r in ("down", "down", "up", "down", "up", "up"):   # L L W L W W: one cycle of 6 bets, cleared
            self.play(bot, r)
        self.assertEqual((bot.ladder.longest, bot.ladder.cyc_bets), (6, 0))
        self.play(bot, "up")                          # a win with nothing owed: no cycle
        self.play(bot, "down")
        self.play(bot, "up")
        self.assertEqual((bot.ladder.longest, bot.ladder.cyc_bets), (6, 2))   # 2 bets in, half still owed
        bot.reset(keep_counts=True)                   # an ended ladder: that cycle doesn't count
        self.assertEqual((bot.ladder.longest, bot.ladder.cyc_bets), (6, 0))
        bot.reset()
        self.assertEqual(bot.ladder.longest, 0)

    def test_held_time_backfilled_from_files(self):
        bot = self.make(max_steps=2, on_ladder_end="reset")
        self.play(bot, "down")
        self.play(bot, "down")                        # a ladder end in History
        first = read_trades(bot.cfg.trade_log)[0]["placed"]
        state = json.loads(bot.cfg.state_file.read_text())
        for k in ("since", "ends", "longest", "cyc_bets"):
            del state["ladder"][k]                    # as saved before v1.4.25
        bot.cfg.state_file.write_text(json.dumps(state))
        ev = bot.cfg.folder / "events.jsonl"         # events carry the wall clock's time: put them after the first bet
        ev.write_text("".join(json.dumps({**e, "time": read_trades(bot.cfg.trade_log)[-1]["time"]}) + "\n"
                              for e in read_events(bot.cfg.folder)))
        old = Bot(bot.cfg, bot.client, self.pm, clock=self.clock)
        self.assertEqual(old.ladder.since, jst_unix(first))
        self.assertEqual(old.ladder.ends, 1)
        self.assertEqual((old.ladder.longest, old.ladder.cyc_bets), (0, 0))   # the cycle ended, never cleared

    def test_steps_to_survive_is_side_mode_only(self):
        bot = self.make(entry_mode="hit", hit_price=0.75, target_steps=5, on_ladder_end="stop")
        self.assertEqual((bot.cfg.target_steps, bot.cfg.survive_steps), (5, 0))     # kept, but not used
        self.pm.prices["up"] = 0.80                                                    # reaches the Hit price
        self.clock.t += 5
        bot.tick()
        self.assertFalse(bot.halted)
        self.assertAlmostEqual(bot.bet["shares"] - bot.bet["cost"], 2.5, delta=0.1)   # Profit per win as set
        self.assertEqual(self.make(target_steps=5).cfg.survive_steps, 5)              # side mode: used

    def test_reset_mode_waits_at_step1_when_short(self):
        bot = self.make(on_ladder_end="reset")                   # the step 1 bet costs 2.69
        bot.client.reset(2.0)
        self.clock.t += 5
        bot.tick()
        self.assertFalse(bot.halted)
        self.assertIsNone(bot.bet)
        self.assertEqual(bot.phase, "waiting")
        self.assertIn("Waiting for a round where the step 1 bet fits", bot.message)
        self.assertEqual(read_events(bot.cfg.folder), [])                 # not a ladder end
        bot.client.reset(10.0)                                            # it fits now: bets
        bot.tick()
        self.assertIsNotNone(bot.bet)

    def test_reset_mode_start_works_after_an_old_step1_stop(self):
        bot = self.make(on_ladder_end="reset")
        bot.halted, bot.halt_message = "ladder", "Ladder ended at step 1: the step 1 bet costs $764.29 ..."
        bot.on_start()                                                    # no Reset needed
        self.assertFalse(bot.halted)

    def test_until_earn_stops(self):
        bot = self.make(stop_profit_usd=4)
        bot.on_start()
        self.play(bot, "up")
        self.assertFalse(bot.halted)
        self.play(bot, "up")
        self.assertEqual(bot.halted, "target")
        with self.assertRaises(ValueError):
            bot.on_start()                 # counted since Reset: Start again would stop at once
        bot.cfg.stop_profit_usd = 10       # a higher target: Start is allowed, the profit so far counts
        bot.on_start()
        self.assertAlmostEqual(bot.until_earn_left(), 10 - bot.ladder.pnl)
        bot.reset()
        self.assertEqual(bot.until_earn_left(), 10)

    def test_recover_over_two_wins(self):
        bot = self.make(recover_wins=2)
        self.play(bot, "down")
        self.play(bot, "down")
        lost = bot.ladder.streak_lost
        self.play(bot, "up")                                  # half back: still owed, back at step 1
        self.assertEqual(bot.ladder.step, 1)
        self.assertAlmostEqual(bot.ladder.streak_lost, lost / 2, places=2)  # shares round up a cent: a hair more back
        self.assertEqual(bot.ladder.wins_left, 1)
        self.assertLess(bot.ladder.pnl, 0)
        self.play(bot, "up")                                  # the second win clears it, both wins' profit kept
        self.assertEqual(bot.ladder.streak_lost, 0)
        self.assertGreater(bot.ladder.pnl, 2 * 2.5 - 0.2)

    def test_short_win_keeps_the_shortfall_owed(self):
        from poly_bot.strategy import Ladder
        lad = Ladder()
        lad.record("up", False, -75.45, 2, 2.5)
        lad.record("up", False, -155.03, 2, 2.5)        # owes 230.48; each of 2 wins should pay 115.24 + 2.5
        lad.record("up", True, 65.17, 2, 2.5)           # slippage: the win earned 65.17, not 117.74
        self.assertAlmostEqual(lad.streak_lost, 230.48 - 62.67, places=6)   # the 1st of 2 carries its shortfall
        self.assertEqual(lad.wins_left, 1)
        lad.record("up", True, 123.07, 2, 2.5)          # the 2nd win in a row ends the cycle (owner's rule, v1.4.11):
        self.assertEqual((lad.streak_lost, lad.wins_left), (0, 0))   # the 47.24 still short is forgiven
        self.assertAlmostEqual(lad.forgiven, 167.81 - 120.57, places=6)

    def test_until_earn_counts_since_reset_not_start(self):
        bot = self.make(stop_profit_usd=4)
        bot.on_start()
        self.play(bot, "up")
        bot.on_start()                     # Stop/Start (or an app restart) doesn't restart the count
        self.play(bot, "up")
        self.assertEqual(bot.halted, "target")

    def test_run_loop_stops(self):
        bot = self.make(poll_interval_sec=0.5)
        stop = threading.Event()
        t = threading.Thread(target=bot.run, args=(stop,))
        t.start()
        stop.set()
        t.join(5)
        self.assertFalse(t.is_alive())

    def test_follow_last(self):
        bot = self.make(side_mode="follow_last")
        self.pm.results["btc-updown-5m-1799999700"] = "down"     # the round before
        self.clock.t += 5
        bot.tick()
        self.assertEqual(bot.bet["side"], "down")

    def test_paper_balance_too_small(self):
        bot = self.make(on_ladder_end="stop")
        bot.client.reset(1.0)
        self.clock.t += 5
        bot.tick()
        self.assertEqual(bot.halted, "ladder")

    def test_state_file_is_json(self):
        bot = self.make()
        self.play(bot, "down")
        d = json.loads(bot.cfg.state_file.read_text())
        self.assertEqual(d["ladder"]["step"], 2)


def bot_round_end(slug: str) -> float:
    return float(slug.rsplit("-", 1)[1]) + 300


if __name__ == "__main__":
    unittest.main()


class TradeLogDetailsTest(unittest.TestCase):
    def test_new_columns_and_upgrade(self):
        import csv
        from poly_bot.trades import COLUMNS, append_trade
        with tempfile.TemporaryDirectory() as d:
            clock = Clock(1_800_000_000.0)
            pm = FakePM(clock)
            pm.depth = 3                          # thin book: 3 shares at 0.50, the rest at 0.51
            cfg = BotConfig(Path(d), side_mode="up_only", base_profit_usd=2.5)
            old = cfg.trade_log                    # an older log without the new columns
            old.write_text("time,round,title,side,step,shares,price,cost,fee,result,payout,pnl,total_pnl,balance\n"
                           "2026-11-09 22:53:33,r,T,up,1,5,0.5,2.6,0.1,up,5,2.4,2.4,1002.4\n")
            bot = Bot(cfg, PaperClient(cfg.paper_file, 1000, pm), pm, clock=clock)
            clock.t += 5
            bot.tick()
            self.assertEqual(bot.bet["best_price"], 0.5)
            pm.results[bot.bet["slug"]] = "up"
            clock.t = bot.bet["end"] + 70
            bot.tick()
            with open(old, newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(list(rows[0].keys()), COLUMNS)
            self.assertEqual(rows[0]["held_sec"], "")                # old row kept, new columns empty
            new = rows[1]
            self.assertEqual(int(new["held_sec"]), 365)              # 5 s in, round end + 70 s
            self.assertGreater(float(new["slippage"]), 0)            # walked from 0.50 into 0.51
            self.assertEqual(float(new["best_price"]), 0.5)
