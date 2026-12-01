"""Config loading/saving. Each bot's settings live in profiles/<id>/config.json.

FIELDS is the single source of truth for every setting: its default, type, allowed values and help text.
The web UI builds its settings form from it, and README.md documents the same keys.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

COINS = ["BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE"]
TIMEFRAMES = ["5m", "15m", "1h", "4h", "daily"]
SIDE_MODES = ["alternate", "follow_last", "opposite_last", "cheaper", "leader", "up_only", "down_only",
              "flip_on_loss", "flip_on_win", "random", "trend_random", "trend_follow"]
TREND_WINDOWS = ["month", "30d", "7d", "3d", "1d", "12h", "6h"]
UNLIMITED = 1e12                   # an unlimited paper bot's budget (Paper balance 0); the page shows it as ∞
PRICE_ENTRIES = ["any", "from_below", "from_above"]   # strategy.PRICE_ENTRIES: the way into the Price range
COND_OPS = ["off", "and"]          # conditions are on (and: all must be true) or off; OR was dropped 2026-11-23

# key: (default, type, options-or-None, label, help)
FIELDS: dict[str, tuple] = {
    # --- basics -----------------------------------------------------------------------------------------
    "bot_name": ("", "text", None, "Bot name",
                 "Shown in the bot list and the trade log so you can tell bots apart. Empty = a random animal name."),
    "network": ("paper", "select", ["paper", "live"], "Network",
                "paper = simulated bets on the real Polymarket rounds: live order books and real results, "
                "virtual money, no wallet. live = REAL money: bets with the pUSD in your Polymarket account "
                "(needs your Polymarket keys)."),
    "paper_balance_usd": (1000.0, "number", None, "Paper balance",
                          "Virtual USDC the paper account starts with. Applies when you press Reset paper "
                          "(and the first time the bot runs). Empty (or 0) = unlimited: money never runs out, so "
                          "the ladder only ends at Max losses in a row (the balance shows ∞; History's Balance is "
                          "then the profit, and can go below 0). Not with Steps to survive or percent sizing."),
    "coin": ("BTC", "select", COINS, "Coin",
             "Which coin's Up or Down rounds to bet on. Not every coin has every timeframe "
             "(SOL has no 1h or daily, DOGE no daily)."),
    "timeframe": ("5m", "select", TIMEFRAMES, "Round length",
                  "5m, 15m, 1h, 4h or daily rounds. Each round asks: is the price at the end >= the price at "
                  "the start? Up wins if yes, Down if no."),
    "budget_usd": (0.0, "number", None, "Budget (USDC)",
                   "How much the bot may lose in total. Profits are added to it and losses taken from it. When "
                   "the next bet costs more than what's left, the ladder ends. Empty (or 0) = the whole balance. "
                   "Live only (your live bots share one wallet): a paper bot's Paper balance is its budget."),
    "stop_profit_usd": (0.0, "number", None, "Until earn ($)",
                        "Stop once Profit since Reset reaches this, e.g. 20 (Stop/Start and app restarts don't change it; "
                        "Reset starts counting again). "
                        "Empty (or 0) = off: the bot runs until you stop it."),
    "idle_stop_hours": (24.0, "number", None, "Stop if no bet for (hours)",
                        "Stop by itself when it has placed no bet for this long since the last bet (or since you "
                        "pressed Start), e.g. a bot whose budget can't pay a bet any more or whose conditions never "
                        "come. Press Start to give it another go. Empty (or 0) = off."),
    # --- sizing -----------------------------------------------------------------------------------------
    "sizing": ("recover", "select", ["recover", "multiply", "percent"], "Bet sizing",
               "recover = each bet is sized so one win pays back every loss of the streak plus the Profit per "
               "win, at the price actually paid. multiply = the first bet costs Starting bet, and every loss "
               "multiplies the next bet by the Multiplier. percent = each bet costs a share of the budget left "
               "(Bet % of budget); 100% = all-in."),
    "bet_pct": (100.0, "number", None, "Bet (% of budget)",
                "percent sizing: each bet costs this share of the budget left, fees included. 100 = all-in: "
                "the whole budget on every bet. A win makes the next bet bigger, a loss smaller; at 100% one "
                "loss ends the ladder. Polymarket's minimum is 5 shares."),
    "base_profit_usd": (2.5, "number", None, "Profit per win ($)",
                        "recover sizing: what each win earns after fees and after paying back the streak's "
                        "losses, e.g. 2.5. At a price of 0.50 the first bet then costs about $2.69, and each "
                        "loss roughly doubles the next bet. Polymarket's minimum is 5 shares (about $2.60 at 0.50)."),
    "start_usd": (3.0, "number", None, "Starting bet ($)",
                  "multiply sizing: the first bet's cost in USDC, fee included (5 shares minimum, so at 0.50 "
                  "at least about $2.60)."),
    "multiplier": (2.2, "number", None, "Multiplier after loss",
                   "multiply sizing: after a loss the next bet costs this many times more. 2 = $3 -> $6 -> $12. "
                   "At a price of 0.50 a win pays about 1.93x the bet, so 2.1 or more is needed to recover."),
    "recover_wins": (1, "int", None, "Recover over (wins)",
                     "recover sizing: how many wins pay back a losing streak. 1 = one win pays back everything "
                     "(bets about double after each loss). 2 = each win pays back half of what's still owed plus "
                     "the Profit per win (bets grow about 1.5x), 3 = a third (about 1.35x): far more losses in a "
                     "row fit in the budget, but a streak needs 2 or 3 wins to clear, and a loss in between adds "
                     "to the debt."),
    "target_steps": (0, "int", None, "Steps to survive",
                     "Work out the first bet so the budget pays for this many losses in a row, e.g. 7, even if "
                     "every bet costs Price to. recover sizing sets the Profit per win, multiply sizing the "
                     "Starting bet; that setting is then not used. Recalculated from the budget left at each new "
                     "streak (step 1), so it grows after wins. 0 (or empty) = off. Side mode only: in conditions "
                     "mode a bet often costs 0.75-0.99, so each step costs ~4-20x the last."),
    "max_steps": (0, "int", None, "Max losses in a row",
                  "End the ladder after this many losses in a row. 0 = no fixed limit, the budget decides."),
    "on_ladder_end": ("reset", "select", ["stop", "reset"], "When the ladder ends",
                      "What to do after max losses in a row, or when the budget can't pay the next bet. "
                      "stop = halt the bot (you press Reset). reset = accept the loss and restart at step 1; "
                      "at step 1 it skips a round it can't pay and waits for one where the bet fits."),
    # --- side -------------------------------------------------------------------------------------------
    "entry_mode": ("side", "select", ["side", "conditions"], "Bet mode",
                   "On the page: Side = side, Move = conditions (Move always on). "
                   "Both modes bet only when every condition you switched on (Move, Price, Time left) is true. "
                   "side = the Side mode picks the side, and the conditions must be true for that side, e.g. "
                   "≥ 200 s left AND it costs 0.45-0.55 (near 50 cents early in the round). conditions = the "
                   "conditions pick the side, e.g. 90 s or less left AND moved $10+ AND the side costs 0.75-0.95; "
                   "Move picks the way the coin moved, Price the side in range, and when "
                   "both sides pass it bets the leader (the dearer side). A higher price wins more often but pays "
                   "less: at 0.75 a win pays about 0.24 per share and a loss costs about 0.76, so it has to win "
                   "about 77% to break even, and each martingale step costs about 4x the last."),
    # --- conditions (both Bet modes) ----------------------------------------------------------------------------------------
    "cond_move_usd": (10.0, "number", None, "≥ $ from beat",
                      "Move mode (always on there; side mode has no Move): bet the way the coin moved, once its live "
                      "price (Binance, which follows the Chainlink price the round settles on) is this many dollars above the round's Price To "
                      "Beat (Up) or below it (Down), e.g. 10 for BTC. Checked on the price right now, not the highest "
                      "it reached."),
    "cond_price": ("and", "select", COND_OPS, "Price",
                   "On or off. True for each side whose price (best ask) is between Price from and "
                   "Price to."),
    "cond_price_min": (0.45, "number", None, "Price from",
                       "The Price condition's lowest price per share, e.g. 0.45 (near 50 cents) or 0.75 (the favourite). "
                       "Empty = 0.50: the favourite only, never the side the market expects to lose. 0.01 = no minimum."),
    "cond_price_max": (0.55, "number", None, "Price to",
                       "The Price condition's highest price per share, e.g. 0.95. Also the most the bot "
                       "ever pays per share (the order's limit, so a fill can't slip above it). Empty = 0.95. Price off = no limit (up to 0.99)."),
    "cond_price_entry": ("any", "select", PRICE_ENTRIES, "Price entry",
                         "Which way the side's price must have come into Price from-to. any = it's in the range, "
                         "however it got there. from_below = it was under the range (0.02 or more below Price from) "
                         "and rose into it: the side is getting more likely. from_above = it was over the range "
                         "(0.02 or more above Price to) and fell into it: getting less likely. Each round opens near "
                         "0.50, so a range under 0.50 is first entered from above and one over 0.50 from below. "
                         "Watched live on Polymarket's price stream (every change), with the bot's own checks as the "
                         "backup; after a restart mid-round the way is unknown until the price leaves the range."),
    "cond_time": ("and", "select", COND_OPS, "Time left",
                  "On or off (every condition that is on must be true). True while this many "
                  "seconds or fewer are left in the round (≤ s left). Doesn't pick a side."),
    "cond_time_sec": (0, "int", None, "≤ s left",
                      "The Time left condition is true from this many seconds before the end, e.g. 90, "
                      "until the bot stops betting 5 s before the end. 0 (or empty) = from the round's start."),
    "cond_time_min_sec": (200, "int", None, "≥ s left",
                          "The Time left condition is true only while at least this many seconds are "
                          "left, so the bot stops entering then, e.g. ≤ 240 and ≥ 180 = only 60-120 s into a 5m round, "
                          "≥ 200 = the first 100 s of a 5m round (side mode's old Entry window). 0 (or empty) = no limit: until 5 s before the end."),
    "side_mode": ("alternate", "select", SIDE_MODES, "Side mode",
                  "side mode: which side to bet. alternate = Up, Down, Up, Down... follow_last = bet what the last finished round was "
                  "(momentum). opposite_last = bet against it. cheaper = the side with the lower price. "
                  "leader = the dearer side (the one the market expects to win). "
                  "up_only / down_only = one side. flip_on_loss = keep the side after a win, switch after a "
                  "loss. flip_on_win = the opposite. random = coin flip. trend_random = a coin weighted by how often "
                  "each side won in the Trend window (47% Up = Up 47% of the time). trend_follow = always the side "
                  "that won more often in the Trend window."),
    "trend_window": ("month", "select", TREND_WINDOWS, "Trend window",
                     "For trend_random and trend_follow: which past rounds to count. month = since the 1st of this "
                     "month (JST), 30d / 7d / 3d / 1d / 12h / 6h = that long back. With fewer than 20 rounds "
                     "counted, trend_random flips a fair coin and trend_follow bets the First side."),
    "first_side": ("up", "select", ["up", "down"], "First side",
                   "Side of the first bet (and the first after Reset) for alternate, flip_on_loss and "
                   "flip_on_win, and the fallback when the last result isn't known yet."),
    # --- entry ------------------------------------------------------------------------------------------
    # --- sell (paper only for now): close the bet before the round ends --------------------------------------
    "sell_profit_usd": (0.0, "number", None, "Take profit $",
                        "Sell the bet as soon as selling every share now would make at least this many dollars over "
                        "what the bet cost, after the buy and the sell fees, e.g. 1. Counts as a win. 0 (or empty) = off."),
    "sell_tp": (0.0, "number", None, "Take profit at",
                "Sell the bet when its side's best bid reaches this price or more, e.g. 0.85 (bought at 0.60: about "
                "+25 cents a share before fees). The sale counts as a win when it made a profit. 0 (or empty) = off. "
                "Selling works on paper bots only for now."),
    "sell_sl": (0.0, "number", None, "Stop loss at",
                "Sell the bet when its side's best bid falls to this price or less, e.g. 0.35: a smaller loss than "
                "the whole bet at the round's end, but some of these would have come back and won. 0 (or empty) = off."),
    "sell_time_sec": (0, "int", None, "Sell at ≤ s left",
                      "Sell the bet when this many seconds or fewer are left in the round, at whatever the best bid "
                      "is, e.g. 30. 0 (or empty) = off: hold to the end."),
    "sell_move_usd": (0.0, "number", None, "Sell if move against ≥ $",
                      "Sell the bet when the coin is this many dollars on the losing side of the Price To Beat, e.g. "
                      "20 (bet Up, the coin $20 below the beat). Needs the live price feed. 0 (or empty) = off."),
    "poll_interval_sec": (1.0, "number", None, "Check interval (s)",
                          "How often the bot checks the round. 1-5 is fine."),
    "result_wait": ("fast", "select", ["fast", "official"], "Result",
                    "When a round's bet counts as won or lost, so the bot can bet again. fast = about 10-30 s after "
                    "the round ends, once the bot's own 60 s TWAP (what Polymarket settles on) and the market (the "
                    "winner at 0.97+) agree and the coin ended clearly away from the Price To Beat; a close round "
                    "waits for the official result. Polymarket's official result is still checked when it comes, "
                    "and in the rare case it differs the ladder and History are corrected. official = wait for "
                    "Polymarket's result (2.5-3.5 min after the end), so after a bet the bot can only bet in the "
                    "last ~2 min of the next round."),
}


# the conditions' defaults before 2026-11-23 (when side mode started using them), for old files that miss a key
OLD_COND_DEFAULTS = {"cond_time": "and", "cond_time_sec": 90, "cond_time_min_sec": 0, "cond_move": "and",
                     "cond_move_usd": 10.0, "cond_price": "and", "cond_price_min": 0.0, "cond_price_max": 0.0}


def upgrade(values: dict) -> dict:
    """Old settings -> today's, so old config files and presets keep working (2026-11-16: the hit, time, move and
    mixed Bet modes became one "conditions" mode). Each old mode becomes the conditions that bet exactly the same:
      hit:  Price AND from Hit price to Pay at most (empty = no limit)
      time: Time left AND <= Time left + Price AND from Leader at least to Pay at most (the leader when both pass)
      move: Move AND >= Move ($) + Price AND up to Pay at most (Price off when there was no limit)
    2026-11-23: side mode's own Min price, Max price and Entry window became the same conditions (side_conditions).
    Returns a new dict; unknown keys are left for the caller to drop."""
    v = dict(values)
    mode = v.get("entry_mode")
    old_side = ("min_price", "max_price", "entry_window_sec")
    if any(k in v for k in old_side) or mode in ("hit", "time", "move", "mixed"):
        for k, d in OLD_COND_DEFAULTS.items():   # saved before 2026-11-23: the conditions' defaults were different
            v.setdefault(k, d)
    if mode == "mixed":
        v["entry_mode"] = "conditions"
    elif mode in ("hit", "time", "move"):
        cap = float(v.get("hit_max_price") or 0)
        off = {"cond_time": "off", "cond_move": "off", "cond_price": "off", "cond_price_min": 0.0, "cond_price_max": 0.0}
        if mode == "hit":
            off.update(cond_price="and", cond_price_min=float(v.get("hit_price") or 0.75), cond_price_max=cap)
        elif mode == "time":
            lead = float(v.get("time_min_price") or 0)
            off.update(cond_time="and", cond_time_sec=int(float(v.get("time_left_sec") or 120)))
            if lead or cap:
                off.update(cond_price="and", cond_price_min=lead, cond_price_max=cap)
        else:
            off.update(cond_move="and", cond_move_usd=float(v.get("move_usd") or 50))
            if cap:
                off.update(cond_price="and", cond_price_max=cap)
        v.update(off, entry_mode="conditions")
    if any(k in v for k in old_side) and v.get("entry_mode", "side") == "side":
        v.update(side_conditions(v))
    for old in ("hit_price", "hit_max_price", "time_left_sec", "time_min_price", "move_usd", "cond_join") + old_side:
        v.pop(old, None)
    for c in ("cond_time", "cond_move", "cond_price"):      # OR was dropped (2026-11-23): an OR condition becomes AND
        if v.get(c) == "or":
            v[c] = "and"
    return v


def side_conditions(v: dict) -> dict:
    """Old side mode's Min/Max price and Entry window as conditions that bet the same: Price AND from Min price to
    Max price (Min 0 = 0.01, no minimum), Time left AND from the start (≤ s left empty) until Entry window into
    the round (≥ round length - window; 0 = auto, the first third); Move off."""
    length = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "daily": 86400}.get(v.get("timeframe") or "5m", 300)
    lo = float(v.get("min_price") if v.get("min_price") not in (None, "") else 0.45)
    hi = float(v.get("max_price") if v.get("max_price") not in (None, "") else 0.55)
    window = int(float(v.get("entry_window_sec") or 0)) or length // 3
    out = {"cond_move": "off", "cond_price": "and", "cond_price_min": max(0.01, lo), "cond_price_max": hi}
    if window < length - 5:
        out.update(cond_time="and", cond_time_sec=0, cond_time_min_sec=length - window)
    else:                          # a window as long as the round: no time limit
        out.update(cond_time="off")
    return out


def coerce(key: str, value: Any) -> Any:
    """A form/JSON value -> the setting's type. Empty means the default."""
    default, typ, options, label, _ = FIELDS[key]
    if value is None or value == "":
        return default
    try:
        if typ == "number":
            return float(value)
        if typ == "int":
            return int(float(value))
        if typ == "bool":
            return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
    except (TypeError, ValueError):
        raise ValueError(f"{label}: {value!r} is not a number")
    return str(value).strip()


