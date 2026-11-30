"""Review every bet of one user's bots (default: the owner, hosted user 1) and print what wins: by price, BTC move
toward our side, time left, step, side, live vs paper, and the rules tried so far. Feeds LEARNINGS.md.

    .venv/bin/python tools/review_bets.py [profiles folder]      # default hosted/users/1/profiles

Edge = win % minus average price paid (above 0 = the bets won more often than their price said). ROI = return per
$1 bet flat (no martingale), after fees. "once" = one bet per round and side, so many bots on the same round count
once (they are not independent samples). ± = one standard error of the win %."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from poly_bot.trades import read_events, read_trades  # noqa: E402
from poly_bot.web import with_gaps  # noqa: E402


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load(folder: Path) -> list[dict]:
    rows = []
    for d in sorted(folder.iterdir()):
        if not (d / "config.json").exists():
            continue
        c = json.loads((d / "config.json").read_text())
        for tf in d.glob("trades-*.csv"):
            for t in with_gaps(read_trades(tf)):
                price, cost = num(t.get("price")), num(t.get("cost"))
                if t.get("result") not in ("up", "down") or not price or not cost:
                    continue
                if t.get("exit") == "sold":      # sold before the end: its "result" is how it counted, not the round
                    continue
                beat, at = num(t.get("beat")), num(t.get("coin_at_bet"))
                move = None if beat is None or at is None else (at - beat) * (1 if t["side"] == "up" else -1)
                won = t["side"] == t["result"]
                fee = num(t.get("fee")) or 0.0
                rows.append({"bot": d.name, "name": c.get("bot_name") or d.name, "net": tf.stem.split("-", 1)[1],
                             "side": t["side"], "won": won, "price": price, "cost": cost, "fee": fee,
                             "slip": num(t.get("slippage")) or 0.0, "pnl": num(t.get("pnl")) or 0.0,
                             "step": int(num(t.get("step")) or 1), "placed": t.get("placed") or t.get("time", ""),
                             "round": t.get("round", ""), "left": num(t.get("bet_left")), "move": move,
                             "roi": ((1 - price) / price if won else -1.0) - fee / cost})
    return rows


def once(rows):
    seen = {}
    for r in sorted(rows, key=lambda r: r["placed"]):
        seen.setdefault((r["round"], r["side"]), r)
    return list(seen.values())


def line(label, x):
    if not x:
        return f"{label:44} none"
    n = len(x)
    w = sum(r["won"] for r in x) / n
    p = sum(r["price"] for r in x) / n
    roi = sum(r["roi"] for r in x) / n
    return (f"{label:44} n={n:6}  win {w * 100:5.1f}% ±{(w * (1 - w) / n) ** .5 * 100:4.1f}  avgP {p:.2f}  "
            f"edge {(w - p) * 100:+5.1f}  ROI {roi * 100:+5.1f}%  net ${sum(r['pnl'] for r in x):+,.0f}")


def table(title, rows, key, minn=30):
    g = defaultdict(list)
    for r in rows:
        k = key(r)
        if k is not None:
            g[k].append(r)
    print(f"\n## {title}")
    for k in sorted(g):
        if len(g[k]) >= minn:
            print(line(f"  {k}", g[k]))


def move_bucket(m):
    if m is None:
        return None
    for lim, lab in [(-20, "a: < -20 (against us)"), (0, "b: -20..0"), (5, "c: 0..5"), (10, "d: 5..10"),
                     (20, "e: 10..20"), (40, "f: 20..40"), (80, "g: 40..80")]:
        if m < lim:
            return lab
    return "h: 80+"


def main():
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "hosted/users/1/profiles")
    R = load(folder)
    print(f"{len(R)} bets, {len({r['round'] for r in R})} rounds, {len({r['bot'] for r in R})} bots, "
          f"{min(r['placed'] for r in R)[:10]} .. {max(r['placed'] for r in R)[:10]}")
    table("By network", R, lambda r: r["net"])
    table("By price paid (once per round)", once(R), lambda r: f"{int(r['price'] * 20) / 20:.2f}")
    table("By BTC move toward our side at bet, $ (once)", once(R), lambda r: move_bucket(r["move"]))
    table("By time left when bought, s (once)", once(R),
          lambda r: None if r["left"] is None else f"{int(r['left'] // 60) * 60:03d}-{int(r['left'] // 60) * 60 + 59}")
    table("By step (martingale: does a bet after losses win more? it shouldn't)", R, lambda r: min(r["step"], 8))
    table("By side (once)", once(R), lambda r: r["side"])
    print("\n## Rules tried (once per round)")
    m20 = [r for r in R if r["move"] is not None and r["move"] >= 20]
    for lab, f in [
        ("AI Recommend: move>=20, 0.55-0.75, 180-240s", lambda r: 0.55 <= r["price"] <= 0.75 and r["left"] is not None and 180 <= r["left"] <= 240),
        ("move>=20, 0.45-0.55, 240-300s (early move)", lambda r: 0.45 <= r["price"] < 0.55 and r["left"] is not None and r["left"] >= 240),
        ("move>=20, 0.55-0.75, 240-300s", lambda r: 0.55 <= r["price"] <= 0.75 and r["left"] is not None and r["left"] >= 240),
        ("move>=20, 0.75-0.92", lambda r: 0.75 <= r["price"] < 0.92),
        ("move>=20, 0.90+", lambda r: r["price"] >= 0.9)]:
        print(line(lab, once([r for r in m20 if f(r)])))
    print(line("price 0.45-0.55 any move (coin flip)", once([r for r in R if 0.45 <= r["price"] < 0.55])))
    lv = [r for r in R if r["net"] == "live"]
    if lv:
        print(f"\n## Live costs: staked ${sum(r['cost'] for r in lv):,.0f}, fees ${sum(r['fee'] for r in lv):,.0f} "
              f"({sum(r['fee'] for r in lv) / sum(r['cost'] for r in lv) * 100:.1f}%), slippage ${sum(r['slip'] for r in lv):,.0f}")
    ends = sum(1 for d in folder.iterdir() if (d / "config.json").exists() for e in read_events(d) if e.get("kind") == "ladder_end")
    print(f"Ladder ends logged: {ends}")
    per = defaultdict(float)
    for r in R:
        per[(r["name"], r["net"])] += r["pnl"]
    print(f"Bots in profit: {sum(v > 0 for v in per.values())} of {len(per)}; total net ${sum(per.values()):+,.0f}")


if __name__ == "__main__":
    main()
