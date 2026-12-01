"""The bot: one loop per bot that bets on one coin's Up or Down rounds with a martingale ladder.

Each tick (every poll_interval_sec) does one of:
- **holding**: a bet is open. Wait until its round ends, then for its result, pay it out, and move the ladder: a
  win goes back to step 1, a loss goes one step up. Result = official waits for Polymarket's (2.5-3.5 min after the
  end). Result = fast takes it ~10-30 s after the end once the bot's own 60 s TWAP (what Polymarket settles on)
  ended at least FAST_MARGIN of the price away from the Price To Beat and the market agrees (the winner at
  FAST_MARKET+); the bet is kept in `pending` until Polymarket's official result confirms it, and corrected (ladder,
  balance, History) in the rare case it doesn't.
- **waiting**: no bet. When a round is running and every condition that is on (Move, Price, Time left) is true for
  a side (side mode: the side the Side mode picked; conditions mode: the leader of the sides that pass), size the
  bet for the current step at the side's best ask, and buy it (never above Price to). One bet per round.

The ladder and the open bet are saved after every change (state-<network>.json), so a restart picks up where it was,
including a bet whose round finished while the bot was off.
"""
from __future__ import annotations

import json
import logging
import random
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Optional

from .config import UNLIMITED, BotConfig, write_json
from .markets import MarketError, Polymarket
from .strategy import (ROUND_SECONDS, EntryTracker, Ladder, buy_cap, choose_side, conditions_text, cost_of, entry_span, leader_of,
                       price_entry, price_range, side_blocked, sides_allowed, shares_for_book, sell_reason, sells,
                       walk_bids, streak_sizing, walk_asks)
from .trades import append_trade, fix_trade
from .trend import Results

TREND_MODES = ("trend_random", "trend_follow")

SETTLE_CHECK_SEC = 10          # how often to ask whether an ended round has resolved
SLOW_RESULT_SEC = 15 * 60      # warn when a result takes longer than this
# Result = fast. Our TWAP was within $5.30 of the official one on every round checked (median $0.02, 2026-11-16) and
# called the wrong side only when the round ended within ~$1, so a fast result needs the end at least FAST_MARGIN of
# the price from the beat (BTC ~$64k: ~$5) and the market's agreement; anything closer waits for the official result.
FAST_MARGIN = 0.00008
FAST_MARKET = 0.97             # the winner's outcome price on Gamma the market must show
FAST_CHECK_SEC = 3            # each check asks Gamma once (the CLOB's book is gone once the round ends: 404)
# The market check uses the bet token's live midpoint from the round's last seconds (read while holding; the order book
# is gone once the round ends). Gamma's outcome price is only the fallback (e.g. right after a restart): after the end
# it is a cached value that can stay stale for minutes (2026-11-16: Up 0.265 for 30+ s on a round that ended +$70).
LAST_MID_SEC = 15


