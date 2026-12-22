#!/usr/bin/env python3
"""Melbet football: kickoff times, odds, live scores, results and settlement.

  python3 football.py fixtures --hours 6         upcoming matches: kickoff + main odds
  python3 football.py live                       live matches: score, minute, odds
  python3 football.py odds 777091545             every market of one match
  python3 football.py results --date 2026-12-21  finished matches: full-time and half-time
  python3 football.py collect --hours 24         save fixtures + odds to football.db
  python3 football.py settle                     fetch results and settle the saved odds

Real football only, unless --all (which adds Short Football, eSports, virtual
and special-bet leagues). --json prints machine-readable output. Times are
shown in --tz (default Africa/Addis_Ababa).
"""
import argparse
import json
import re
import signal
import sqlite3
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import melbet
from melbet import Odd, settle, payout

# Not real football, recognised by name: short formats, eSports/virtual, and
# special bets (combined "Home v Away" games, "Team A/Team B", "Toronto+").
SPECIAL = re.compile(r"Short Football|\b\dx\d\b|Alternative Matches|Statistics Round|Specials"
                     r"|eSports|eComp|Virtual|FIFA \d|FC \d\d\.|Volta|Subsoccer|Student League"
                     r"|Regional League\. W|Esoccer|\bSRL\b|Team vs Player|\+\s*$", re.I)
SPECIAL_TEAM = re.compile(r"/|\+\s*$|\((?:\dx\d|sub)\)\s*$", re.I)


def keep(m, args):
    """m is a Match or Result."""
    if not args.all and (SPECIAL.search(m.league) or (m.home, m.away) == ("Home", "Away")
                         or SPECIAL_TEAM.search(m.home) or SPECIAL_TEAM.search(m.away)):
        return False
    return not args.league or re.search(args.league, m.league, re.I)


def when(dt, tz):
    return dt.astimezone(tz).strftime("%a %d %b %H:%M")


def p(o):
    return f"{o.price:g}" if o else "-"


def main_total(m):
    """The total line whose over/under prices are closest to even."""
    pairs = [(o, m.price(10, o.line or 0)) for o in m.odds if o.type == 9]
    pairs = [(o, u) for o, u in pairs if u]
    return min(pairs, key=lambda ou: abs(ou[0].price - ou[1].price), default=(None, None))


def dump(rows):
    json.dump(rows, sys.stdout, indent=1, ensure_ascii=False, default=str)
    print()


# --- commands ----------------------------------------------------------------

def cmd_fixtures(api, args):
    games = [m for m in api.matches(hours=args.hours) if keep(m, args)]
    if args.json:
        return dump([m.as_dict(args.tz) for m in games])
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
    print(f"\n{len(games)} matches in the next {args.hours:g} h")


def cmd_live(api, args):
    games = [m for m in api.matches(live=True) if keep(m, args)]
    if args.json:
        return dump([m.as_dict(args.tz) for m in games])
    print(f"{'Minute':11} {'ID':10} {'League':32} {'Score':62} {'Period':10} {'1':>6} {'X':>6} {'2':>6}")
    for m in sorted(games, key=lambda m: (not m.period, m.league)):
        h, a = m.score or (0, 0)
        score = f"{m.home} {h}:{a} {m.away}" if m.period else f"{m.home} v {m.away}"
        if m.half_time:
            score += f" (HT {m.half_time[0]}:{m.half_time[1]})"
        if m.red_cards and any(m.red_cards):
            score += f" [red {m.red_cards[0]}:{m.red_cards[1]}]"
        minute = "not started" if not m.period else "in play" if not m.minute[:1].isdigit() else m.minute
        print(f"{minute:11} {m.id:<10} {m.league[:32]:32} {score[:62]:62} {m.period[:10]:10} "
              f"{p(m.price(1)):>6} {p(m.price(2)):>6} {p(m.price(3)):>6}")
    print(f"\n{len(games)} live matches")


