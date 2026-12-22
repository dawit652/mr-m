#!/usr/bin/env python3
"""Melbet football: every league and match, kickoff times, odds, live scores,
results and settlement.

  python3 football.py leagues                     every football league, pre-match and live
  python3 football.py fixtures                    every upcoming match: kickoff + main odds
  python3 football.py live                        live matches: minute, score, odds
  python3 football.py odds 777091545 --subgames   every market of one match (+ halves, corners)
  python3 football.py results --date 2026-12-21   finished matches: 90 min, half-time, corners
  python3 football.py collect --full              save every match and price to football.db
  python3 football.py settle                      fetch results and settle the saved prices
  python3 football.py run                         keep collecting and settling until stopped
  python3 football.py status                      is run working? its last collect and settle

Everything Melbet lists is included; --real-only leaves out simulated and
special-bet formats. --json prints machine-readable output. Times are shown in
--tz (default Africa/Addis_Ababa).
"""
import _thread
import argparse
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

import melbet
from melbet import Odd, settle, payout

# Not real football, recognised by name: short formats, eSports/virtual, and
# special bets (combined "Home v Away" games, "Team A/Team B", "Toronto+").
SPECIAL = re.compile(r"Short Football|\b\dx\d\b|Alternative Matches|Statistics Round|Specials"
                     r"|eSports|eComp|Virtual|FIFA \d|FC \d\d\.|Volta|Subsoccer|Student League"
                     r"|Regional League\. W|Esoccer|\bSRL\b|Team vs Player|\+\s*$", re.I)
SPECIAL_TEAM = re.compile(r"/|\+\s*$|\((?:\dx\d|sub)\)\s*$", re.I)


def is_special(m):
    return bool(SPECIAL.search(m.league) or (m.home, m.away) == ("Home", "Away")
                or SPECIAL_TEAM.search(m.home) or SPECIAL_TEAM.search(m.away))


def league_regex(args):
    """--real-only and --league as one regex on league names (None: every league)."""
    rx = f"^(?!.*({SPECIAL.pattern}))" if args.real_only else ""
    if args.league:
        rx += f"(?=.*({args.league}))"
    return rx or None


def keep(m, args):
    """m is a Match or Result."""
    if args.real_only and is_special(m):
        return False
    return keep_league(m.league, args)


def keep_league(name, args):
    rx = league_regex(args)
    return not rx or bool(re.search(rx, name, re.I))


def when(dt, tz):
    return dt.astimezone(tz).strftime("%a %d %b %H:%M")


def p(o):
    return o.shown if o else "-"


def pair(t):
    return f"{t[0]}:{t[1]}" if t else ""


def main_total(m):
    """The total line whose over/under prices are closest to even."""
    pairs = [(o, m.price(10, o.line or 0, 17)) for o in m.odds if (o.group, o.type) == (17, 9)]
    pairs = [(o, u) for o, u in pairs if u]
    return min(pairs, key=lambda ou: abs(ou[0].price - ou[1].price), default=(None, None))


def dump(rows):
    json.dump(rows, sys.stdout, indent=1, ensure_ascii=False, default=str)
    print()


def report_coverage(api):
    """How many games were fetched, against Melbet's summary counts, and what failed (on stderr)."""
    cov = api.coverage
    if cov:
        fetched, counted = sum(c["fetched"] for c in cov), sum(c["counted"] for c in cov)
        extra = sum(c["listing_only"] for c in cov)
        listed = sum(c.get("listing", True) for c in cov)
        how = ("every game in each league's price list and full listing" if listed == len(cov) else
               "every game in the price lists, which were complete" if not listed else
               f"every game in each league's price list, and in the full listing for the {listed} leagues "
               f"whose list wasn't evidently complete")
        print(f"coverage: {fetched} games in {len(cov)} leagues ({how}; {extra} were only in the full listing). "
              f"Melbet's summary counts add up to {counted}.", file=sys.stderr)
        off = [c for c in cov if c["counted"] != c["fetched"]]
        if off:
            print("  summary count differs (it lags behind new and starting games) for: "
                  + ", ".join(f"{c['league']} {c['fetched']} vs {c['counted']}" for c in off[:12])
                  + (f" and {len(off) - 12} more" if len(off) > 12 else ""), file=sys.stderr)
    report_failures(api)


def report_failures(api):
    if api.malformed:
        print(f"skipped {api.malformed} games or results that came in a shape that couldn't be read",
              file=sys.stderr)
    if api.failed:
        print(f"INCOMPLETE: {len(api.failed)} leagues could not be fetched (Melbet kept failing):\n  "
              + "\n  ".join(api.failed[:10]), file=sys.stderr)


# --- commands ----------------------------------------------------------------

def cmd_leagues(api, args):
    rows = {}
    for live in (False, True):
        for lg in api.leagues(live):
            r = rows.setdefault(lg["LI"], dict(id=lg["LI"], name=lg["L"], prematch=0, live=0))
            r["live" if live else "prematch"] = lg.get("GC", 0)
    rows = sorted((r for r in rows.values() if keep_league(r["name"], args)), key=lambda r: r["name"])
    if args.json:
        return dump(rows)
    print(f"{'ID':10} {'League':60} {'Pre-match':>9} {'Live':>5}")
    for r in rows:
        print(f"{r['id']:<10} {r['name'][:60]:60} {r['prematch']:>9} {r['live']:>5}")
    print(f"\n{len(rows)} leagues. Melbet counts {sum(r['prematch'] for r in rows)} pre-match and "
          f"{sum(r['live'] for r in rows)} live matches (fixtures and live fetch them all)")


def cmd_fixtures(api, args):
    games = [m for m in api.matches(hours=args.hours, league_filter=league_regex(args)) if keep(m, args)]
    report_coverage(api)
    if args.json:
        dump([m.as_dict(args.tz) for m in games])
        return 1 if api.failed else 0
    tzn = datetime.now(args.tz).tzname()
    print(f"{'Kickoff (' + tzn + ')':17} {'ID':10} {'League':32} {'Match':44} "
          f"{'1':>6} {'X':>6} {'2':>6}  {'Over/Under':17} BTTS Y/N")
    for m in games:
        over, under = main_total(m)
        total = f"{over.line:g}: {p(over)}/{p(under)}" if over else "-"
        btts = f"{p(m.price(180))}/{p(m.price(181))}" if m.price(180) else "-"
        print(f"{when(m.kickoff, args.tz):17} {m.id:<10} {m.league[:32]:32} "
              f"{(m.home + ' v ' + m.away)[:44]:44} {p(m.price(1)):>6} {p(m.price(2)):>6} "
              f"{p(m.price(3)):>6}  {total:17} {btts}")
    span = f"kicking off in the next {args.hours:g} h" if args.hours else "upcoming"
    print(f"\n{len(games)} matches {span}")
    return 1 if api.failed else 0


