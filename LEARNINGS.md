# LEARNINGS.md: what the owner's bets have taught so far

This file is the **trading memory** of this project: what the owner has tried, what the bets showed, and what to
try next. AGENTS.md is about the code; this file is about the **strategy**. Any AI agent helping the owner should
read it before giving trading advice, and **update it** after each new review (add a dated section at the top of
"Review log", and fix the conclusions if the data changed them).

The owner is not a native English speaker: explain in simple, short English.

**Re-run the numbers:** `.venv/bin/python tools/review_bets.py` (all bets of hosted user 1, the owner). It prints
every table used here.

---

## How to read the numbers

- **Win %** alone means nothing. A bet at price 0.80 must win 80% of the time just to break even.
- **Edge = win % − average price paid**, in points. Above 0 = the bets won more often than their price said.
  This is the only number that makes money over time.
- **Fees** are about **1.7–2.5%** of each bet (more on cheap shares). So an edge must be **above about +2 points**
  before it makes money.
- **ROI** = return per $1 if every bet were the same size (no martingale), after fees.
- **"Once"** = one bet per round and side. Many bots often bet the same round, so 30,000 bets are really only
  about 3,000 rounds. Always judge a rule on "once" numbers.
- **±** = one standard error. An edge smaller than about **2 × that** can be luck.

---

## Snapshot (2026-11-23)