def cmd_odds(api, args):
    found = api.game(args.id, live=args.live) or (None if args.live else api.game(args.id, live=True))
    if not found:
        sys.exit(f"match {args.id} not found in the pre-match or live feed")
    m, subs = found
    if args.json:
        return dump(dict(m.as_dict(args.tz), sub_games=subs))
    print(f"{m.home} v {m.away}  |  {when(m.kickoff, args.tz)}  |  {m.league}")
    if m.score:
        print(f"LIVE {m.score[0]}:{m.score[1]}  {m.period} {m.minute}")
    markets = {}
    for o in m.odds:
        markets.setdefault(o.market, []).append(o)
    for name, odds in markets.items():
        print(f"  {name:20} " + "  ".join(f"{o.pick} @ {o.price:g}" for o in odds))
    if subs:
        print("Sub-games (pass the id to `odds`): " + ", ".join(f"{s['id']} {s['name']}" for s in subs))


def cmd_results(api, args):
    day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=args.tz) if args.date \
        else datetime.now(args.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    filt = None if args.all else f"^(?!.*({SPECIAL.pattern}))"
    if args.league:
        filt = f"{filt or ''}(?=.*({args.league}))"
    res = [r for r in api.results(int(day.timestamp()), league_filter=filt) if keep(r, args)]
    if args.json:
        return dump([r.as_dict(args.tz) for r in res])
    tzn = datetime.now(args.tz).tzname()
    print(f"{'Kickoff (' + tzn + ')':17} {'ID':10} {'League':32} {'Result (90 min)':50} {'HT':6} Note")
    for r in res:
        ft, ht = r.full_time or ("?", "?"), r.half_time
        note = [r.status] if r.status else []
        if len(r.periods) > 2:
            et = r.periods[:3]
            note.append(f"after ET {sum(x[0] for x in et)}:{sum(x[1] for x in et)}")
        if r.penalties:
            note.append(f"pens {r.penalties[0]}:{r.penalties[1]}")
        print(f"{when(r.kickoff, args.tz):17} {r.id:<10} {r.league[:32]:32} "
              f"{(r.home + ' ' + str(ft[0]) + ':' + str(ft[1]) + ' ' + r.away)[:50]:50} "
              f"{(f'{ht[0]}:{ht[1]}' if ht else ''):6} {', '.join(note)}")
    print(f"\n{len(res)} finished matches on {day:%Y-%m-%d} ({tzn} day)")


# --- collect / settle -------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
  id INTEGER PRIMARY KEY, league_id INTEGER, league TEXT, home TEXT, away TEXT,
  kickoff INTEGER,                    -- unix seconds, UTC
  status TEXT DEFAULT 'pending',      -- pending | finished | canceled
  score TEXT, full_time TEXT, half_time TEXT, settled_at INTEGER);
CREATE TABLE IF NOT EXISTS odds (
  match_id INTEGER, grp INTEGER, type INTEGER, line REAL, price REAL,
  market TEXT, pick TEXT, first_seen INTEGER, updated_at INTEGER,
  outcome TEXT,                       -- won | lost | void | half-won | half-lost | unsupported
  PRIMARY KEY (match_id, grp, type, line));