def cmd_live(api, args):
    games = [m for m in api.matches(live=True, league_filter=league_regex(args)) if keep(m, args)]
    report_coverage(api)
    if args.json:
        dump([m.as_dict(args.tz) for m in games])
        return 1 if api.failed else 0
    print(f"{'Minute':11} {'ID':10} {'League':32} {'Score':62} {'Period':10} {'1':>6} {'X':>6} {'2':>6}")
    for m in sorted(games, key=lambda m: (not m.period, m.league)):
        h, a = m.score or (0, 0)
        score = f"{m.home} {h}:{a} {m.away}" if m.period else f"{m.home} v {m.away}"
        if m.half_time:
            score += f" (HT {pair(m.half_time)})"
        if m.red_cards and any(m.red_cards):
            score += f" [red {pair(m.red_cards)}]"
        minute = "not started" if not m.period else "in play" if not m.minute[:1].isdigit() else m.minute
        print(f"{minute:11} {m.id:<10} {m.league[:32]:32} {score[:62]:62} {m.period[:10]:10} "
              f"{p(m.price(1)):>6} {p(m.price(2)):>6} {p(m.price(3)):>6}")
    print(f"\n{len(games)} live matches")
    return 1 if api.failed else 0


def print_markets(odds, indent="  "):
    verified, other = {}, {}
    for o in odds:
        (verified if o.settleable else other).setdefault(o.group, []).append(o)
    for g, os_ in verified.items():
        print(f"{indent}{melbet.MARKETS[g]:20} " + "  ".join(f"{o.pick} @ {o.shown}" for o in os_))
    if other:
        print(f"{indent}Not verified: {sum(map(len, other.values()))} prices in {len(other)} groups "
              f"(raw codes, never settled automatically)")
        for g, os_ in other.items():
            print(f"{indent}  G{g:<6} " + "  ".join(f"{o.pick} @ {o.shown}" for o in os_))


def cmd_odds(api, args):
    live = args.live
    found = api.game(args.id, live=live)
    if not found and not live:
        live, found = True, api.game(args.id, live=True)
    if not found:
        sys.exit(f"match {args.id} is not in the pre-match or live feed")
    m, subs = found
    parts = []
    if args.subgames:
        for sg in subs:
            sub = api.game(sg["id"], live=live, expected=sg["prices"])
            parts.append((sg, sub[0].odds if sub else []))
    if args.json:
        return dump(dict(m.as_dict(args.tz),
                         sub_games=[dict(sg, odds=[o.as_dict() for o in odds]) for sg, odds in parts]
                         or subs))
    print(f"{m.home} v {m.away}  |  {when(m.kickoff, args.tz)} {datetime.now(args.tz).tzname()}  |  {m.league}")
    if m.score:
        print(f"LIVE {pair(m.score)}  {m.period} {m.minute}")
    settleable = sum(o.settleable for o in m.odds)
    print(f"{len(m.odds)} prices open (Melbet counts {m.prices_expected}, suspended ones included); "
          f"{settleable} in verified markets")
    print_markets(m.odds)
    for sg, odds in parts:
        note = "" if sg["scope"] in melbet.SCOPES.values() else " (this sub-game is never settled automatically)"
        print(f"\n[{sg['scope']}] sub-game {sg['id']}: {len(odds)} prices{note}")
        print_markets(odds)
    if subs and not parts:
        print("Sub-games (add --subgames to list them): "
              + ", ".join(f"{s['id']} {s['scope']}" for s in subs))


def cmd_results(api, args):
    day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=args.tz) if args.date \
        else datetime.now(args.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    res = [r for r in api.results(int(day.timestamp()), league_filter=league_regex(args)) if keep(r, args)]
    report_failures(api)
    if args.json:
        dump([r.as_dict(args.tz) for r in res])
        return 1 if api.failed else 0
    tzn = datetime.now(args.tz).tzname()
    print(f"{'Kickoff (' + tzn + ')':17} {'ID':10} {'League':32} {'Result (90 min)':50} "
          f"{'HT':6} {'Corners':7} Note")
    for r in res:
        ft = r.full_time or ("?", "?")
        note = [r.status] if r.status else []
        if len(r.periods) > 2:
            note.append(f"after ET {pair(tuple(map(sum, zip(*r.periods[:3]))))}")
        if r.penalties:
            note.append(f"pens {pair(r.penalties)}")
        print(f"{when(r.kickoff, args.tz):17} {r.id:<10} {r.league[:32]:32} "
              f"{(r.home + ' ' + pair(ft) + ' ' + r.away)[:50]:50} "
              f"{pair(r.half_time):6} {pair(r.score_for('corners')):7} {', '.join(note)}")
    print(f"\n{len(res)} finished matches on {day:%Y-%m-%d} ({tzn} day)")
    return 1 if api.failed else 0


# --- database ----------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
  id INTEGER PRIMARY KEY, league_id INTEGER, league TEXT, home TEXT, away TEXT,
  kickoff INTEGER,                    -- unix seconds, UTC
  status TEXT DEFAULT 'pending',      -- pending | finished | canceled | check | no-result
  score TEXT, full_time TEXT, half_time TEXT, corners TEXT, note TEXT, settled_at INTEGER,
  result_id INTEGER,                  -- the result's id: usually the same, but a live match can get a new one
  seen_at INTEGER,                    -- when the feed last listed it
  priced_at INTEGER,                  -- when its main prices were last fetched
  full_at INTEGER,                    -- when every market was last fetched (collect --full)
  checked_at INTEGER,                 -- when settle last looked for its result
  withdrawn_at INTEGER);              -- when Melbet was found to have taken it down before kickoff
CREATE TABLE IF NOT EXISTS odds (
  match_id INTEGER, scope TEXT,       -- match | 1st half | 2nd half | corners | ...
  grp INTEGER, type INTEGER, line REAL, price REAL, price_text TEXT,
  market TEXT, pick TEXT, first_seen INTEGER, updated_at INTEGER,
  outcome TEXT,  -- won | lost | void | half-won | half-lost | unsupported | no-data | check
  PRIMARY KEY (match_id, scope, grp, type, line));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);   -- what `run` is doing, for `status`