class BotConfig:
    """One bot's settings (FIELDS) plus where its files are."""

    def __init__(self, folder: Path | str = ".", **values):
        self.folder = Path(folder)
        values = upgrade(values)
        for key, (default, *_rest) in FIELDS.items():
            setattr(self, key, coerce(key, values.get(key, default)))

    # files in the bot's folder; the network is part of the name so paper and live never mix
    @property
    def state_file(self) -> Path:
        return self.folder / f"state-{self.network}.json"

    @property
    def trade_log(self) -> Path:
        return self.folder / f"trades-{self.network}.csv"

    @property
    def paper_file(self) -> Path:
        return self.folder / "paper-account.json"

    @property
    def display_name(self) -> str:
        return self.bot_name.strip() or f"{self.coin} {self.timeframe}"

    @property
    def conditions_mode(self) -> bool:
        return self.entry_mode == "conditions"

    def conditions(self) -> dict:
        """{"move"|"price"|"time": "and"} for the conditions that are on. Move is always on in conditions mode (the
        page's Move mode: the move picks the side) and never in side mode (the Side mode picks it)."""
        out = {"move": "and"} if self.conditions_mode else {}
        out.update({c: getattr(self, f"cond_{c}") for c in ("price", "time") if getattr(self, f"cond_{c}") != "off"})
        return out

    @property
    def is_live(self) -> bool:
        return self.network == "live"

    @property
    def survive_steps(self) -> int:
        """Steps to survive in effect: side mode only. In hit, time and move mode a bet costs 0.75-0.99 a share, so
        each step costs ~4-20x the last and fitting several into the budget leaves no real first bet (the saved
        value is kept and counts again in side mode)."""
        return self.target_steps if self.entry_mode == "side" and self.sizing != "percent" else 0

    @property
    def budget(self) -> float:
        """The Budget in effect: live only. A paper bot has its own paper account, so its Paper balance is its
        budget (a Budget saved earlier is kept and counts again if the bot goes live)."""
        return self.budget_usd if self.is_live else 0.0

    @property
    def paper_unlimited(self) -> bool:
        """Paper balance empty or 0: a paper bot whose money never runs out (UNLIMITED)."""
        return self.is_paper and self.paper_balance_usd <= 0

    @property
    def is_paper(self) -> bool:
        return self.network == "paper"

    def settings(self) -> dict:
        return {k: getattr(self, k) for k in FIELDS}

    def validate(self) -> None:
        for key, (_, typ, options, label, _) in FIELDS.items():
            if options and getattr(self, key) not in options:
                raise ValueError(f"{label}: must be one of {', '.join(options)}")
        if len(self.bot_name) > 40:
            raise ValueError("Bot name: 40 characters at most")
        if self.paper_balance_usd < 0:
            raise ValueError("Paper balance can't be negative (empty or 0 = unlimited)")
        if self.paper_unlimited and self.sizing == "percent":
            raise ValueError("percent sizing bets a share of the money left, so it needs a Paper balance (not unlimited)")
        if self.paper_unlimited and self.survive_steps:
            raise ValueError("Steps to survive works the first bet out from the money left, so it needs a Paper "
                             "balance (not unlimited). Set Steps to survive to 0, or give a Paper balance.")
        for key in ("budget_usd", "stop_profit_usd", "idle_stop_hours", "max_steps"):
            if getattr(self, key) < 0:
                raise ValueError(f"{FIELDS[key][3]} can't be negative")
        if self.base_profit_usd <= 0:
            raise ValueError("Profit per win must be more than 0")
        if self.start_usd <= 0:
            raise ValueError("Starting bet must be more than 0")
        if self.multiplier < 1:
            raise ValueError("Multiplier must be at least 1")
        if self.cond_time_sec and self.cond_time_sec < 10:
            raise ValueError("Time left: ≤ s left must be at least 10 seconds (or empty: from the start)")
        if self.cond_time_min_sec < 0 or (self.cond_time_min_sec and self.cond_time_sec
                                          and self.cond_time_min_sec >= self.cond_time_sec):
            raise ValueError("Time left: ≥ s left must be below ≤ s left (or empty for no limit)")
        if self.cond_move_usd <= 0:
            raise ValueError("Move: ≥ $ from beat must be more than 0")
        if not (0 <= self.cond_price_min <= 0.99) or not (self.cond_price_max == 0 or 0.01 <= self.cond_price_max <= 0.99):
            raise ValueError("Price from and Price to must be between 0.01 and 0.99, or empty for no limit")
        if self.cond_price_max and self.cond_price_min > self.cond_price_max:
            raise ValueError("Price from is above Price to")
        if not (1 <= self.bet_pct <= 100):
            raise ValueError("Bet (% of budget) must be between 1 and 100")
        if not (1 <= self.recover_wins <= 5):
            raise ValueError("Recover over (wins) must be between 1 and 5")
        if not (0 <= self.target_steps <= 30):
            raise ValueError("Steps to survive must be between 1 and 30, or 0 for off")
        if self.survive_steps and self.max_steps and self.max_steps < self.survive_steps:
            raise ValueError(f"Max losses in a row ({self.max_steps}) is below Steps to survive "
                             f"({self.target_steps}): raise it or leave it empty")
        if self.sell_tp and not (0.02 <= self.sell_tp <= 0.99):
            raise ValueError("Take profit at must be between 0.02 and 0.99, or empty for off")
        if self.sell_sl and not (0.01 <= self.sell_sl <= 0.98):
            raise ValueError("Stop loss at must be between 0.01 and 0.98, or empty for off")
        if self.sell_tp and self.sell_sl and self.sell_sl >= self.sell_tp:
            raise ValueError("Stop loss at must be below Take profit at")
        if self.sell_time_sec < 0 or self.sell_move_usd < 0 or self.sell_profit_usd < 0:
            raise ValueError("Sell at ≤ s left and Sell if move against can't be negative")
        if self.is_live and any((self.sell_profit_usd, self.sell_tp, self.sell_sl, self.sell_time_sec, self.sell_move_usd)):
            raise ValueError("Selling works on paper bots only for now: turn the Sell settings off for a live bot")
        if not (0.5 <= self.poll_interval_sec <= 60):
            raise ValueError("Check interval must be between 0.5 and 60 seconds")


def load_config(path: Path | str) -> BotConfig:
    path = Path(path)
    values = upgrade(json.loads(path.read_text())) if path.exists() else {}
    cfg = BotConfig(path.parent, **{k: v for k, v in values.items() if k in FIELDS})
    cfg.validate()
    return cfg


def save_settings(path: Path | str, body: dict) -> BotConfig:
    """Validate and write the settings in `body` (unknown keys ignored, missing keys kept)."""
    path = Path(path)
    current = upgrade(json.loads(path.read_text())) if path.exists() else {}
    current.update(upgrade(body) if body.get("entry_mode") in ("hit", "time", "move", "mixed") else body)
    current = {k: v for k, v in current.items() if k in FIELDS}
    cfg = BotConfig(path.parent, **{k: v for k, v in current.items() if k in FIELDS})
    cfg.validate()
    write_json(path, cfg.settings())
    return cfg


def write_json(path: Path, data: Any) -> None:
    """Write through a temp file so a crash mid-write never leaves half a file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)