"""


def db_open(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def cmd_collect(api, args):
    db, now = db_open(args.db), int(time.time())
    games = [m for m in api.matches(hours=args.hours) if keep(m, args)]
    n = 0
    for m in games:
        odds = m.odds
        if args.full:
            found = api.game(m.id)
            odds = found[0].odds if found and found[0].odds else odds
        db.execute("""INSERT INTO matches(id, league_id, league, home, away, kickoff) VALUES(?,?,?,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET league=excluded.league, home=excluded.home,
                      away=excluded.away, kickoff=excluded.kickoff WHERE status='pending'""",
                   (m.id, m.league_id, m.league, m.home, m.away, int(m.kickoff.timestamp())))
        for o in odds:
            db.execute("""INSERT INTO odds(match_id, grp, type, line, price, market, pick, first_seen, updated_at)
                          VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id, grp, type, line) DO UPDATE
                          SET price=excluded.price, updated_at=excluded.updated_at WHERE outcome IS NULL""",
                       (m.id, o.group, o.type, o.line or 0.0, o.price, o.market, o.pick, now, now))
            n += 1
    db.commit()
    print(f"saved {len(games)} matches and {n} prices to {args.db}")


def cmd_settle(api, args):
    db, now = db_open(args.db), int(time.time())
    pending = db.execute("SELECT id, league_id, kickoff FROM matches WHERE status='pending' AND kickoff < ?",
                         (now - args.after * 60,)).fetchall()
    by_league = {}
    for mid, lid, ko in pending:
        by_league.setdefault(lid, []).append((ko, mid))
    results = {}
    for lid, items in by_league.items():
        items.sort()
        i = 0
        while i < len(items):                       # 2-day windows (the API maximum)
            start = (items[i][0] - 3600) // melbet.HOUR * melbet.HOUR
            for r in api.results(start, days=2, league_id=lid):
                results[r.id] = r
            while i < len(items) and items[i][0] < start + 2 * melbet.DAY:
                i += 1
    report = []
    for mid, _, _ in pending:
        r = results.get(mid)
        if not r:
            continue
        ft, ht = r.full_time, r.half_time
        db.execute("UPDATE matches SET status=?, score=?, full_time=?, half_time=?, settled_at=? WHERE id=?",
                   ("canceled" if r.canceled else "finished", r.score,
                    f"{ft[0]}:{ft[1]}" if ft else None, f"{ht[0]}:{ht[1]}" if ht else None, now, mid))
        rows = db.execute("SELECT grp, type, line, price, market, pick FROM odds WHERE match_id=?", (mid,)).fetchall()
        settled = []
        for grp, typ, line, price, market, pick in rows:
            out = settle(Odd(grp, typ, line, price), r) or "unsupported"
            db.execute("UPDATE odds SET outcome=? WHERE match_id=? AND grp=? AND type=? AND line=?",
                       (out, mid, grp, typ, line))
            settled.append(dict(market=market, pick=pick, price=price, outcome=out,
                                returns_per_unit=None if out == "unsupported" else round(payout(out, price), 4)))
        report.append((r, settled))
    db.commit()
    waiting = len(pending) - len(report)
    if args.json:
        return dump([dict(r.as_dict(args.tz), odds=s) for r, s in report])
    for r, s in report:
        ft, ht = r.full_time or ("?", "?"), r.half_time
        head = f"{r.home} {ft[0]}:{ft[1]} {r.away}" + (f" (HT {ht[0]}:{ht[1]})" if ht else "")
        print(f"{r.id}  {head}  |  {r.league}" + (f"  |  {r.status}: all bets void" if r.canceled else ""))
        for outcome in ("won", "half-won", "void", "half-lost", "lost", "unsupported"):
            picks = [f"{x['market']} {x['pick']} @ {x['price']:g}" for x in s if x["outcome"] == outcome]
            if picks:
                print(f"    {outcome:11} " + ", ".join(picks))
    print(f"\nsettled {len(report)} matches; {waiting} kicked off over {args.after} min ago "
          f"but have no result yet")


def main():
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # quiet exit when piped to head
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--base", default=melbet.BASE, help="site mirror (default %(default)s)")
    common.add_argument("--tz", default="Africa/Addis_Ababa", type=ZoneInfo, help="display time zone")
    common.add_argument("--json", action="store_true", help="print JSON")
    common.add_argument("--all", action="store_true", help="include Short Football, eSports, virtual, specials")
    common.add_argument("--league", help="only leagues matching this regex")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = lambda name, help_: sub.add_parser(name, parents=[common], help=help_)
    s = add("fixtures", "upcoming matches: kickoff + main odds")
    s.add_argument("--hours", type=float, default=24)
    add("live", "live matches: score, minute, odds")
    s = add("odds", "every market of one match")
    s.add_argument("id", type=int)
    s.add_argument("--live", action="store_true")
    s = add("results", "finished matches with full-time and half-time scores")
    s.add_argument("--date", help="YYYY-MM-DD in --tz (default today)")
    s = add("collect", "save fixtures and odds to a SQLite file")
    s.add_argument("--hours", type=float, default=24)
    s.add_argument("--full", action="store_true", help="every market (one extra request per match)")
    s.add_argument("--db", default="football.db")
    s = add("settle", "fetch results and settle the saved odds")
    s.add_argument("--db", default="football.db")
    s.add_argument("--after", type=int, default=100, help="minutes after kickoff before looking for a result")
    args = ap.parse_args()
    api = melbet.Melbet(base=args.base)
    globals()[f"cmd_{args.cmd}"](api, args)


if __name__ == "__main__":
    main()