CREATE INDEX IF NOT EXISTS matches_by_status ON matches(status, kickoff);
"""
ADDED_COLUMNS = ("result_id", "seen_at", "priced_at", "full_at", "checked_at", "withdrawn_at")   # since 1.0
# odds keeps every price seen, as settle needs them; Melbet withdraws some (a handicap line
# moves, a market closes). These are the ones still on offer when their match was last looked at.
CURRENT_ODDS = """CREATE VIEW IF NOT EXISTS current_odds AS
  SELECT o.* FROM odds o JOIN matches m ON m.id = o.match_id
  WHERE m.withdrawn_at IS NULL AND o.updated_at >= coalesce(m.full_at, m.priced_at, 0)"""


def db_open(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    db = sqlite3.connect(path, timeout=60)     # another command may be writing: wait for it
    try:
        return db_prepare(db, path)
    except BaseException:
        db.close()                             # Windows can't move a file aside while it is open
        raise


def db_prepare(db, path):
    # WAL: reading (status, ...) never waits for run's writes. A crash loses nothing that was
    # written; a power cut can undo the last few writes. Neither damages the file.
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    cols = {r[1] for r in db.execute("PRAGMA table_info(odds)")}
    if cols and "scope" not in cols:
        sys.exit(f"{path} was made by an older version of this tool: move it away or use --db")
    db.executescript(SCHEMA)
    have = {r[1] for r in db.execute("PRAGMA table_info(matches)")}
    for col in ADDED_COLUMNS:
        if col not in have:
            db.execute(f"ALTER TABLE matches ADD COLUMN {col} INTEGER")
    db.execute(CURRENT_ODDS)
    db.commit()
    return db


def meta_get(db, key, default=None):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def meta_set(db, key, value):
    db.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value)))


# --- collect ------------------------------------------------------------------

# In `run`, how long a match's prices may age before collect fetches them one by one again
# (every market with --full, and the main prices of games past a league list's 50), by time to
# kickoff: (kicking off within, seconds). The league lists' prices are fetched every round.
REFRESH = ((3 * 3600, 0), (24 * 3600, 3600), (None, 4 * 3600))


def refresh_due(now, kickoff, last, tiers=REFRESH):
    to_go = kickoff - now
    for within, every in tiers:
        if within is None or to_go < within:
            return last is None or now - last >= every
    return True


def full_queue(games, last, now):
    """The matches due for every market, most urgent first: those kicking off within 3 hours,
    soonest first, then the others, those whose prices have waited longest first."""
    soon = REFRESH[0][0]

    def order(m):
        ko = m.kickoff.timestamp()
        return (0, ko) if ko - now < soon else (1, last.get(m.id) or 0)
    return sorted((m for m in games if refresh_due(now, int(m.kickoff.timestamp()), last.get(m.id))), key=order)


def save_prices(db, match_id, rows, now):
    db.executemany("""INSERT INTO odds(match_id, scope, grp, type, line, price, price_text, market, pick,
                      first_seen, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(match_id, scope, grp, type, line) DO UPDATE
                      SET price=excluded.price, price_text=excluded.price_text,
                      updated_at=excluded.updated_at WHERE outcome IS NULL""",
                   [(match_id, scope, o.group, o.type, o.line or 0.0, o.price, o.shown, o.market, o.pick, now, now)
                    for scope, o in rows])
    return len(rows)


def save_games(db, games, now, beat=lambda expect=0.0: None):
    """Matches, with the prices that came with them in the league lists."""
    n = 0
    for i, m in enumerate(games, 1):
        db.execute("""INSERT INTO matches(id, league_id, league, home, away, kickoff, seen_at, priced_at)
                      VALUES(?,?,?,?,?,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET league=excluded.league, home=excluded.home,
                      away=excluded.away, kickoff=excluded.kickoff, seen_at=excluded.seen_at, withdrawn_at=NULL,
                      priced_at=coalesce(excluded.priced_at, priced_at) WHERE status='pending'""",
                   (m.id, m.league_id, m.league, m.home, m.away, int(m.kickoff.timestamp()), now,
                    now if m.priced else None))
        n += save_prices(db, m.id, [("match", o) for o in m.odds], now)
        if i % 200 == 0:
            db.commit()
            beat(60)
    db.commit()
    return n


def check_unlisted(db, api, args, now, limit=60):
    """Look up the saved upcoming matches that this round didn't list. Melbet takes matches down,
    often to list them again at once under a new id (11 in five minutes, once): those are marked
    withdrawn, so that they don't count as upcoming twice. settle still settles their prices,
    from the same match's result. One whose page is still there has only moved, e.g. past
    --hours: its kickoff is updated. Returns how many were withdrawn."""
    unlisted = """FROM matches m WHERE status='pending' AND withdrawn_at IS NULL AND coalesce(seen_at, 0) < ?
                  AND kickoff > ? AND kickoff <= ?"""     # just before kickoff, a match moves to the live feed
    span = (now, int(time.time()) + 900, now + args.hours * 3600 if args.hours else 2 ** 62)
    # listed under another id in this very round: replaced, even if its old page is still there
    gone = db.execute(f"""UPDATE matches SET withdrawn_at=? WHERE id IN (SELECT id {unlisted} AND EXISTS (
                          SELECT 1 FROM matches n WHERE n.league_id=m.league_id AND n.kickoff=m.kickoff
                          AND n.home=m.home AND n.away=m.away AND n.id != m.id AND n.seen_at=?))""",
                      (now, *span, now)).rowcount
    rows = db.execute(f"SELECT id, league_id, league, home, away {unlisted} ORDER BY kickoff", span).fetchall()
    rows = [r for r in rows if keep(melbet.Match(r[0], r[2] or "", r[1], r[3] or "", r[4] or "", None), args)]
    for mid, *_ in rows[:limit]:                    # any others: next round
        try:
            found = api.game(mid, main_only=True)
        except Exception:                           # not known: ask again next round
            break
        if found:
            save_games(db, [found[0]], now)
        else:
            db.execute("UPDATE matches SET withdrawn_at=? WHERE id=?", (now, mid))
            gone += 1
    db.commit()
    return gone


def full_markets(api, m, live):
    """Every market of a match and of its halves and corners sub-games, as (scope, Odd) pairs;
    None if the feed no longer has the match."""
    found = api.game(m.id, live=live, expected=m.prices_expected)
    if not found:
        return None
    rows = [("match", o) for o in found[0].odds]
    for sg in found[1]:
        if sg["scope"] in melbet.SCOPES.values():   # players' stats, cards, ...: can't be settled, see `odds --subgames`
            sub = api.game(sg["id"], live=live, expected=sg["prices"])
            rows += [(sg["scope"], o) for o in (sub[0].odds if sub else [])]
    return rows


def cmd_collect(api, args):
    with closing(db_open(args.db)) as db:
        return collect(api, args, db)


def collect(api, args, db):
    tiered = getattr(args, "tiered", False)    # from `run`: refresh by time to kickoff, within a time budget
    now = int(time.time())
    fresh = frozenset()
    if tiered:
        fresh = frozenset(mid for mid, ko, at in db.execute(
            "SELECT id, kickoff, priced_at FROM matches WHERE status='pending' AND kickoff > ?", (now,))
            if not refresh_due(now, ko, at))
    games = api.matches(live=args.live, hours=None if args.live else args.hours, league_filter=league_regex(args),
                        thorough=getattr(args, "thorough", True), fresh=fresh)
    games = [m for m in games if keep(m, args)]
    report_coverage(api)
    if api.failed and not api.coverage:
        raise melbet.FeedError(f"no league could be fetched: {api.failed[0]}")
    save_games(db, games, now, api.beat)
    gone = 0 if args.live or api.failed else check_unlisted(db, api, args, now)
    done, left, failed = 0, 0, []
    if args.full:
        queue = full_queue(games, dict(db.execute("SELECT id, full_at FROM matches")), now) if tiered else games
        stop_at = time.monotonic() + args.budget if tiered else None
        streak = 0
        for i, m in enumerate(queue, 1):
            if stop_at and time.monotonic() > stop_at:
                left = len(queue) - i + 1
                break
            if i % 25 == 0:
                print(f"  every market: {i}/{len(queue)} matches", file=sys.stderr, flush=True)
            try:
                rows = full_markets(api, m, args.live)
            except Exception as e:       # this match only: the others carry on
                failed.append(f"{m.id} {m.home} v {m.away}: {type(e).__name__}: {e}"[:300])
                streak += 1
                if streak == 5 and i < len(queue):
                    failed.append(f"{len(queue) - i} more matches not tried: Melbet is not answering")
                    break
                continue
            streak = 0
            if rows is not None:
                at = int(time.time())
                save_prices(db, m.id, rows, at)
                db.execute("UPDATE matches SET full_at=?, priced_at=? WHERE id=?", (at, at, m.id))
                db.commit()
                done += 1
    n = db.execute("SELECT count(*) FROM odds WHERE updated_at >= ?", (now,)).fetchone()[0]   # each price once
    args.summary = f"saved {len(games)} matches and {n} prices" + (f", every market of {done}" if args.full else "") \
        + (f"; Melbet withdrew {gone}" if gone else "")
    print(f"{args.summary} to {args.db}"
          + (f"; {left} more are due and follow in the next rounds, soonest kickoff first" if left else ""))
    if failed:
        print(f"{len(failed)} matches were saved without some of their markets (Melbet kept failing); "
              f"the next collect fills them in:\n  " + "\n  ".join(failed[:20]), file=sys.stderr)
    return 1 if failed or api.failed else 0


# --- settle -------------------------------------------------------------------

GIVE_UP = 14 * melbet.DAY    # pending this long after kickoff, with no result: status no-result
# How often settle looks a result up, by time since kickoff: (below, seconds between lookups).
LOOKUPS = ((6 * 3600, 0), (2 * melbet.DAY, 3600), (GIVE_UP, 6 * 3600))
# The same for a settled match whose result lacked a scope's score (a corner count can come late).
LATE_DATA = ((6 * 3600, 0), (melbet.DAY, 3600), (3 * melbet.DAY, 6 * 3600))


def lookup_due(now, kickoff, checked, schedule):
    age = now - kickoff
    for below, every in schedule:
        if age < below:
            return checked is None or now - checked >= every
    return False


def fetch_results(api, matches):
    """Results for (id, league_id, kickoff) triples, per league in 2-day windows (the API maximum).
    Returns the results by id, the ids whose window was fetched, and errors. A league that fails
    is skipped, to be looked up again next time; after three failures in a row the rest wait
    for next time too, as then Melbet itself isn't answering."""
    by_league, results, looked, errors, streak = {}, {}, set(), [], 0
    for mid, lid, ko in matches:
        by_league.setdefault(lid, []).append((ko, mid))
    for lid, items in by_league.items():
        items.sort()
        i = 0
        while i < len(items):
            start = (items[i][0] - 3600) // melbet.HOUR * melbet.HOUR
            window = []
            while i < len(items) and items[i][0] < start + 2 * melbet.DAY:
                window.append(items[i][1])
                i += 1
            if streak >= 3:
                continue
            try:
                for r in api.results(start, days=2, league_id=lid):
                    results[r.id] = r
            except Exception as e:
                errors.append(f"league {lid}: {type(e).__name__}: {e}"[:300])
                streak += 1
                continue
            streak = 0
            looked.update(window)
    return results, looked, errors


def cmd_settle(api, args):
    with closing(db_open(args.db)) as db:
        return settle_saved(api, args, db)


def settle_saved(api, args, db):
    now = int(time.time())
    # pending matches; and, from the last 3 days, those still missing a scope's score (a corner
    # count can come after the score) or, with --recheck, every settled one
    candidates = db.execute("""SELECT id, league_id, kickoff, status, score, note, corners, home, away, checked_at,
                                      EXISTS(SELECT 1 FROM odds WHERE match_id=m.id AND outcome='no-data')
                               FROM matches m WHERE kickoff < ? AND (status='pending' OR kickoff > ?)""",
                            (now - args.after * 60, now - 3 * melbet.DAY)).fetchall()

    def due(row):
        mid, lid, ko, status, *_, checked, no_data = row
        if status == "pending":
            if now - ko >= GIVE_UP:        # a last look before giving up
                return checked is None or checked < ko + GIVE_UP
            return lookup_due(now, ko, checked, LOOKUPS)
        if status == "no-result":
            return False
        return args.recheck or bool(no_data) and lookup_due(now, ko, checked, LATE_DATA)
    rows = [row for row in candidates if due(row)]
    results, looked, errors = fetch_results(api, [row[:3] for row in rows])
    if errors and not looked:
        raise melbet.FeedError(f"no results could be fetched: {errors[0]}")
    # A live match can be given a new id while its result keeps the old one: fall back to
    # the one result with the same league, kickoff and teams.
    by_key = {}
    for r in results.values():
        by_key.setdefault((r.league_id, int(r.kickoff.timestamp()), r.home, r.away), []).append(r)
    found = {}
    for mid, lid, ko, *_, home, away, _, _ in rows:
        same = by_key.get((lid, ko, home, away), [])
        if mid in results or len(same) == 1:
            found[mid] = results.get(mid) or same[0]
    report, corrected, gave_up = [], [], {}
    for mid, _, ko, old_status, old_score, old_note, old_corners, home, away, _, _ in rows:
        api.beat(60)
        r = found.get(mid)
        if not r:
            if old_status == "pending" and mid in looked and now - ko >= GIVE_UP:
                db.execute("UPDATE matches SET status='no-result', note=?, settled_at=? WHERE id=?",
                           ("no result published within 14 days of kickoff", now, mid))
                gave_up[mid] = f"{mid} {home} v {away}"
            continue
        corners = pair(r.score_for("corners")) or None
        if old_status != "pending":
            if (r.score, r.status or None, corners) == (old_score, old_note, old_corners):
                continue
            corrected.append(f"{mid} {r.home} v {r.away}: {old_score or '-'} {old_note or ''} corners "
                             f"{old_corners or '-'} -> {r.score} {r.status} corners {corners or '-'}"
                             .replace("  ", " "))
        status = "canceled" if r.canceled else "check" if r.status else "finished"
        db.execute("""UPDATE matches SET status=?, score=?, full_time=?, half_time=?, corners=?, note=?,
                      settled_at=?, result_id=? WHERE id=?""",
                   (status, r.score, pair(r.full_time) or None, pair(r.half_time) or None,
                    corners, r.status or None, now, r.id, mid))
        prices = []
        for scope, grp, typ, line, price, text, market, pick in db.execute(
                "SELECT scope, grp, type, line, price, price_text, market, pick FROM odds WHERE match_id=?",
                (mid,)).fetchall():
            out = settle(Odd(grp, typ, line, price, text or ""), r, scope)
            db.execute("UPDATE odds SET outcome=? WHERE match_id=? AND scope=? AND grp=? AND type=? AND line=?",
                       (out, mid, scope, grp, typ, line))
            prices.append(dict(scope=scope, market=market, pick=pick, price=price, price_text=text,
                               outcome=out, returns_per_unit=payout(out, price)))
        db.commit()                       # match by match: an interruption loses nothing settled
        report.append((mid, r, prices))
    db.executemany("UPDATE matches SET checked_at=? WHERE id=?", [(now, mid) for mid in looked])
    db.commit()
    waiting = [row for row in candidates if row[3] == "pending" and row[0] not in found and row[0] not in gave_up]
    old = sum(now - row[2] > 2 * melbet.DAY for row in waiting)
    n = len(report) - len(corrected)
    args.summary = f"settled {n} matches, {len(waiting)} waiting for a result"
    if args.json:
        dump([dict(r.as_dict(args.tz), match_id=mid, prices=s) for mid, r, s in report])
    else:
        for mid, r, prices in report:
            extra = [f"HT {pair(r.half_time)}"] if r.half_time else []
            if r.score_for("corners"):
                extra.append(f"corners {pair(r.score_for('corners'))}")
            head = f"{r.home} {pair(r.full_time)} {r.away}" + (f" ({', '.join(extra)})" if extra else "")
            print(f"{mid}  {head}  |  {r.league}" + (f"  |  {r.status}" if r.status else "")
                  + (f"  |  result id {r.id}" if r.id != mid else ""))
            if getattr(args, "brief", False):
                continue
            for scope in dict.fromkeys(x["scope"] for x in prices):
                for outcome in ("won", "half-won", "void", "half-lost", "lost", "check", "no-data", "unsupported"):
                    picks = [f"{x['market']} {x['pick']} @ {x['price_text'] or x['price']}"
                             for x in prices if x["scope"] == scope and x["outcome"] == outcome]
                    if picks:
                        print(f"    {scope:17} {outcome:11} " + ", ".join(picks))
        print(f"{'' if getattr(args, 'brief', False) else chr(10)}settled {n} matches; {len(waiting)} kicked off over {args.after} min ago but have no result yet"
              + (f" ({old} of them for over 2 days: looked up less often now, and given up 14 days after kickoff)"
                 if old else ""))
        if gave_up:
            print(f"{len(gave_up)} given up, with no result 14 days after kickoff (status no-result):\n  "
                  + "\n  ".join(list(gave_up.values())[:20]))
        if args.recheck or corrected:
            print(f"{len(corrected)} settled results changed or gained a corner count since, and were settled again"
                  + "".join(f"\n  {c}" for c in corrected))
    if errors:
        print(f"results could not be fetched for {len(errors)} leagues (Melbet kept failing); they are looked up "
              f"again next time:\n  " + "\n  ".join(errors[:10]), file=sys.stderr)
        return 1
    return 0


def cmd_prune(api, args):
    """`run --keep-days`: forget the matches that kicked off over that many days ago, with their prices."""
    with closing(db_open(args.db)) as db:
        cutoff = int(time.time() - args.keep_days * melbet.DAY)
        old = "SELECT id FROM matches WHERE kickoff < ? AND status != 'pending'"
        api.beat(1800)
        prices = db.execute(f"DELETE FROM odds WHERE match_id IN ({old})", (cutoff,)).rowcount
        matches = db.execute(old.replace("SELECT id", "DELETE"), (cutoff,)).rowcount
        db.commit()
    args.summary = f"removed {matches} matches and {prices} prices from over {args.keep_days:g} days ago"
    print(args.summary)
    return 0


# --- run: a supervisor, a worker and a watchdog ---------------------------------
#
# `run` starts a supervisor, which starts the worker (this program again, with --worker) and
# starts it again whenever it stops: a crash, the watchdog, the computer running out of memory.
# The worker runs the jobs; a job that fails is logged and runs again at its next turn.

WATCHDOG = float(os.environ.get("MELBET_WATCHDOG") or 600)   # seconds without progress: restart
THOROUGH = 3600     # in `run`, every league's full listing is fetched at least this often (seconds)


class Heartbeat:
    """The worker's sign of life: before every wait, it says how long it expects to wait."""

    def __init__(self):
        self.until = time.monotonic()

    def __call__(self, expect=0.0):
        self.until = time.monotonic() + expect


def watchdog(hb, db_path, log, limit=WATCHDOG, interval=30, exit=os._exit, api=None):
    """Restart the worker (exit code 75: the supervisor starts a new one) once it has gone
    `limit` seconds past what it said it would wait: a connection that hangs (a mirror that
    sends a byte now and then never trips the read timeout), a stuck lock, a bug. The next
    worker starts on another mirror. Meanwhile, every `interval` seconds it records for
    `status` that the worker lives, and which mirrors the client knows."""
    while True:
        late = time.monotonic() - hb.until
        stuck = late > limit
        if stuck:
            log(f"no progress for {late / 60:.0f} min" + (f" (on {api.host})" if api else "")
                + ": restarting the worker")
        try:
            with closing(sqlite3.connect(db_path, timeout=5)) as db:
                if stuck and api:
                    meta_set(db, "stuck", dict(base=api.base, at=int(time.time())))
                elif api:
                    meta_set(db, "mirrors", list(api.bases))
                meta_set(db, "alive", int(time.time()))
                db.commit()
        except sqlite3.Error:
            pass
        if stuck:
            exit(75)
            return
        time.sleep(interval)


def watch_supervisor(log, grace=10):
    """The supervisor holds the worker's stdin open and never writes to it: when the input ends,
    the supervisor has stopped, or died, and the worker stops too."""
    try:
        while sys.stdin.buffer.read(1):
            pass
    except (OSError, ValueError, AttributeError):
        return
    log("the supervisor has stopped, or gone: stopping")
    _thread.interrupt_main()
    time.sleep(grace)
    os._exit(0)


_stopping = threading.Event()


def _interrupt(*_):
    """A stop request (Ctrl+C, SIGTERM, the supervisor going): raise KeyboardInterrupt, once.
    A worker being stopped gets more than one request (its supervisor's signal, and the end of
    its input); the later ones must not cut its clean-up short."""
    if not _stopping.is_set():
        _stopping.set()
        raise KeyboardInterrupt


class Job:
    def __init__(self, name, every, run, args, first=0.0):
        self.name, self.every, self.run, self.args = name, every, run, args
        self.next = time.monotonic() + first


def record(path, name, **fields):
    """Note a job's progress in the database's meta table, for `status`. Never fails."""
    try:
        with closing(sqlite3.connect(path, timeout=10)) as db:
            old = meta_get(db, f"job {name}", {})
            if fields.get("ok"):
                fields["ok_at"] = fields.get("finished")
            meta_set(db, f"job {name}", {**old, **fields})
            db.commit()
    except (sqlite3.Error, ValueError, TypeError):
        pass


def is_corrupt(e):
    return isinstance(e, sqlite3.DatabaseError) and \
        any(s in str(e).lower() for s in ("malformed", "not a database", "file is encrypted"))


def quarantine(path, log):
    """Move a database that has become corrupt aside (kept, for sqlite3's .recover), so that the
    next job starts a new one instead of failing forever."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            try:
                os.replace(path + suffix, f"{path}.corrupt-{stamp}{suffix}")
            except OSError as e:
                log(f"could not move {path + suffix} aside: {e}")
                return
    log(f"{path} was corrupt: moved it to {path}.corrupt-{stamp}; carrying on with a new database")


def start_database(path, log):
    """Open the worker's database, moving it aside first if it is corrupt, and note that a
    worker has started. Returns what the last one left: the mirrors it learned, and the one
    it got stuck on."""
    try:
        db = db_open(path)
    except sqlite3.DatabaseError as e:
        if not is_corrupt(e):
            raise
        quarantine(path, log)
        db = db_open(path)
    with closing(db):
        learned, stuck = meta_get(db, "mirrors") or [], meta_get(db, "stuck") or {}
        now = int(time.time())
        for key, job in db.execute("SELECT key, value FROM meta WHERE key LIKE 'job %'").fetchall():
            job = json.loads(job)
            if (job.get("started") or 0) > (job.get("finished") or 0):    # the last worker died during it
                meta_set(db, key, dict(job, finished=now, ok=False, error="interrupted: the worker stopped"))
        meta_set(db, "worker", dict(pid=os.getpid(), started=now, version=melbet.__version__))
        meta_set(db, "alive", now)
        db.commit()
    return learned, stuck


def run_job(job, api, args, log):
    """Run one job; log how it went and record it for `status`. True unless it failed."""
    start, began = time.monotonic(), int(time.time())
    job.next = start + job.every
    job.args.summary = ""
    record(args.db, job.name, started=began)
    log(f"{job.name} started")
    error, code = None, 0
    try:
        code = job.run(api, job.args) or 0
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        log(f"{job.name} failed: {error}")
        if not isinstance(e, (melbet.FeedError, requests.RequestException, sqlite3.OperationalError)):
            traceback.print_exc()           # not the network or a busy database: show where it happened
        if is_corrupt(e):
            quarantine(args.db, log)
            start_database(args.db, log)
            job.next = time.monotonic()     # fill the new one now, not at the next turn
    took = time.monotonic() - start
    if error is None:
        log(f"{job.name} done in {took:.0f} s" + (" (with problems, see above)" if code else ""))
    record(args.db, job.name, started=began, finished=int(time.time()), seconds=round(took),
           ok=error is None, problems=bool(code), error=error, summary=job.args.summary)
    return error is None


def run_worker(api, args, log):
    hb = Heartbeat()
    api.beat = hb
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):     # Ctrl+C, docker stop, systemctl stop: all the same
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    learned, stuck = start_database(args.db, log)
    first = api.base
    api.remember(learned, avoid=stuck.get("base") if time.time() - (stuck.get("at") or 0) < 3600 else None)
    if api.base != first:
        log(f"the last worker got stuck on {urllib.parse.urlsplit(first).netloc}: starting on {api.host}")
    threading.Thread(target=watchdog, args=(hb, args.db, log), kwargs=dict(api=api), daemon=True).start()
    if args.worker:
        threading.Thread(target=watch_supervisor, args=(log,), daemon=True).start()
    every = args.collect_every * 60
    base = dict(vars(args), json=False, live=False, brief=True, recheck=False, summary="")
    jobs = [Job("collect", every, cmd_collect,
                argparse.Namespace(**dict(base, tiered=True, thorough=True, budget=max(120.0, 0.6 * every)))),
            Job("settle", args.settle_every * 60, cmd_settle, argparse.Namespace(**base)),
            Job("recheck", melbet.DAY, cmd_settle, argparse.Namespace(**dict(base, recheck=True)), first=3600)]
    if args.keep_days:
        jobs.append(Job("prune", melbet.DAY, cmd_prune, argparse.Namespace(**base), first=2 * 3600))
    span = f"kicking off within {args.hours:g} h" if args.hours else "upcoming"
    log(f"worker {os.getpid()}: collect every {args.collect_every:g} min ({span} matches"
        f"{', every market' if args.full else ''}), settle every {args.settle_every:g} min, recheck daily"
        f"{f', keep {args.keep_days:g} days' if args.keep_days else ''}; database {os.path.abspath(args.db)}; "
        f"Melbet at {', '.join(api.bases)}")
    collect_job, thorough_at, current = jobs[0], None, None
    try:
        while True:
            for job in jobs:
                if time.monotonic() < job.next:
                    continue
                if job is collect_job:
                    job.args.thorough = thorough_at is None or time.monotonic() - thorough_at >= THOROUGH
                    began = time.monotonic()
                current = job
                if run_job(job, api, args, log) and job is collect_job and job.args.thorough:
                    thorough_at = began
                current = None
            wake = min(job.next for job in jobs)
            hb(max(0.0, wake - time.monotonic()) + 30)
            while time.monotonic() < wake:         # short naps, so that a stop request is seen at once
                time.sleep(min(1.0, max(0.01, wake - time.monotonic())))
    except KeyboardInterrupt:
        if current:
            record(args.db, current.name, finished=int(time.time()), ok=False,
                   error="interrupted: the worker was stopped during it")
    log("stopped")
    return 0


def worker_command():
    """How to start this program again as the worker: the same arguments, plus --worker."""
    me = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]
    return me + sys.argv[1:] + ["--worker"]


def describe_exit(code):
    if isinstance(code, str):
        return code
    if code == 75:
        return "the watchdog found it stuck"
    return f"killed by signal {-code}" if code < 0 else f"exit code {code}"


def stop_child(child, grace):
    """Ask the worker to stop, and make sure it has."""
    try:
        child.stdin.close()             # it stops when its input ends
    except OSError:
        pass
    if os.name != "nt":
        try:
            child.send_signal(signal.SIGTERM)
        except OSError:
            pass
    try:
        child.wait(timeout=grace)
        return
    except (subprocess.TimeoutExpired, KeyboardInterrupt):     # asked again: stop waiting
        pass
    child.kill()
    while True:
        try:
            child.wait(timeout=5)
            return
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass


def supervise(cmd, log, first_wait=5.0, max_wait=300.0, healthy=600.0, grace=30.0):
    """Run the worker, and start it again whenever it stops by itself. The waits between
    restarts double from first_wait up to max_wait, and drop back to first_wait once a worker
    has run for `healthy` seconds. Returns 0 when asked to stop (Ctrl+C, SIGTERM) or when the
    worker stopped cleanly (exit code 0: it was asked to)."""
    wait = first_wait
    while True:
        started, child = time.monotonic(), None
        try:
            try:
                child = subprocess.Popen(cmd, stdin=subprocess.PIPE)
            except OSError as e:
                code = f"could not start it: {e}"
            else:
                while True:
                    try:
                        code = child.wait(timeout=1)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                child.stdin.close()             # restart after restart, no pipe is left open
                if code == 0:
                    return 0
            ran = time.monotonic() - started
            if ran >= healthy:
                wait = first_wait
            log(f"the worker stopped ({describe_exit(code)}) after {ran:.0f} s: starting it again in {wait:g} s")
            time.sleep(wait)
            wait = min(wait * 2, max_wait)
        except KeyboardInterrupt:
            if child is not None and child.poll() is None:
                stop_child(child, grace)
            return 0


class LogFile:
    """A log file that rolls over at `size` bytes, keeping `keep` old ones (name.1, name.2, ...).
    Writing to it never fails: a full disk or a locked file must not stop the collector."""

    def __init__(self, path, size=5 * 2 ** 20, keep=3):
        self.path, self.size, self.keep = os.path.abspath(path), size, keep
        self.lock = threading.Lock()

    def write(self, text):
        with self.lock:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                if os.path.exists(self.path) and os.path.getsize(self.path) > self.size:
                    for i in range(self.keep - 1, 0, -1):
                        if os.path.exists(f"{self.path}.{i}"):
                            os.replace(f"{self.path}.{i}", f"{self.path}.{i + 1}")
                    os.replace(self.path, f"{self.path}.1")
                with open(self.path, "a", encoding="utf-8", errors="replace") as f:
                    f.write(text)
            except OSError:
                pass


class Tee:
    """Output that also goes to a LogFile, and never fails: in `run`, a closed console or log
    pipe must not stop the collector."""

    def __init__(self, stream, log=None):
        self.stream, self.log = stream, log

    def write(self, text):
        if self.stream is not None:
            try:
                self.stream.write(text)
            except (OSError, ValueError):
                pass
        if self.log is not None:
            self.log.write(text)
        return len(text)

    def flush(self):
        if self.stream is not None:
            try:
                self.stream.flush()
            except (OSError, ValueError):
                pass

    def isatty(self):
        try:
            return self.stream is not None and self.stream.isatty()
        except (OSError, ValueError):
            return False

    def __getattr__(self, name):
        return getattr(self.stream, name)


def make_log(tz):
    lock = threading.Lock()

    def log(msg):        # one write per line, one thread at a time: lines never run together
        line = f"[{datetime.now(tz):%Y-%m-%d %H:%M:%S %Z}] {msg}\n"
        with lock:
            sys.stdout.write(line)
            sys.stdout.flush()
    return log


def cmd_run(api, args):
    """Keep the database current until stopped: collect and settle on a schedule, recheck the
    last 3 days' results once a day, and start again by itself after any failure."""
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)   # a closed output must not end an unattended run
    log_file = LogFile(args.log) if args.log else None
    sys.stdout, sys.stderr = Tee(sys.stdout, log_file), Tee(sys.stderr, log_file)
    log = make_log(args.tz)
    if args.worker:
        return run_worker(api, args, log)
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    log(f"melbet-football {melbet.__version__}: starting the worker, and again whenever it stops or hangs. "
        f"Stop with Ctrl+C.")
    return supervise(worker_command(), log)


# --- status -------------------------------------------------------------------

def ago(now, t):
    if not t:
        return "never"
    s = max(0, now - t)
    return (f"{s} s ago" if s < 120 else f"{s // 60} min ago" if s < 7200 else
            f"{s // 3600} h ago" if s < 2 * 86400 else f"{s // 86400} days ago")


def cmd_status(api, args):
    path, now = os.path.abspath(args.db), int(time.time())
    if not os.path.exists(path):
        print(f"{path}: no database yet (`run` or `collect` makes it)")
        return 1 if args.check is not None else 0
    try:
        with closing(sqlite3.connect(path, timeout=10)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            meta = {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM meta")} if "meta" in tables else {}
            counts = dict(db.execute("SELECT status, count(*) FROM matches GROUP BY status")) \
                if "matches" in tables else {}
            cols = {r[1] for r in db.execute("PRAGMA table_info(matches)")}
            gone = "withdrawn_at IS NOT NULL" if "withdrawn_at" in cols else "0"
            upcoming, withdrawn = db.execute(f"SELECT count(*), coalesce(sum({gone}), 0) FROM matches "
                                             "WHERE status='pending' AND kickoff > ?", (now,)).fetchone() \
                if "matches" in tables else (0, 0)
            prices = db.execute("SELECT count(*) FROM odds").fetchone()[0] if "odds" in tables else 0
    except (sqlite3.Error, ValueError) as e:
        print(f"{path}: can't read it: {e}")
        return 1
    size = sum(os.path.getsize(path + x) for x in ("", "-wal") if os.path.exists(path + x))
    worker, alive = meta.get("worker") or {}, meta.get("alive")
    jobs = {name: meta.get(f"job {name}") for name in ("collect", "settle", "recheck", "prune") if meta.get(f"job {name}")}
    waiting = counts.get("pending", 0) - upcoming
    upcoming -= withdrawn
    problems = []
    if args.check is not None:
        if not alive or now - alive > 180:
            problems.append("the worker is not running (no sign of life for over 3 min)")
        for name in ("collect", "settle"):
            j = jobs.get(name) or {}
            running = (j.get("started") or 0) > (j.get("finished") or 0)
            if not running and now - (j.get("ok_at") or 0) > args.check * 60:
                problems.append(f"{name} hasn't succeeded for over {args.check:g} min")
    if args.json:
        dump(dict(database=path, bytes=size, prices=prices, worker=dict(worker, alive=alive), jobs=jobs,
                  matches=dict(counts, upcoming=upcoming, withdrawn=withdrawn, waiting_for_result=waiting),
                  problems=problems))
    else:
        print(f"database  {path}, {size / 2 ** 20:.1f} MB, {prices} prices")
        if worker:
            print(f"worker    {'alive ' + ago(now, alive) if alive else 'no sign of life'}; pid {worker.get('pid')}, "
                  f"version {worker.get('version')}, started {ago(now, worker.get('started'))}")
        else:
            print("worker    `run` has not used this database")
        for name, j in jobs.items():
            running = (j.get("started") or 0) > (j.get("finished") or 0)
            state = (f"running since {ago(now, j.get('started'))}" if running else
                     "ok" if j.get("ok") else f"FAILED: {j.get('error')}")
            print(f"{name:9} {state}; last success {ago(now, j.get('ok_at'))}"
                  + (f" (took {j.get('seconds')} s)" if j.get("ok") and not running else "")
                  + (f": {j['summary']}" if j.get("summary") else ""))
        print(f"matches   {upcoming} upcoming, {waiting} waiting for a result, {counts.get('finished', 0)} finished, "
              f"{counts.get('canceled', 0)} canceled, {counts.get('check', 0)} to check by hand, "
              f"{counts.get('no-result', 0)} without a result" + (f", {withdrawn} withdrawn" if withdrawn else ""))
        if args.check is not None:
            print("healthy" if not problems else "UNHEALTHY: " + "; ".join(problems))
    return 1 if problems else 0


def env_float(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def main():
    if hasattr(signal, "SIGPIPE"):                  # not on Windows
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # quiet exit when piped to head
    for stream in (sys.stdout, sys.stderr):         # team names are not all ASCII
        if stream is None:
            continue
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8")
        stream.reconfigure(errors="replace")
    env = os.environ.get
    db = env("MELBET_DB", "football.db")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--base", default=env("MELBET_BASE", ",".join(melbet.MIRRORS)),
                        help="site mirrors, comma-separated, tried in this order (default %(default)s, "
                             "or $MELBET_BASE)")
    common.add_argument("--tz", default=env("MELBET_TZ", "Africa/Addis_Ababa"), type=ZoneInfo,
                        help="display time zone (default %(default)s, or $MELBET_TZ)")
    common.add_argument("--json", action="store_true", help="print JSON")
    common.add_argument("--real-only", action="store_true",
                        help="leave out Short Football, eSports, virtual and special-bet formats")
    common.add_argument("--league", help="only leagues matching this regex")
    ap = argparse.ArgumentParser(prog="melbet-football", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"%(prog)s {melbet.__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = lambda name, help_: sub.add_parser(name, parents=[common], help=help_)
    db_help = "SQLite file (default %(default)s, or $MELBET_DB)"
    add("leagues", "every football league, pre-match and live, with match counts")
    s = add("fixtures", "every upcoming match: kickoff + main odds")
    s.add_argument("--hours", type=float, help="only matches kicking off within this many hours")
    add("live", "live matches: minute, score, odds")
    s = add("odds", "every market of one match")
    s.add_argument("id", type=int)
    s.add_argument("--live", action="store_true")
    s.add_argument("--subgames", action="store_true", help="also list halves, corners, ...")
    s = add("results", "finished matches: 90-minute, half-time and corner scores")
    s.add_argument("--date", help="YYYY-MM-DD in --tz (default today)")
    s = add("collect", "save matches and prices to a SQLite file")
    s.add_argument("--hours", type=float, help="only matches kicking off within this many hours")
    s.add_argument("--live", action="store_true", help="save in-play matches and prices instead")
    s.add_argument("--full", action="store_true",
                   help="every market, plus the halves and corners sub-games (about 6 requests a match)")
    s.add_argument("--db", default=db, help=db_help)
    s = add("settle", "fetch results and settle the saved prices")
    s.add_argument("--db", default=db, help=db_help)
    s.add_argument("--after", type=int, default=100, help="minutes after kickoff before looking for a result")
    s.add_argument("--recheck", action="store_true",
                   help="also re-fetch results settled in the last 3 days and re-settle any Melbet corrected "
                        "or completed (e.g. a corner count published late)")
    s = add("run", "keep collecting and settling until stopped, starting again by itself after any failure")
    s.add_argument("--db", default=db, help=db_help)
    s.add_argument("--collect-every", type=float, default=15, metavar="MIN", help="minutes (default 15)")
    s.add_argument("--settle-every", type=float, default=15, metavar="MIN", help="minutes (default 15)")
    s.add_argument("--hours", type=float, help="collect only matches kicking off within this many hours")
    s.add_argument("--full", action="store_true",
                   help="also every market, with halves and corners: matches kicking off within 3 h every "
                        "round, within 24 h hourly, later ones every 4 h")
    s.add_argument("--after", type=int, default=100, help="minutes after kickoff before looking for a result")
    s.add_argument("--keep-days", type=float, default=env_float("MELBET_KEEP_DAYS", 0), metavar="DAYS",
                   help="once a day, forget matches that kicked off over DAYS ago, with their prices "
                        "(default 0: keep everything, or $MELBET_KEEP_DAYS)")
    s.add_argument("--log", default=env("MELBET_LOG"), metavar="FILE",
                   help="also write the log to FILE, rolled over at 5 MB (or $MELBET_LOG)")
    s.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    s = add("status", "what `run` is doing: whether it is alive, its last collect and settle, match counts")
    s.add_argument("--db", default=db, help=db_help)
    s.add_argument("--check", type=float, metavar="MIN",
                   help="exit with 1 unless the worker is alive and collect and settle have succeeded within "
                        "MIN minutes (for health checks)")
    args = ap.parse_args()
    api = melbet.Melbet(base=args.base, progress=bool(sys.stderr) and sys.stderr.isatty())
    sys.exit(globals()[f"cmd_{args.cmd}"](api, args) or 0)


if __name__ == "__main__":
    main()