class Bot:
    def __init__(self, cfg: BotConfig, client, pm: Polymarket, log: Optional[logging.Logger] = None,
                 clock: Callable[[], float] = time.time, rng: Optional[random.Random] = None):
        self.cfg, self.client, self.pm, self.clock = cfg, client, pm, clock
        self.log = log or logging.getLogger("bot")
        self.rng = rng or random.Random()
        self._picked: dict = {}        # side mode random / trend_random: {round slug: the side picked for it}
        self._entries = EntryTracker()  # Price entry without the shared feed (tests, a market without .volumes)
        self.ladder = Ladder()
        self.bet: Optional[dict] = None
        self.pending: dict = {}        # fast results waiting for Polymarket's official one: slug -> what was assumed
        self._next_confirm = 0.0
        self.done_round = ""           # the round already bet on (one bet per round)
        self.halted = ""               # why the bot stopped by itself: "ladder" (needs Reset), "target", "after_win"
        self.stop_after_win = False    # Stop after a win: stop at the next win that leaves nothing owed
        self.active_at = 0.0           # the last bet placed or Start pressed (unix): "Stop if no bet for" counts from it
        self.halt_message = ""
        self.phase, self.message = "idle", ""
        self.live: dict = {}           # the open bet's live price, for the page
        self._next_settle_check = 0.0
        self._said = ""                # last waiting message logged (so it's logged once, not every tick)
        self._slow_warned = False
        self.trend_now: Optional[dict] = None   # the last Trend share looked up: {"up": 0.47, "rounds": 5600}
        self.load()

    def _trend_share(self) -> Optional[float]:
        """How often Up won in the Trend window (0.47 = 47%), None while fewer than 20 rounds are known."""
        results = getattr(self.pm, "trend_results", None)
        if results is None:                    # one store per Polymarket, shared by every bot using it
            results = self.pm.trend_results = Results(self.pm.series_id, clock=self.clock)
        try:
            up, n = results.up_share(self.cfg.coin, self.cfg.timeframe, self.cfg.trend_window)
        except Exception as e:  # noqa: BLE001 - the side falls back to a fair coin / the First side
            self.log.warning("Trend unknown: %s", e)
            return None
        now = {"up": None if up is None else round(up, 4), "rounds": n}
        changed, self.trend_now = now != self.trend_now, now
        if up is not None and changed:         # once per new round counted, not every check
            self.log.info("Trend %s: Up won %.1f%% of %d rounds", self.cfg.trend_window, up * 100, n)
        return up

    # --- state -------------------------------------------------------------------------------------------
    @property
    def state_path(self) -> Path:
        return self.cfg.state_file

    def load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            d = json.loads(self.state_path.read_text())
        except ValueError:
            self.log.warning("state file unreadable, starting a fresh ladder")
            return
        self.ladder = Ladder.from_dict(d.get("ladder") or {})
        if "longest" not in (d.get("ladder") or {}):     # saved before v1.4.25: work these out from the files
            held = self._held_from_files()
            if "since" not in (d.get("ladder") or {}):
                self.ladder.since, self.ladder.ends = held[0], held[1]
            self.ladder.longest, self.ladder.cyc_bets = held[2], held[3]
        if "run_secs" not in (d.get("ladder") or {}) and self.ladder.since:   # saved before running time was kept: from bot.log
            self._runs_from_log()
        self.bet = d.get("bet")
        self.pending = d.get("pending") or {}
        self.done_round = d.get("done_round", "")
        self.halted = d.get("halted", "")
        self.halt_message = d.get("halt_message", "")
        self.stop_after_win = bool(d.get("stop_after_win"))
        self.active_at = float(d.get("active_at") or 0.0) or self._last_bet_at()

    def _held_from_files(self) -> tuple[float, int, int, int]:
        """(since, ladder ends, longest cycle, open cycle's bets) for a state saved before they were kept: since =
        the last Reset (Reset paper too on paper), else the first bet in this network's History; ends = the ladder
        ends logged after it; the cycles counted from History's bets since then like its *N marks (Recover over N:
        the N-th win in a row since the last loss ends a cycle; a ladder end closes one without counting it)."""
        from .charts import jst_unix
        from .trades import read_events, read_trades
        try:
            events = read_events(self.cfg.folder)
            resets = [e["time"] for e in events if (e.get("kind") == "reset" and str(e.get("text", "")).startswith("Reset:"))
                      or (e.get("kind") == "paper_reset" and self.cfg.network == "paper")]
            first = next((t.get("placed") or t.get("time") for t in read_trades(self.cfg.trade_log)[:1]), "")
            start = resets[-1] if resets else first
            ends_at = [e["time"] for e in events if e.get("kind") == "ladder_end" and e.get("time", "") > (start or "")]
            n, longest, bets, left, k = max(1, int(self.cfg.recover_wins or 1)), 0, 0, 0, 0
            for t in read_trades(self.cfg.trade_log):
                if (t.get("placed") or t.get("time", "")) < (start or "") or t.get("result") not in ("up", "down"):
                    continue
                while k < len(ends_at) and ends_at[k] < t.get("time", ""):    # a ladder end before this bet settled
                    bets, left, k = 0, 0, k + 1
                if t.get("side") != t.get("result"):
                    bets, left = bets + 1, 0
                elif bets:
                    bets += 1
                    left = (left or n) - 1
                    if left <= 0:
                        longest, bets, left = max(longest, bets), 0, 0
            if k < len(ends_at):                      # a ladder end after the last bet closed its cycle
                bets = 0
            return float(jst_unix(start) or 0.0) if start else 0.0, len(ends_at), longest, bets
        except (OSError, ValueError, KeyError):
            return 0.0, 0, 0, 0

    def _runs_from_log(self) -> None:
        """Held / Bet in for a state saved before they counted only running time: the bot's runs since the last
        Reset from bot.log ("Started: ..." to the next "Stopped", JST). A run with no "Stopped" (the app was killed)
        ends at its last line before the next start."""
        from .charts import jst_unix
        lad, length = self.ladder, ROUND_SECONDS.get(self.cfg.timeframe, 300)
        try:
            lines = (self.cfg.folder / "bot.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        runs, start, last = [], None, None
        for line in lines:
            at = jst_unix(line[:19])
            if at is None:
                continue
            parts = line[20:].split(None, 1)
            msg = parts[1] if len(parts) > 1 else ""
            if msg.startswith("Started:"):
                if start is not None:
                    runs.append((start, last))
                start = at
            elif msg.startswith("Stopped") and start is not None:
                runs.append((start, at))
                start = None
            if start is not None:
                last = at
        if start is not None:
            runs.append((start, last))
        for a, b in runs:
            if b > lad.since:                     # only the time since the last Reset
                lad.run_from = max(a, lad.since)
                lad.run_stop(b, length)
        lad.run_from = 0.0

    def _last_bet_at(self) -> float:
        """When the newest bet in History was placed (unix), 0 for none: active_at for a state saved before it was kept."""
        from .charts import jst_unix
        from .trades import read_trades
        try:
            rows = read_trades(self.cfg.trade_log)
            return float(jst_unix(rows[-1].get("placed") or rows[-1].get("time", "")) or 0.0) if rows else 0.0
        except (OSError, ValueError, KeyError):
            return 0.0

    def save(self) -> None:
        write_json(self.state_path, {"ladder": self.ladder.to_dict(), "bet": self.bet, "done_round": self.done_round,
                                     "pending": self.pending, "halted": self.halted, "halt_message": self.halt_message,
                                     "stop_after_win": self.stop_after_win, "active_at": self.active_at})

    def reset(self, keep_counts: bool = False) -> None:
        """A fresh ladder at step 1 with zero profit; keep_counts ("Reset only ladder") keeps Profit since Reset and
        the win/loss counts, accepting the streak's loss. An open bet whose round has a result is settled first (a
        stopped bot doesn't settle by itself); one still running (or without a result yet) refuses the Reset."""
        if self.bet:
            self.settle_ended()
        if self.bet:
            raise ValueError("A bet is open. Wait until its round is paid out, then Reset.")
        if keep_counts:
            self.ladder.restart()
        else:
            self.ladder = Ladder()                   # held time starts again with the next Start
        self.done_round, self.halted, self.halt_message = "", "", ""
        self.stop_after_win = False
        self.save()
        self.log.info("Reset: fresh ladder at step 1%s", " (profit and counts kept)" if keep_counts else "")

    def on_start(self, resumed: bool = False) -> None:
        if self.halted == "ladder" and not self.waits_at_step1():
            raise ValueError(f"{self.halt_message} Press Reset to start a new ladder.")
        if self.target_reached():
            raise ValueError(f"Already earned ${self.ladder.pnl:.2f} since Reset, the Until earn target of "
                             f"${self.cfg.stop_profit_usd:.2f}. Press Reset to start counting again, or raise "
                             f"Until earn.")
        self.halted, self.halt_message, self.stop_after_win = "", "", False
        if not resumed or not self.active_at:        # Start pressed: "Stop if no bet for" counts again from now
            self.active_at = self.clock()
        if not self.ladder.since:                     # the first Start after a Reset: held time counts from now
            self.ladder.since = self.clock()
        if self.ladder.run_from and not resumed:      # the last run never ended cleanly: up to the last save
            try:
                end = self.state_path.stat().st_mtime
            except OSError:
                end = self.ladder.run_from
            self.ladder.run_stop(max(end, self.ladder.run_from), ROUND_SECONDS.get(self.cfg.timeframe, 300))
        self.ladder.run_start(self.clock())           # Held / Bet in count while it runs (a resume keeps the run)
        self.save()

    def waits_at_step1(self) -> bool:
        """When the ladder ends = reset and the bot is at step 1: a bet it can't pay is skipped (it waits for a round
        where the bet fits) instead of stopping, as there is no streak to give up."""
        return self.cfg.on_ladder_end == "reset" and self.ladder.step == 1

    # --- numbers -----------------------------------------------------------------------------------------
    def budget_left(self) -> float:
        """What the next bet may cost: the budget plus profit since Reset (capped by the balance)."""
        if self.cfg.paper_unlimited:
            return UNLIMITED
        bal = self.client.balance()
        if self.cfg.budget > 0:
            return max(0.0, min(bal, self.cfg.budget + self.ladder.pnl))
        return bal

    def bet_value(self) -> float:
        """What the open bet is worth now: its shares at the side's price now (5 s old at most while holding; its
        buy price until the first check)."""
        if not self.bet:
            return 0.0
        mid = self.live.get("mid")
        return self.bet["shares"] * float(mid if mid is not None else self.bet["price"])

    def own_balance(self, wallet: Optional[float] = None) -> Optional[float]:
        """The bot's balance as shown: with a Budget, its own money (Budget + profit since Reset, with the open bet
        at what it's worth now, so it moves with the price), so several bots on one account each show only theirs;
        without one, the account's cash plus this bot's open bet at what it's worth now (the cash already paid for it)."""
        if self.cfg.paper_unlimited:
            return UNLIMITED
        if self.cfg.budget > 0:
            open_now = self.bet_value() - self.bet["cost"] if self.bet else 0.0
            return max(0.0, self.cfg.budget + self.ladder.pnl + open_now)
        return (self.client.balance() if wallet is None else wallet) + self.bet_value()

    def sizing(self):
        """The sizing for the next bet (see strategy.streak_sizing); remembers a new streak's Steps-to-survive bet."""
        cfg, lad = self.cfg, self.ladder
        sizing, base = streak_sizing(cfg, lad.step, lad.base, self.budget_left(), lad.streak_lost > 0)
        if sizing is not None and cfg.survive_steps and base != lad.base:
            lad.base = base
            self.log.info("Steps to survive %d: %s $%.2f for this streak (budget left $%.2f, at price %.2f)",
                          cfg.survive_steps, "Profit per win" if cfg.sizing == "recover" else "Starting bet",
                          base, self.budget_left(), buy_cap(cfg))
        return sizing

    def target_reached(self) -> bool:
        """Until earn counts the profit since Reset (ladder.pnl), so a restart or Stop/Start doesn't move it."""
        return self.cfg.stop_profit_usd > 0 and self.ladder.pnl >= self.cfg.stop_profit_usd - 1e-9

    def until_earn_left(self) -> float:
        return max(0.0, self.cfg.stop_profit_usd - self.ladder.pnl) if self.cfg.stop_profit_usd > 0 else 0.0

    # --- loop --------------------------------------------------------------------------------------------
    def run(self, stop: threading.Event) -> None:
        self.log.info("Started: %s %s rounds, %s sizing, %s, step %d", self.cfg.coin, self.cfg.timeframe,
                      self.cfg.sizing, f"conditions: {conditions_text(self.cfg)} (pays at most {buy_cap(self.cfg):.2f})"
                      if self.cfg.conditions_mode else f"side {self.cfg.side_mode}" + (
                          f" when {conditions_text(self.cfg)}" if self.cfg.conditions() else ""), self.ladder.step)
        while not stop.is_set() and not self.halted:
            try:
                self.tick()
            except MarketError as e:
                self._wait(f"Polymarket not reachable, retrying: {e}", key="net", level=logging.WARNING)
            except ValueError as e:      # a plain-words problem (e.g. a live order refused); shown and retried
                self._wait(f"{e} Retrying.", key=f"err:{e}", level=logging.WARNING)
            except Exception:  # noqa: BLE001 - keep the bot alive; the log has the details
                self.log.exception("Unexpected error; retrying")
            stop.wait(self.cfg.poll_interval_sec)
        self.phase = "halted" if self.halted else "idle"
        self.ladder.run_stop(self.clock(), ROUND_SECONDS.get(self.cfg.timeframe, 300))   # stopped time isn't held
        self.save()
        self.log.info("Stopped%s", f": {self.halt_message}" if self.halted else "")

    def tick(self) -> None:
        if self.halted:
            return
        if hasattr(self.client, "housekeeping"):
            self.client.housekeeping()        # live: retry claims of won rounds
        if self.pending:
            self._confirm_pending()
        if self.bet:
            self._hold()
        elif not self._idle_stop():
            self._enter()

    def _idle_stop(self) -> bool:
        """Stop if no bet for: no bet placed for that many hours since the last bet or Start -> halt "idle"."""
        hours = float(getattr(self.cfg, "idle_stop_hours", 0) or 0)
        if hours <= 0 or self.pending or not self.active_at or self.clock() - self.active_at < hours * 3600:
            return False
        self._halt("idle", f"No bet for {fmt_secs(self.clock() - self.active_at)} (Stop if no bet for {hours:g} h): "
                           f"stopped by itself. Press Start to try again.")
        return True

    def _wait(self, message: str, key: str = "", level: int = logging.INFO) -> None:
        """Show `message` on the page; log it once per `key` (e.g. once per round), not every tick."""
        self.phase, self.message = "waiting", message
        key = key or message
        if key != self._said:
            self._said = key
            self.log.log(level, message)

    def _halt(self, kind: str, message: str) -> None:
        self.halted, self.halt_message = kind, message
        self.phase, self.message = "halted", message
        self.save()
        self.log.warning(message)

    def _ladder_end(self, why: str, key: str = "") -> None:
        """The next bet can't be paid: stop, or (When the ladder ends = reset) accept the loss and go back to step 1.
        Either way it's logged in History. At step 1 with reset there's nothing to give up: wait for a round where
        the bet fits (the price, so the cost, changes from round to round)."""
        if self.waits_at_step1():
            return self._wait(f"Can't pay this round: {why} Waiting for a round where the step 1 bet fits "
                              f"(When the ladder ends = reset).", key=key or f"short:{why}", level=logging.WARNING)
        if self.cfg.on_ladder_end == "reset" and self.ladder.step > 1:
            self.log.warning("%s Ladder end: accepting the streak's loss of $%.2f and starting again at step 1.",
                             why, self.ladder.streak_lost)
            self._event("ladder_end", f"Ladder ended at step {self.ladder.step}: {why} Reset by itself: the streak's "
                                      f"${self.ladder.streak_lost:,.2f} loss is accepted, back to step 1.")
            self.ladder.restart()
            self.ladder.ends += 1
            self.save()
            return
        if self.halted != "ladder":
            self.ladder.ends += 1
            self._event("ladder_end", f"Ladder ended at step {self.ladder.step}: {why} The bot stopped "
                                      f"(streak lost ${self.ladder.streak_lost:,.2f}); press Reset.")
        self._halt("ladder", f"Ladder ended at step {self.ladder.step}: {why}")

    def _event(self, kind: str, text: str) -> None:
        from .trades import append_event
        try:
            append_event(self.cfg.folder, kind, text)
        except OSError as e:
            self.log.warning("Couldn't log %s in History: %s", kind, e)

    # --- holding -----------------------------------------------------------------------------------------
    def _hold(self) -> None:
        bet, now = self.bet, self.clock()
        if now < bet["end"]:
            self.phase = "holding"
            self.message = f"Bet {bet['side'].upper()} on {bet['title']}"
            if now >= self.live.get("next", 0):
                mid = self.pm.midpoint(bet["token"])
                # every 2 s in the last LAST_MID_SEC: the last live price before the end is Result = fast's market check
                gap = 2 if bet["end"] - now <= LAST_MID_SEC else 5
                self.live = {**self.live, "mid": mid, "next": now + gap}
                if mid is not None:
                    self.live["mid_at"] = now
            pf = getattr(self.pm, "coin_prices", None)
            if pf is not None and pf.available and bet.get("price_to_beat"):   # the coin vs the beat (60 s TWAP)
                twap = pf.twap(self.cfg.coin) if hasattr(pf, "twap") else None
                self.live["coin_price"] = twap if twap is not None else pf.price(self.cfg.coin)
            feed = getattr(self.pm, "volumes", None)
            v = feed.volume(bet["slug"]) if feed else None
            if v:                                          # real time, from Polymarket's trade stream
                self.live["volume"] = v
            elif now >= self.live.get("next_volume", 0):   # no stream: Gamma's number (lags), every 15 s
                self.live["next_volume"] = now + 15
                try:
                    self.live["volume"] = {"usd": self.pm.round(bet["slug"]).volume, "partial": True, "lagging": True}
                except Exception:  # noqa: BLE001 - only shown on the page
                    pass
            if sells(self.cfg) and hasattr(self.client, "sell"):
                self._check_sell(bet, now)
            return
        self.phase, self.message = "settling", "Round ended, waiting for Polymarket's result"
        if getattr(self.cfg, "result_wait", "official") == "fast":
            fast = self._fast_result(bet, now)
            if fast:
                return self._settle(fast, fast=True)
        if now < self._next_settle_check:
            return
        self._next_settle_check = now + SETTLE_CHECK_SEC
        r = self.pm.round(bet["slug"])
        if not r.result:
            if now - bet["end"] > SLOW_RESULT_SEC and not self._slow_warned:
                self._slow_warned = True
                self.log.warning("The result of %s is taking long (%d min); still waiting", bet["slug"],
                                 (now - bet["end"]) // 60)
            return
        self._settle(r.result)

    def _fast_result(self, bet: dict, now: float) -> Optional[str]:
        """Result = fast: "up"/"down" once the bot's own TWAP at the round's end is clearly on one side of its TWAP
        Price To Beat and the market agrees; None to keep waiting (too close, the feed missed that minute, ...)."""
        if now < self.live.get("next_fast", 0):
            return None
        self.live["next_fast"] = now + FAST_CHECK_SEC
        pf = getattr(self.pm, "coin_prices", None)
        if pf is None or not getattr(pf, "available", False) or not hasattr(pf, "twap"):
            return None
        from .prices import TWAP_TO
        coin = self.cfg.coin
        try:
            if pf.last_second(coin) < bet["end"] - TWAP_TO:      # the end's TWAP minute isn't all in yet
                return None
            end = pf.twap(coin, bet["end"])
            beat = pf.twap_to_beat(coin, SimpleNamespace(slug=bet["slug"], start=bet["start"]))
        except Exception:  # noqa: BLE001 - the official result comes anyway
            return None
        if end is None or beat is None:
            return None
        diff = end - beat
        if abs(diff) < FAST_MARGIN * beat:
            self.message = (f"Round ended {'+' if diff >= 0 else '-'}${abs(diff):,.2f} from the Price To Beat: too "
                            f"close for a fast result, waiting for Polymarket's")
            return None
        side = "up" if diff > 0 else "down"
        up = None
        mid, mid_at = self.live.get("mid"), self.live.get("mid_at", 0)
        if mid is not None and mid_at >= bet["end"] - LAST_MID_SEC:   # the live market in the round's last seconds
            up = mid if bet["side"] == "up" else 1 - mid
        if up is None or (up if side == "up" else 1 - up) < FAST_MARKET:
            try:
                r = self.pm.round(bet["slug"])   # fallback: Gamma's outcome price (cached, can be stale)
            except Exception:  # noqa: BLE001 - asked again next check
                return None
            if r.result:                         # the official result is already in: use it
                return None
            gamma = getattr(r, "up_price", None)
            if gamma is not None and (up is None or (gamma if side == "up" else 1 - gamma) >= FAST_MARKET):
                up = gamma
        if up is None:
            return None
        if (up if side == "up" else 1 - up) < FAST_MARKET:
            self.message = f"Round ended {side.upper()} by our TWAP; waiting for the market to agree"
            return None
        bet["fast_diff"] = round(diff, 2)
        return side

    def _confirm_pending(self) -> None:
        """Check fast results against Polymarket's official ones (every SETTLE_CHECK_SEC)."""
        now = self.clock()
        if now < self._next_confirm:
            return
        self._next_confirm = now + SETTLE_CHECK_SEC
        for slug, p in list(self.pending.items()):
            try:
                official = self.pm.round(slug).result
            except Exception:  # noqa: BLE001 - asked again later
                continue
            if not official:
                if now - p["end"] > SLOW_RESULT_SEC and not p.get("warned"):
                    p["warned"] = True
                    self.log.warning("Polymarket's official result of %s is taking long; the fast result %s "
                                     "stands until it comes", slug, p["result"].upper())
                continue
            self.pending.pop(slug, None)
            if official != p["result"]:
                self._fix_result(p, official)
            self.save()

    def _coin_at(self, bet) -> Optional[float]:
        """The coin's TWAP when the bet was bought, from the feed's kept prices: for History when the feed had
        stalled at that moment (its backfill came after)."""
        pf = getattr(self.pm, "coin_prices", None)
        if pf is None or not getattr(pf, "available", False) or not bet.get("placed"):
            return None
        try:
            return pf.twap(self.cfg.coin, bet["placed"])
        except Exception:  # noqa: BLE001 - only for the page
            return None

    def _fix_result(self, p: dict, official: str) -> None:
        """A fast result Polymarket's official result overturned: put the ladder, the balance and History right."""
        won_fast, won = p["result"] == p["side"], official == p["side"]
        delta = round((p["shares"] if won else 0.0) - (p["shares"] if won_fast else 0.0), 6)
        lad = self.ladder
        if hasattr(self.client, "fix_result"):
            self.client.fix_result(p["slug"], delta, {"condition_id": p.get("condition_id", ""), "shares": p["shares"],
                                                      "token": p.get("token", "")})
        lad.pnl += delta
        if delta < 0:                          # counted a win, really a loss: the streak owes it again
            lad.wins, lad.losses = max(0, lad.wins - 1), lad.losses + 1
            lad.streak_lost += -delta
            lad.step += 1
            lad.wins_left = 0
        else:                                  # counted a loss, really a win: it pays the streak back
            lad.wins, lad.losses = lad.wins + 1, max(0, lad.losses - 1)
            lad.streak_lost = max(0.0, lad.streak_lost - delta)
            if lad.streak_lost <= 0.005:
                lad.step, lad.streak_lost, lad.base, lad.wins_left = 1, 0.0, 0.0, 0
            else:
                lad.step = max(1, lad.step - 1)
        pnl = round(p["pnl"] + delta, 4)
        fix_trade(self.cfg.trade_log, p["slug"], {"result": official, "payout": p["shares"] if won else 0.0,
                                                   "pnl": pnl, "result_by": "corrected"})
        text = (f"{p['title']}: the fast result said {p['result'].upper()} but Polymarket settled it "
                f"{official.upper()}. Corrected: {'+' if delta >= 0 else '-'}${abs(delta):,.2f} "
                f"(the bet is now a {'win' if won else 'loss'}; the ladder is at step {lad.step}"
                f"{f', ${lad.streak_lost:,.2f} to win back' if lad.streak_lost else ''}).")
        self._event("result_fixed", text)
        self.log.warning(text)

    def _coin_end(self, bet: dict) -> Optional[float]:
        """The coin's Chainlink price at the bet's round end, for History (None if unknown)."""
        feed = getattr(self.pm, "coin_prices", None)
        if feed is None or not getattr(feed, "available", False) or not bet.get("price_to_beat"):
            return None
        try:
            twap = feed.twap(self.cfg.coin, bet["end"]) if hasattr(feed, "twap") else None
            return twap if twap is not None else feed.close_price(self.cfg.coin, bet["start"], bet["end"],
                                                                  self.cfg.timeframe)
        except Exception:  # noqa: BLE001 - only for the page
            return None

    def settle_ended(self) -> bool:
        """Settle the open bet now if its round has ended and Polymarket has its result (used while stopped)."""
        if not self.bet or self.clock() < self.bet["end"]:
            return False
        r = self.pm.round(self.bet["slug"])
        if not r.result:
            return False
        self._settle(r.result)
        return True

    def _check_sell(self, bet: dict, now: float) -> None:
        """A Sell condition true: sell every share into the bids now and close the bet (counted by its profit)."""
        book = self.pm.book(bet["token"])
        bid = book["bids"][0][0] if book.get("bids") else None
        self.live["bid"] = bid
        move = None
        if bet.get("price_to_beat") and self.live.get("coin_price") is not None:
            move = self.live["coin_price"] - bet["price_to_beat"]
        gain = None
        if getattr(self.cfg, "sell_profit_usd", 0):     # what a sale now would make: walk the bids, both fees
            f = walk_bids(book.get("bids") or [], bet["shares"], bet.get("fee_rate", 0.07), bet.get("fee_exponent", 1.0))
            gain = None if f is None else f.cost - bet["cost"]
            self.live["sell_gain"] = gain
        why = sell_reason(self.cfg, bet["side"], bet["end"] - now, bid, move, gain)
        if not why:
            return
        fill = self.client.sell(bet["slug"], bet["token"], bet.get("fee_rate", 0.07), bet.get("fee_exponent", 1.0))
        if fill is None:
            return self._wait(f"Selling ({why}), but the bids can't take {bet['shares']:.2f} shares; retrying",
                              key=f"thinsell:{bet['slug']}")
        self.log.info("SELL %s: %s, %.2f shares at %.3f = $%.2f after the $%.2f fee", bet["title"], why,
                      fill.shares, fill.avg_price, fill.cost, fill.fee)
        profit = fill.cost - bet["cost"]
        self._close(bet, fill.cost, profit > 0, bet["side"] if profit > 0 else ("down" if bet["side"] == "up" else "up"),
                    sold={"exit": "sold", "sell_price": round(fill.avg_price, 4), "sell_reason": why,
                          "fee": round(bet["fee"] + fill.fee, 4)})

    def _settle(self, result: str, fast: bool = False) -> None:
        bet = self.bet
        payout = self.client.settle(bet["slug"], result, confirmed=not fast) if fast else \
            self.client.settle(bet["slug"], result)
        self._close(bet, payout, result == bet["side"], result, fast)

    def _close(self, bet: dict, payout: float, won: bool, result: str, fast: bool = False,
               sold: Optional[dict] = None) -> None:
        """The bet is over (paid out after the round, or sold before its end): move the ladder, log it in History.
        A sale is a win when it made a profit; `result` is then the side (else the other side), how it counted."""
        profit = round(payout - bet["cost"], 6)
        recover = self.cfg.sizing == "recover"
        base = bet.get("base_profit", self.cfg.base_profit_usd) if recover else None
        self.ladder.record(bet["side"], won, profit, self.cfg.recover_wins if recover else 1, base)
        self.bet, self.live, self._slow_warned = None, {}, False
        if fast:
            self.pending[bet["slug"]] = {"slug": bet["slug"], "title": bet["title"], "side": bet["side"],
                                         "shares": bet["shares"], "result": result, "pnl": round(profit, 4),
                                         "end": bet["end"], "token": bet.get("token", ""),
                                         "condition_id": bet.get("condition_id", "")}
        self.save()
        append_trade(self.cfg.trade_log, {
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(self.clock() + 9 * 3600)),
            "round": bet["slug"], "title": bet["title"], "side": bet["side"], "step": bet["step"],
            "shares": bet["shares"], "price": round(bet["price"], 4), "cost": round(bet["cost"], 4),
            "fee": round(bet["fee"], 4), "result": result, "payout": round(payout, 4), "pnl": round(profit, 4),
            "total_pnl": round(self.ladder.pnl, 4), "balance": round(self.own_balance(), 4),
            "placed": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(bet["placed"] + 9 * 3600)) if bet.get("placed") else "",
            "held_sec": int(self.clock() - bet["placed"]) if bet.get("placed") else "",
            "best_price": bet.get("best_price", ""),
            "slippage": round(max(0.0, bet["price"] - bet["best_price"]) * bet["shares"], 4)
            if bet.get("best_price") else "",
            "beat": bet.get("price_to_beat") or "", "coin_at_bet": bet.get("coin_at_bet") or self._coin_at(bet) or "",
            "coin_end": "" if sold else (self._coin_end(bet) or ""),
            "result_by": "sold" if sold else "fast" if fast else "official", "entry": bet.get("entry", ""),
            "fast_move": bet.get("fast_diff", "") if fast else "", **(sold or {})})
        self.log.info("%s %s: bet %s at %.3f, %s%s, %s$%.2f (total %s$%.2f)",
                      "WIN " if won else "LOSS", bet["title"], bet["side"].upper(), bet["price"],
                      f"sold at {sold['sell_price']:.3f}" if sold else f"round went {result.upper()}",
                      f" (fast result: our TWAP ${bet.get('fast_diff', 0):+,.2f} from the beat, the market agrees; "
                      f"Polymarket's official result is checked when it comes)" if fast else "",
                      "+" if profit >= 0 else "-", abs(profit), "+" if self.ladder.pnl >= 0 else "-",
                      abs(self.ladder.pnl))
        if won and self.ladder.forgiven:
            self.log.info("Streak cleared: forgave the $%.2f left over (slippage/fees) after %d win(s) "
                          "in a row (Recover over %d wins)", self.ladder.forgiven, self.cfg.recover_wins,
                          self.cfg.recover_wins)
        if won and self.ladder.streak_lost > 0:
            self.log.info("Still to win back from the streak: $%.2f over %d more win(s) (Recover over %d wins)",
                          self.ladder.streak_lost, self.ladder.wins_left, self.cfg.recover_wins)
        if self.target_reached():
            self._halt("target", f"Earned ${self.ladder.pnl:.2f} since Reset, the Until earn target. Press Reset "
                                 f"to start counting again, or raise Until earn.")
            return
        if won and self.stop_after_win:
            if self.ladder.streak_lost > 0:      # Recover over N wins: wait for the win that clears the debt
                self.log.info("Stop after a win: $%.2f still owed, keeps betting until a win clears it",
                              self.ladder.streak_lost)
            else:
                self.stop_after_win = False
                self._halt("after_win", "Stopped after a win, as asked (Stop after a win).")
                return
        if not won and self.cfg.max_steps and self.ladder.step > self.cfg.max_steps:
            self._ladder_end(f"{self.cfg.max_steps} losses in a row (Max losses in a row).")

    # --- entering ----------------------------------------------------------------------------------------
    def _enter(self) -> None:
        cfg, now = self.cfg, self.clock()
        cur, nxt = self.pm.current_round(cfg.coin, cfg.timeframe)
        later = f"next round starts in {fmt_secs(nxt.start - now)}" if nxt else "waiting for the next round"
        self.live = {"next_start": nxt.start if nxt else None}
        if cur:                        # the page links the round the bot is waiting in
            self.live["round"] = {"slug": cur.slug, "title": cur.title, "url": cur.url}
        coins = getattr(self.pm, "coin_prices", None)
        if coins is not None and getattr(coins, "available", False):
            coins.watch(cfg.coin)      # the coin's prices from before each round starts: its TWAP Price To Beat
        feed = getattr(self.pm, "volumes", None)
        if feed:                       # count both rounds' trades from before they start, for the page
            feed.watch(cur)
            feed.watch(nxt)
        tracker = feed.entries if feed is not None and hasattr(feed, "entries") else self._entries
        if tracker is self._entries:   # no shared feed: the bot's own checks only
            tracker.watch_round(cur, now)
            tracker.watch_round(nxt, now)
        if not cur or cur.slug == self.done_round:
            return self._wait(f"Bet placed for this round; {later}" if cur else f"No round running; {later}",
                              key=f"done:{cur.slug}" if cur else "none")
        elapsed = now - cur.start
        opens, window = entry_span(cfg, cur.end - cur.start)
        if elapsed < opens:
            return self._wait(f"Waiting until {fmt_secs(cur.end - cur.start - opens)} are left in {cur.title} "
                              f"(in {fmt_secs(opens - elapsed)})", key=f"early:{cur.slug}")
        if elapsed > window:
            return self._wait(f"Too late for the current round ({fmt_secs(elapsed)} in, betting ends "
                              f"{fmt_secs(cur.end - cur.start - window)} before the end); {later}", key=f"late:{cur.slug}")
        if not cur.accepting:
            return self._wait(f"{cur.title} isn't taking orders; {later}", key=f"closed:{cur.slug}")
        cap = buy_cap(cfg)
        prices = self.pm.best_asks(cur)
        entry = None
        for s, p in prices.items():    # the way each side came into the Price range (socket + these checks):
            tracker.note(cur.token(s), p, self.clock())   # History's Entry column, and the Price entry setting
        self._tracker = tracker
        if price_entry(cfg) != "any":
            lo, hi = price_range(cfg)
            entry = {s: tracker.came_from(cur.token(s), lo, hi) for s in ("up", "down")}
        move = beat = None
        if "move" in cfg.conditions():
            feed = getattr(self.pm, "coin_prices", None)
            if feed is None or not feed.available:
                return self._wait("The Move condition needs the live price feed (the websockets package); it isn't "
                                  "available.", key="nofeed", level=logging.WARNING)
            feed.watch(cfg.coin)
            price_now, beat, exact = feed.settle_prices(cfg.coin, cur, cfg.timeframe)   # 60 s TWAPs, like settling
            self.live.update(coin_price=price_now, price_to_beat=beat, twap=exact)
            if price_now is not None and beat is not None:
                move = price_now - beat
        if cfg.conditions_mode:        # the conditions pick the side
            return self._enter_conditions(cur, prices, cap, now, window - elapsed, move, beat, entry)
        last = None
        if cfg.side_mode in ("follow_last", "opposite_last"):
            found = self.pm.last_result(cfg.coin, cfg.timeframe)
            last = found[1] if found else None
        side = self._picked.get(cur.slug) if cfg.side_mode in ("random", "trend_random") else None
        if side is None:               # a coin flip is made once per round, not again at every check
            up_share = self._trend_share() if cfg.side_mode in TREND_MODES else None
            side = choose_side(cfg, self.ladder, last, prices, self.rng, up_share)
            self._picked = {cur.slug: side}
        why = side_blocked(cfg, side, cur.end - now, move, prices, entry)
        if why:
            return self._wait(f"Side mode picked {side.upper()}; waiting: {why} (until "
                              f"{fmt_secs(cur.end - cur.start - window)} before the end, in "
                              f"{fmt_secs(window - elapsed)})", key=f"side:{cur.slug}:{side}")
        price = prices.get(side)
        if self.cfg.conditions():
            self.log.info("Conditions met for %s (%s): betting at %.2f%s", side.upper(), conditions_text(cfg), price,
                          f", {cfg.coin} ${move:+,.2f} from the Price To Beat" if move is not None else "")
        self._buy(cur, side, price, cap, last, now, window - elapsed)
        self._keep_beat(cur, beat)

    def _enter_conditions(self, cur, prices: dict, cap: float, now: float, window_left: float,
                          move: Optional[float], beat: Optional[float], entry: Optional[dict] = None) -> None:
        """Bet the side the conditions allow (strategy.sides_allowed); the leader when both are allowed."""
        cfg, conds = self.cfg, self.cfg.conditions()
        sides, why = sides_allowed(cfg, cur.end - now, move, prices, entry)
        if not sides:
            return self._wait(f"Waiting: {why} (checking until 5 s before the end, in {fmt_secs(window_left)})",
                              key=f"cond:{cur.slug}")
        side = leader_of(sides, prices)
        price = prices.get(side)
        if price is None or price > cap + 1e-9:
            return self._wait(f"The conditions are met for {side.upper()}, but it costs "
                              f"{price if price is not None else 'n/a'}, above Price to {cap:.2f} (the most it "
                              f"pays); waiting",
                              key=f"condcap:{cur.slug}")
        self.log.info("Conditions met (%s): betting %s at %.2f%s", ", ".join(f"{c} {op.upper()}" for c, op in conds.items()),
                      side.upper(), price, f", {cfg.coin} ${move:+,.2f} from the Price To Beat" if move is not None else "")
        self._buy(cur, side, price, cap, None, now, window_left)
        self._keep_beat(cur, beat)

    def _entry_of(self, token: str) -> str:
        """For History: "below" / "above" = the way the bought side's price came into the Price range (from/to;
        empty = 0.50-0.95, the same rule as Price entry), "unknown" = it hasn't been outside the range yet."""
        tracker = getattr(self, "_tracker", None) or self._entries
        lo, hi = price_range(self.cfg)
        return tracker.came_from(token, lo, hi) or "unknown"

    def _keep_beat(self, cur, beat: Optional[float]) -> None:
        if beat is not None and self.bet and self.bet["slug"] == cur.slug:
            self.bet["price_to_beat"] = beat          # shown with the live price while the bet runs
            self.save()

    def _buy(self, cur, side: str, price: float, cap: float, last, now: float, window_left: float) -> None:
        """Size the bet for this step on the order book (paying at most `cap` per share) and place it."""
        cfg = self.cfg
        sizing = self.sizing()
        if sizing is None:
            if self.waits_at_step1():
                return self._wait(f"${self.budget_left():.2f} left can't pay for {cfg.survive_steps} bets in a row "
                                  f"(Steps to survive), even at 5 shares each; waiting (When the ladder ends = "
                                  f"reset). Lower Steps to survive or add money.", key=f"short:{cur.slug}",
                                  level=logging.WARNING)
            return self._halt("budget", f"${self.budget_left():.2f} left can't pay for {cfg.survive_steps} bets in "
                                        f"a row (Steps to survive), even at 5 shares each: lower Steps to survive "
                                        f"or add money, then Start again.")
        # sized on the order book, not the best ask alone: a big bet climbs the asks, and a win sized at the best
        # price would then win back less than the streak lost
        asks = self.pm.book(cur.token(side))["asks"]
        shares = shares_for_book(sizing, self.ladder.step, self.ladder.streak_lost, asks, cap,
                                 cur.fee_rate, cur.fee_exponent, self.ladder.wins_left)
        if shares is None:
            return self._wait(f"Not enough {side.upper()} shares for sale up to {cap:.2f} for a win to "
                              f"pay back the streak; retrying (window ends in {fmt_secs(window_left)})",
                              key=f"thin:{cur.slug}")
        shares = max(shares, cur.min_size)
        plan = walk_asks(asks, shares, cap, cur.fee_rate, cur.fee_exponent)
        est = plan.cost if plan else cost_of(shares, price, cur.fee_rate, cur.fee_exponent)
        if est > self.budget_left() + 1e-9:
            return self._ladder_end(f"the step {self.ladder.step} bet costs ${est:.2f} but only "
                                    f"${self.budget_left():.2f} of the budget is left.", key=f"short:{cur.slug}")
        cash = getattr(self.client, "cash", None)
        if cash is not None and est > cash() + 1e-9:   # live: a fast-result win isn't claimable before the official
            return self._wait(f"The step {self.ladder.step} bet costs ${est:.2f} but the account has ${cash():.2f} "
                              f"cash until the last win can be claimed (after Polymarket's official result); "
                              f"waiting", key=f"cash:{cur.slug}")
        fill = self.client.buy(cur, side, shares, cap)
        if fill is None:
            return self._wait(f"Not enough {side.upper()} shares for sale up to {cap:.2f}; retrying",
                              key=f"thin:{cur.slug}")
        self.active_at = now
        self.bet = {"slug": cur.slug, "title": cur.title, "side": side, "token": cur.token(side), "step": self.ladder.step,
                    "shares": fill.shares, "price": fill.avg_price, "cost": fill.cost, "fee": fill.fee,
                    "start": cur.start, "end": cur.end, "placed": now, "url": cur.url, "best_price": price,
                    "last_result": last, "base_profit": sizing.base_profit_usd,
                    "fee_rate": cur.fee_rate, "fee_exponent": cur.fee_exponent,
                    "condition_id": getattr(cur, "condition_id", ""), "entry": self._entry_of(cur.token(side))}
        feed = getattr(self.pm, "coin_prices", None)
        if feed is not None and getattr(feed, "available", False):   # for History's moves (after the order: no delay)
            try:
                feed.watch(cfg.coin)
                coin_now, beat, _ = feed.settle_prices(cfg.coin, cur, cfg.timeframe)
                self.bet.update(coin_at_bet=coin_now, price_to_beat=beat)
            except Exception as e:  # noqa: BLE001 - only for the page: never stops a placed bet being saved
                self.log.debug("coin price at bet: %s", e)
        self.ladder.rounds_bet += 1
        if not self.ladder.since:
            self.ladder.since = self.clock()
        self.done_round = cur.slug
        self._said = ""
        self._next_settle_check = 0.0
        self.save()
        self.phase, self.message = "holding", f"Bet {side.upper()} on {cur.title}"
        self.log.info("BET  step %d: %s %.2f shares at %.3f = $%.2f (fee $%.2f) on %s; a win pays $%.2f",
                      self.ladder.step, side.upper(), fill.shares, fill.avg_price, fill.cost, fill.fee, cur.title,
                      fill.shares)


def fmt_secs(s: float) -> str:
    s = max(0, int(s))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"
