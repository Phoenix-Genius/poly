import unittest

from poly_bot.stats import stats_detail


def bet(no_min, side, result, step=1, price=0.5, cost=5.0, pnl=None):
    t = f"2026-11-20 10:{no_min:02d}:00"
    return {"side": side, "result": result, "step": step, "price": price, "cost": cost,
            "pnl": pnl if pnl is not None else (5.0 if side == result else -cost),
            "placed": t, "time": t, "missed": "", "bet_left": 200, "round": ""}


class StatsDetail(unittest.TestCase):
    def test_streaks_and_cycles(self):
        # W L L W W(clears, recover 2) L W W
        rows = [bet(1, "up", "up"), bet(2, "up", "down"), bet(3, "up", "down", 2), bet(4, "up", "up", 3),
                bet(5, "up", "up", 3), bet(6, "up", "down"), bet(7, "up", "up", 2), bet(8, "up", "up", 2)]
        d = stats_detail(rows, [], 0, 2, 300, now=0)
        self.assertEqual(d["wl"]["since"], {"bets": 8, "wins": 5})
        self.assertEqual(d["wl"]["loss_best"]["len"], 2)
        self.assertEqual((d["wl"]["loss_best"]["from"], d["wl"]["loss_best"]["to"]), (2, 3))
        self.assertEqual(d["ladder"]["lens"], [{"len": 3, "count": 1}, {"len": 4, "count": 1}])
        self.assertEqual((d["ladder"]["top"][0]["from"], d["ladder"]["top"][0]["to"]), (2, 5))
        self.assertIsNone(d["ladder"]["open"])

    def test_ladder_end_cuts_a_cycle_and_recover_changes(self):
        rows = [bet(1, "up", "down"), bet(2, "up", "down", 2), bet(4, "up", "down"), bet(5, "up", "up", 2)]
        events = [{"time": "2026-11-20 10:03:00", "kind": "ladder_end", "text": "Ladder ended"},
                  {"time": "2026-11-20 10:03:30", "kind": "settings", "text": "Settings: Recover over (wins) 2 → 1"}]
        d = stats_detail(rows, events, 0, 1, 300, now=0)
        self.assertEqual(d["ends"]["count"], 1)
        self.assertEqual(d["ends"]["list"][0]["cycle"]["to"], 2)
        self.assertEqual(d["ladder"]["cycles"], 1)          # #3-#4: one win clears it after the change
        self.assertEqual(d["ladder"]["top"][0]["bets"], 2)


if __name__ == "__main__":
    unittest.main()
