"""The Statistics tile's details (bot page, click a row): wins / losses broken down, held time, rounds bet in,
entry times, ladder ends and recovery cycles, worked out from the bot's History (trades CSV) and events.

Everything counts the bets since the last Reset (`since`, unix), like the tile, except "all" totals. Bets are
numbered like History's # column: 1 = the oldest bet in the file."""
from __future__ import annotations

from collections import Counter
from typing import Optional

from .charts import jst_unix


def _f(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _group(rows: list[dict], key) -> list[dict]:
    """[{key, bets, wins, win_pct, avg_price, edge, net, staked}] for rows grouped by key(row), keys sorted."""
    out: dict = {}
    for r in rows:
        k = key(r)
        if k is None:
            continue
        g = out.setdefault(k, {"key": k, "bets": 0, "wins": 0, "price": 0.0, "net": 0.0, "staked": 0.0})
        g["bets"] += 1
        g["wins"] += r["won"]
        g["price"] += r["price"]
        g["net"] += r["pnl"]
        g["staked"] += r["cost"]
    res = []
    for k in sorted(out):
        g = out[k]
        n = g["bets"]
        avg = g.pop("price") / n
        res.append({**g, "win_pct": round(g["wins"] / n * 100, 1), "avg_price": round(avg, 3),
                    "edge": round((g["wins"] / n - avg) * 100, 1), "net": round(g["net"], 2),
                    "staked": round(g["staked"], 2)})
    return res


def _streaks(rows: list[dict], won: bool) -> tuple[list[dict], Optional[dict]]:
    """Runs of wins (won=True) or losses in a row: ([{len, count}], the longest run {len, from, to, start, end, net})."""
    runs, cur = [], []
    for r in rows + [None]:
        if r is not None and r["won"] == won:
            cur.append(r)
            continue
        if cur:
            runs.append(cur)
        cur = []
    dist = Counter(len(x) for x in runs)
    best = max(runs, key=len, default=None)       # the first of the longest
    longest = None if not best else {"len": len(best), "from": best[0]["no"], "to": best[-1]["no"],
                                     "start": best[0]["placed"], "end": best[-1]["time"],
                                     "net": round(sum(r["pnl"] for r in best), 2)}
    return [{"len": k, "count": dist[k]} for k in sorted(dist)], longest


def _recover_at(events: list[dict], current: int):
    """Recover over N as it was when a bet was placed: from the Settings events "Recover over (wins) 2 → 1"
    (the setting changes over time); the current value after the last change or with none logged."""
    import re
    changes = []
    for e in events:
        m = re.search(r"Recover over \(wins\) (\d+) → (\d+)", str(e.get("text", ""))) if e.get("kind") == "settings" else None
        if m:
            changes.append((e.get("time", ""), int(m.group(1)), int(m.group(2))))

    def at(when: str) -> int:
        for t, old, _new in changes:
            if when < t:
                return old
        return current
    return at


def _cycles(rows: list[dict], ends_at: list[str], recover_wins) -> tuple[list[dict], Optional[dict]]:
    """Recovery cycles, like the engine's Ladder.longest and History's *N: a loss starts (or grows) one; with Recover
    over N wins the N-th win in a row since the last loss ends it; a ladder end cuts it off ("ended").
    ([{from, to, bets, losses, wins, top_step, max_cost, staked, net, start, end, ended}], the open cycle or None)."""
    n_at = recover_wins if callable(recover_wins) else (lambda _w, n=recover_wins: n)
    out, cur, left, k = [], [], 0, 0

    def close(ended: bool):
        nonlocal cur, left
        if cur:
            out.append({"from": cur[0]["no"], "to": cur[-1]["no"], "bets": len(cur),
                        "losses": sum(not r["won"] for r in cur), "wins": sum(r["won"] for r in cur),
                        "top_step": max(r["step"] for r in cur), "max_cost": round(max(r["cost"] for r in cur), 2),
                        "staked": round(sum(r["cost"] for r in cur), 2), "net": round(sum(r["pnl"] for r in cur), 2),
                        "start": cur[0]["placed"], "end": cur[-1]["time"], "ended": ended})
        cur, left = [], 0

    for r in rows:
        while k < len(ends_at) and ends_at[k] < r["time"]:      # a ladder end before this bet settled
            close(True)
            k += 1
        if not r["won"]:
            cur.append(r)
            left = 0
        elif cur:
            cur.append(r)
            left = (left or max(1, int(n_at(r["placed"]) or 1))) - 1
            if left <= 0:
                close(False)
    if k < len(ends_at):
        close(True)
    open_cycle = None
    if cur:
        open_cycle = {"from": cur[0]["no"], "to": cur[-1]["no"], "bets": len(cur),
                      "losses": sum(not r["won"] for r in cur), "net": round(sum(r["pnl"] for r in cur), 2),
                      "start": cur[0]["placed"]}
    return out, open_cycle


def stats_detail(trades: list[dict], events: list[dict], since: float, recover_wins: int = 1,
                 round_len: int = 300, now: Optional[float] = None, held_secs: Optional[float] = None,
                 held_rounds: Optional[int] = None) -> dict:
    """trades: History rows oldest first, with with_gaps()' "missed" and "bet_left"; events: read_events().
    held_secs / held_rounds: the bot's running time and the rounds it ran in since `since` (stopped time not
    counted, Ladder.held_secs); None = all the time since `since`."""
    import time as _t
    now = now or _t.time()
    all_rows = []
    for i, t in enumerate(trades, 1):
        if t.get("result") not in ("up", "down"):
            continue
        all_rows.append({"no": i, "side": t.get("side", ""), "won": t.get("side") == t.get("result"),
                         "step": int(_f(t.get("step"), 1)), "price": _f(t.get("price")), "cost": _f(t.get("cost")),
                         "pnl": _f(t.get("pnl")), "placed": t.get("placed") or t.get("time", ""),
                         "time": t.get("time", ""), "missed": t.get("missed"), "left": t.get("bet_left"),
                         "round": t.get("round", "")})
    rows = [r for r in all_rows if not since or (jst_unix(r["placed"]) or 0) >= since - 1]
    wins = sum(r["won"] for r in rows)

    # --- wins / losses
    win_runs, win_best = _streaks(rows, True)
    loss_runs, loss_best = _streaks(rows, False)
    bucket = lambda r: round(int(r["price"] * 20 + 1e-9) / 20, 2)            # 0.05 wide: 0.65 = 0.65-0.70
    hour = lambda r: int(r["placed"][11:13]) if len(r["placed"]) >= 13 else None
    wl = {"all": {"bets": len(all_rows), "wins": sum(r["won"] for r in all_rows)},
          "since": {"bets": len(rows), "wins": wins},
          "staked": round(sum(r["cost"] for r in rows), 2), "net": round(sum(r["pnl"] for r in rows), 2),
          "by_side": _group(rows, lambda r: r["side"]), "by_step": _group(rows, lambda r: r["step"]),
          "by_price": _group(rows, bucket), "by_hour": _group(rows, hour),
          "win_runs": win_runs, "win_best": win_best, "loss_runs": loss_runs, "loss_best": loss_best}

    # --- held: since when, resets, bets per day
    resets = [e for e in events if e.get("kind") in ("reset", "paper_reset")]
    held = {"since": since or None,
            "secs": round(held_secs) if held_secs is not None else (round(now - since) if since else None),
            "first": rows[0]["placed"] if rows else None, "last": rows[-1]["placed"] if rows else None,
            "resets": [{"time": e.get("time", ""), "text": e.get("text", "")} for e in resets[-20:]],
            "by_day": _group(rows, lambda r: r["placed"][:10] or None)}

    # --- bet in: rounds since, gaps between bets
    rounds = held_rounds if held_rounds is not None else (int((now - since) // round_len) + 1 if since else None)
    if rounds is not None:
        rounds = max(rounds, len(rows))
    gaps = [int(r["missed"]) for r in rows[1:] if str(r["missed"] or "").isdigit()]
    gap_rows = [r for r in rows[1:] if str(r["missed"] or "").isdigit()]
    big = max(gap_rows, key=lambda r: int(r["missed"]), default=None)
    dist = Counter(gaps)
    no_gap = max(0, len(rows) - 1 - len(gaps))                                    # back-to-back rounds
    bet_in = {"rounds": rounds, "bets": len(rows), "missed": sum(gaps),
              "gaps": ([{"len": 0, "count": no_gap}] if no_gap else []) + [{"len": k, "count": dist[k]} for k in sorted(dist)],
              "longest_gap": None if not big else {"len": int(big["missed"]), "before": big["no"], "at": big["placed"]}}

    # --- entry: time left when bought
    timed = [r for r in rows if r["left"] not in ("", None)]
    for r in timed:
        r["left_s"] = _f(r["left"])
    step_s = 30 if round_len <= 300 else 60
    entry = {"bets": len(timed),
             "avg_left": round(sum(r["left_s"] for r in timed) / len(timed)) if timed else None,
             "round_len": round_len, "bucket": step_s,
             "by_left": _group(timed, lambda r: int(r["left_s"] // step_s) * step_s),
             "earliest": None, "latest": None}
    if timed:
        e, l = max(timed, key=lambda r: r["left_s"]), min(timed, key=lambda r: r["left_s"])
        entry["earliest"] = {"no": e["no"], "left": round(e["left_s"]), "at": e["placed"]}
        entry["latest"] = {"no": l["no"], "left": round(l["left_s"]), "at": l["placed"]}

    # --- ladder ends and cycles
    start_txt = ""
    if since:
        import time as t2
        start_txt = t2.strftime("%Y-%m-%d %H:%M:%S", t2.gmtime(since + 9 * 3600))
    ends_ev = [e for e in events if e.get("kind") == "ladder_end" and e.get("time", "") >= start_txt]
    cycles, open_cycle = _cycles(rows, [e["time"] for e in ends_ev], _recover_at(events, max(1, int(recover_wins or 1))))
    done = [c for c in cycles if not c["ended"]]
    cut = [c for c in cycles if c["ended"]]
    lens = Counter(c["bets"] for c in done)
    ends = []
    for i, e in enumerate(ends_ev):
        c = next((c for c in cut if c["end"] <= e["time"] and not any(c is x["cycle"] for x in ends)), None)
        ends.append({"time": e["time"], "text": e.get("text", ""), "cycle": c})
    ladder = {"recover_wins": max(1, int(recover_wins or 1)), "cycles": len(done),
              "lens": [{"len": k, "count": lens[k]} for k in sorted(lens)],
              "top": sorted(done, key=lambda c: (-c["bets"], c["from"]))[:10],
              "open": open_cycle,
              "avg_bets": round(sum(c["bets"] for c in done) / len(done), 1) if done else None,
              "deepest_step": max((c["top_step"] for c in done), default=None),
              "biggest_bet": max((c["max_cost"] for c in done), default=None)}
    return {"wl": wl, "held": held, "bet_in": bet_in, "entry": entry,
            "ends": {"count": len(ends_ev), "list": ends, "lost": round(sum(c["net"] for c in cut), 2)},
            "ladder": ladder}