- **31,516 bets** over **3,210 rounds** (BTC 5m, a few 15m), **45 bots**, 2026-11-09 to 2026-11-23.
- Live: 3,956 bets, **−$8,269** (mostly the side-mode martingale bots). Paper: 27,560 bets, **−$34,448**.
- **17 of 45 bots** are in profit; **total −$42,717**.
- **403 ladder ends** (a losing streak the bot couldn't pay back), about **$51,500** of streak losses taken.
- Live costs: $143k staked, $2.4k fees (1.7%), $1.4k slippage.

---

## The road so far (in order)

| When | What was tried | Bots | Result |
|---|---|---|---|
| Nov 9–19 | **Side mode martingale, live** (pick a side at ~0.50, double after a loss) | longstreak Pelican, Alpaca, Manta | **−$8,659 live**. Coin flip + fees + ladder ends. |
| Nov 11–23 | Side mode martingale, paper (alternate / random, recover over 1 or 2) | Ram, recover2, random+recover2, Hornet | Mixed: −$5,250 to +$2,408. Win ~49%. Pure luck of when the long streaks came. |
| Nov 13–23 | Late in the round, buy the expensive favourite (0.75–0.99) + recover | hit mode, time mode, 60s, wow-mach, Hawk | Win 75–86%, but edge ≈ 0 and many ladder ends (hit mode 52, $6.1k lost in them): −$2k to +$235. hit mode, 60s, wow-mach, Hawk **archived 11-23**. |
| Nov 17 | Same side-mode martingale with **$1k / $10k / $100k** budgets | 1k-test, 10k-test, 100k-test | +$507 / **−$8,598** / **−$10,315**. A bigger budget just loses bigger. **Archived 11-23.** |
| Nov 17–21 | **Turtle**: wait for a huge move ($100–200), buy at 0.65+ | Turtle (live), Turtle paper, Turtle 200 | Few bets; live +$683 on 14 bets (luck), paper versions lost. Too few bets, too expensive. |
| Nov 18 | **Stallion bulk**: same rule, price buckets 0.25–0.85 | Stallion25-35 … 75-85 | Every bucket edge ≈ 0. Cheap or expensive, the market price is fair. |
| Nov 18 | **TT bulk**: time ≤ 30…180 s left, move ≥ $1, no price cap, recover | TT 30 … TT 180 | All lost; 3 went broke. Edge −3 to +1; buying at 0.90+ with a martingale = huge ladder ends. **Archived 11-23.** |
| Nov 19 | **AI Recommend**: 180–240 s left, move ≥ $20, price 0.55–0.75, **flat $10** | AI Recommend | **+$203, 476 bets, win 72.9% at 0.69, edge +4.0, 0 ladder ends.** Best rule so far. |
| Nov 19 | Same rule live, but multiply ×2 | Lynx (live) | Live since 11-23 02:13 under this rule; too few bets to judge yet. |
| Nov 20 | Same rule at 0.75–0.92 | AI Suggested 2 | +$79, edge +1.9: works less well than 0.55–0.75. |
| Nov 20 | **Side bulk**: random vs trend_random vs trend_follow | Side random, Side trend_* | All ~49% win. trend_follow bet only Down (a month of data said Down) while Up won 54%. Trend from a month is useless for 5m. |
| Nov 23 | AI Rec with multipliers ×1.1 … ×3 | AI Rec 1 x… | Just started. |
| Nov 23 | **Time bulk**: the AI Recommend rule at 6 entry windows (240–300, 180–240, 120–180, 60–120, 5–60, 60–240 s left) | Time … | Just started. Answers "when in the round is best". |
| Nov 24 | **Stallion25-35 move bulk**: Stallion25-35 rule, move ≥ $1, 4, 7 … 28 (10 bots, $1k paper each) | Stallion25-35 move1 … move28 | Just started. Answers "does a bigger move help the cheap-price martingale survive". |

---

## Conclusions (what the bets prove)

1. **The market price is fair almost everywhere.** Over every price from 0.15 to 0.99 the edge is within about
   ±2 points, so after fees almost every group loses 1–7% per dollar. Buying cheap or buying expensive does not
   matter by itself.

2. **A martingale never creates an edge.** Bets after losses (step 2, 3, 4…) win exactly as often as their price
   says. The martingale only turns many small wins into rare huge losses (403 ladder ends, ~$51k). Every big loser
   was a martingale; every "winning" martingale bot simply hasn't hit its long streak yet.

3. **A bigger budget doesn't save a martingale.** 1k/10k/100k test: the more money, the bigger the bets and the
   bigger the loss when the streak comes.

4. **Side mode (~0.50 coin flip) loses.** 3,667 rounds at 0.45–0.55 with no real filter: win 48.8%, ROI −4.9%.
   Random, alternate and trend picks are all the same coin flip. A one-month trend does not predict 5m rounds.

5. **Expensive favourites (0.90+) are a trap.** They win 93–97% but edge is ≤ 0. One loss costs 10–20 wins; with a
   martingale it causes ladder ends quickly.

6. **The only signal that has shown up: a real BTC move that the price hasn't caught up with yet.**
   - AI Recommend rule (move ≥ $20, 0.55–0.75, 180–240 s left), once per round: **edge +3.4 ±1.9** over 568
     rounds, about **+4 points in both halves since Nov 19**. Promising, not yet proven. **11-24: faded to −1.9 over
     the last 305 bets (+2.1 overall), see the Review log.**
   - **Earlier is better:** the same move at **240–300 s left** (the first minute): edge **+4.7** at 0.55–0.75
     (312 rounds) and **+8.4** at 0.45–0.55 (193 rounds). The market is slower to price a fast early move.
   - A $1 move is noise, not a filter. Late in the round a $20 move is already in the price.

7. **Flat bets beat a martingale on a small edge.** With ~4 points of edge, flat $10 bets made money with no
   ladder end. The same rule with a multiplier only adds risk.

8. **Live costs more than paper.** Live fees ~2.5% vs paper ~2.1%, plus ~0.6 ¢/share slippage. A paper edge of
   +3 can be close to 0 live. Always compare a live bot with its paper twin.

9. **Small samples lie.** Turtle live won 14/14 (+$683); the paper copies lost. Judge a rule only after
   **300+ rounds** (once per round), and look at edge, not profit.

---

## Recommendations (as of 2026-11-23)

1. **Stop all side-mode and martingale bots** (recover / multiply > 1), live first. They have shown no edge in
   14 days; they only wait for the next ladder end.
2. **Main rule = AI Recommend, flat sizing:** Conditions, time 180–240 s left, move ≥ $20, price 0.55–0.75,
   multiply ×1 from $10 (or ~1% of the budget), ladder end reset. Keep it in paper until ~1,000 rounds.
3. **Test the early window next.** Watch the **Time 240-300** bot. Also add a paper bot with **240–300 s left,
   move ≥ $20, price 0.45–0.75** (it includes the 0.45–0.55 case, which had the best edge). If both keep +4 points
   or more after 300 rounds, that becomes the main rule.
4. **Go live only small and only with a proven rule:** flat $5–10, and compare with a paper twin on the same
   rule every day. If live edge < +2 after 200 bets, stop.
5. **Never all-in, never ×2+** on a rule with ~70% wins: 3–4 losses in a row happen every day or two.
6. **Use "Stop if no bet for 24 h"** (default on) so dead bots don't sit around.
7. **Review every few days:** run `tools/review_bets.py`, update this file, archive bulk tests that have answered
   their question.

---

## Open questions

- Does the early window (240–300 s) keep its edge with more data? (Time bulk, started 11-23.)
- Does the edge survive live costs? (Lynx is live with the AI Recommend rule since 11-23 02:13; compare with
  AI Recommend paper.)
- Is $20 the best move size, or does $10–15 / $30 work better? (Not tested yet as a bulk.)
- Does the same rule work on 15m rounds or other coins (ETH, SOL)? (Not tested.)

---

## Review log

### 2026-11-26: "best preset for a profitable week?"
60,994 bets, 4,289 rounds, 139 bots (Nov 9–26), total **−$109,270**; live −$9,056 (edge −1.7), paper edge −1.5.
**No bot with 300+ bets has a real edge after fees.** AI Recommend is now edge **+0.0** over 1,037 bets (flat
ROI −1.6%); its ×1.1…×3 copies are −1.8 to −3.2; Lynx live −1.3 (−$1,080); Time 240-300 −5.0, Time 180-240
−3.8, Time 60-120 +2.1 (289 bets, luck-size). alwaysDown 0.60–0.99 looked +3…+6 but only over Nov 24–25 while
BTC fell: a trend of two days, not an edge. (sellLow shows 0% win here only because the review skips sold bets.) The only rule still above +2 over all data: **move ≥ $20 (or $15), price 0.45–0.55,
240–300 s left**: edge +7 ±3…5, but only ~100–270 rounds, all from old side-mode bots before Nov 21, first half
≈ 0 and second half big, so it may be luck. No bot has tested it on purpose yet. Saved it as the preset
**"Early move 0.45-0.55 (AI 11-26)"** (flat $10, ×1, paper first). Told the owner: no preset can promise a
profitable week; with 0 edge a flat bot wins a week only ~35–40% of the time (fees), with a martingale less.

### 2026-11-24: recover2 (btc-5m-6) ended after 12 days
Side random, price 0.45–0.55, recover over 2 wins at $2.50/win, $10,000 paper, stop at the ladder end. 2,229 bets
(Nov 12–24): won 49.3% at 0.495, **edge −0.2 (none)**. It made +$60…+$325 every day for 12 days (peak +$2,756 on
Nov 24 08:30), then lost $9,099 in 3.5 hours: 31 bets, 8 wins, bets grew from $3.60 to $2,886, and step 8 needed
$5,037 with $3,676 left. Final −$6,324. Fees were **$2,179** (22% of the start money), the whole cost of playing
a 0-edge game. Lessons: (1) **"recover over 2 wins" doesn't need a long losing streak to die**: each win pays back
only half the debt, so a choppy run (L L W L L W …) keeps the debt growing; the end came with only a 7-loss
streak, while it had survived two 10-loss streaks before. (2) 12 green days in a row prove nothing: a martingale
looks best right before it breaks. (3) A near miss is a warning: it had already needed a $2,649 bet once before.
(4) With no edge, the fees decide the result: −$2,179 is what an average run costs.

### 2026-11-24: sellingProfit bulk (take profit $1, no stop loss) lost
10 bots, flat $10–$100, Move $10+, price 0.45–0.65, sell at +$1. In ~1 day 39 bets each: ~32 sold for a small
profit (often more than $1: the bid jumps between checks), but **every bet that never reached the target lost the
whole bet** (0 of 6–9 held to the end won). E.g. $100: sold +$131, held −$606. Lesson: a take profit without a
stop loss makes many small wins and few full losses; at +$1 on $10–100 it needs ~95% of bets to reach the target.
Archived; replaced by sellLow (cheaper side, price 0.10–0.50 buckets, flat $20, sell at +$4 = +20%, with and
without a stop loss at 0.6 × the bucket's low price, sell anything left at 20 s left).

### 2026-11-24: allin bulk died in a day
allin = 100% of the balance per bet, move ≥ $50, price ≤ 0.75, one 30 s time window each. 22 bets in ~9 h, 7 won
(32% at ~0.70); 9 of 10 went broke on their first or second loss. Two lessons: (1) **all-in dies on the first
loss**, whatever the rule. (2) **A cheap price on a big move is a warning, not a bargain:** across all bots (once
per round), bets with the coin ≥ $50 our way had edge −8 at 0.70–0.80 and −14 at 0.45–0.50, but ~0 at 0.80–0.95
(80–98% wins). The market had seen the move and priced the side low because it expected a turn. Archived;
replaced by allin 5%…100% (move ≥ $50, price 0.80–0.95, the whole round) to see which bet % survives.

### 2026-11-24: AI Recommend's edge is fading
The owner saw the Simulation for the AI Recommend rule drop to <1% runs in profit (replay of the last 7 days: won
64.3% at 0.651, needs 66.6%; edge −2.4 with the +1.9c gap) and asked why it changes day and night. The real paper
bets agree: **first 305 bets (Nov 19–21) edge +6.1 ±2.5, next 305 (Nov 22–24) −1.9 ±2.7, all 610: +2.1 ±1.8**
(win 71.0% at 0.689). Why it swings: the Simulation replays only the last 7 days, and the edge (0–3 points) is
the same size as a week's noise (±2–3), so one good or bad day flips profit to loss. A sign that flips this easily
means the edge is close to 0. Advice given: don't raise sizing or add live money; Lynx (live, same rule) is at risk
after live costs (stop it or keep flat $5–10); judge on 1,000+ bets; watch Time 240-300 (the early window).
Conclusion 6 and Recommendation 2 are weaker than they were: "promising" is now "not holding up so far".

### 2026-11-23: Stallion bulk, why Stallion25-35 looks good
Stallion bulk = no time rule (Time left off; bets come ~3–4 min before the end), move ≥ $1, recover over 2, one price bucket each. Edges: 25-35 −1.2, 35-45 −2.3,
45-55 −1.9, 55-65 −0.4, 65-75 +0.7, 75-85 +1.6 (all within luck; none proven). 3 of 6 went broke.
**Stallion25-35 is +$566 (balance $1,564) with a negative edge** (win 31.4% at 0.325; flat ROI −7.7%; fees ~4% on
cheap shares). Its profit is the martingale, not the bets: at 0.30 a loss costs little and the ladder grows
slowly (~25%/step), so $1,564 fits ~25 steps and it has had 0 ladder ends so far (longest losing streak 14,
longest ladder 45 bets). Same picture as every martingale: a slow climb, then one long streak takes it all.
The app's Simulation can't judge this rule (its replay won 12% vs 31% real: minute data misses the brief cheap
prices the real bot catches), so don't trust a simulation for it. Lesson: a profitable martingale bot is not
proof of an edge; check its edge and flat ROI.

### 2026-11-23: first full review
31,516 bets, 45 bots. Found: no edge in price, side, step or time alone; martingale and side mode lose; AI
Recommend rule +3.4 to +4 points; early fast moves (240–300 s left) look best (+4.7 to +8.4). TT bulk archived,
Time bulk started. Recommendations above.
