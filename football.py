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

Everything Melbet lists is included; --real-only leaves out simulated and
special-bet formats. --json prints machine-readable output. Times are shown in
--tz (default Africa/Addis_Ababa).
"""
import argparse
import json
import os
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
    """How many games were fetched, against Melbet's summary counts (on stderr)."""
    cov = api.coverage
    if not cov:
        return
    fetched, counted = sum(c["fetched"] for c in cov), sum(c["counted"] for c in cov)
    extra = sum(c["listing_only"] for c in cov)
    print(f"coverage: {fetched} games in {len(cov)} leagues (every game in each league's price list and "
          f"full listing; {extra} were only in the full listing). Melbet's summary counts add up to {counted}.",
          file=sys.stderr)
    off = [c for c in cov if c["counted"] != c["fetched"]]
    if off:
        print("  summary count differs (it lags behind new and starting games) for: "
              + ", ".join(f"{c['league']} {c['fetched']} vs {c['counted']}" for c in off[:12])
              + (f" and {len(off) - 12} more" if len(off) > 12 else ""), file=sys.stderr)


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
    span = f"kicking off in the next {args.hours:g} h" if args.hours else "upcoming"
    print(f"\n{len(games)} matches {span}")


def cmd_live(api, args):
    games = [m for m in api.matches(live=True, league_filter=league_regex(args)) if keep(m, args)]
    report_coverage(api)
    if args.json:
        return dump([m.as_dict(args.tz) for m in games])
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
    if args.json:
        return dump([r.as_dict(args.tz) for r in res])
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


# --- collect / settle -------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
  id INTEGER PRIMARY KEY, league_id INTEGER, league TEXT, home TEXT, away TEXT,
  kickoff INTEGER,                    -- unix seconds, UTC
  status TEXT DEFAULT 'pending',      -- pending | finished | canceled | check
  score TEXT, full_time TEXT, half_time TEXT, corners TEXT, note TEXT, settled_at INTEGER,
  result_id INTEGER);                 -- the result's id: usually the same, but a live match can get a new one
CREATE TABLE IF NOT EXISTS odds (
  match_id INTEGER, scope TEXT,       -- match | 1st half | 2nd half | corners | ...
  grp INTEGER, type INTEGER, line REAL, price REAL, price_text TEXT,
  market TEXT, pick TEXT, first_seen INTEGER, updated_at INTEGER,
  outcome TEXT,  -- won | lost | void | half-won | half-lost | unsupported | no-data | check
  PRIMARY KEY (match_id, scope, grp, type, line));
"""


def db_open(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    db = sqlite3.connect(path, timeout=60)     # another command may be writing
    cols = {r[1] for r in db.execute("PRAGMA table_info(odds)")}
    if cols and "scope" not in cols:
        sys.exit(f"{path} was made by an older version of this tool: move it away or use --db")
    db.executescript(SCHEMA)
    if "result_id" not in {r[1] for r in db.execute("PRAGMA table_info(matches)")}:
        db.execute("ALTER TABLE matches ADD COLUMN result_id INTEGER")
    return db


def cmd_collect(api, args):
    db, now = db_open(args.db), int(time.time())
    games = api.matches(live=args.live, hours=None if args.live else args.hours,
                        league_filter=league_regex(args))
    games = [m for m in games if keep(m, args)]
    report_coverage(api)
    n, failed = 0, []
    for i, m in enumerate(games, 1):
        rows = [("match", o) for o in m.odds]
        if args.full:
            if i % 25 == 0:
                print(f"  {i}/{len(games)} matches", file=sys.stderr)
            try:
                found = api.game(m.id, live=args.live, expected=m.prices_expected)
                if found:
                    rows = [("match", o) for o in found[0].odds]
                    for sg in found[1]:
                        if sg["scope"] not in melbet.SCOPES.values():
                            continue      # players' stats, cards, ...: can't be settled, see `odds --subgames`
                        sub = api.game(sg["id"], live=args.live, expected=sg["prices"])
                        rows += [(sg["scope"], o) for o in (sub[0].odds if sub else [])]
            except melbet.FeedError as e:
                failed.append(f"{m.id} {m.home} v {m.away}: {e}"[:160])
        db.execute("""INSERT INTO matches(id, league_id, league, home, away, kickoff) VALUES(?,?,?,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET league=excluded.league, home=excluded.home,
                      away=excluded.away, kickoff=excluded.kickoff WHERE status='pending'""",
                   (m.id, m.league_id, m.league, m.home, m.away, int(m.kickoff.timestamp())))
        for scope, o in rows:
            db.execute("""INSERT INTO odds(match_id, scope, grp, type, line, price, price_text, market, pick,
                          first_seen, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(match_id, scope, grp, type, line) DO UPDATE
                          SET price=excluded.price, price_text=excluded.price_text,
                          updated_at=excluded.updated_at WHERE outcome IS NULL""",
                       (m.id, scope, o.group, o.type, o.line or 0.0, o.price, o.shown,
                        o.market, o.pick, now, now))
            n += 1
        db.commit()
    print(f"saved {len(games)} matches and {n} prices to {args.db}")
    if failed:
        print(f"{len(failed)} matches were saved without some of their markets: Melbet kept refusing "
              f"(rate limit). Run collect again to fill them in:\n  " + "\n  ".join(failed[:20]),
              file=sys.stderr)
        return 1


def fetch_results(api, matches):
    """Results for (id, league_id, kickoff) triples: per league, in 2-day windows (the API maximum)."""
    by_league, results = {}, {}
    for mid, lid, ko in matches:
        by_league.setdefault(lid, []).append(ko)
    for lid, kickoffs in by_league.items():
        kickoffs.sort()
        i = 0
        while i < len(kickoffs):
            start = (kickoffs[i] - 3600) // melbet.HOUR * melbet.HOUR
            for r in api.results(start, days=2, league_id=lid):
                results[r.id] = r
            while i < len(kickoffs) and kickoffs[i] < start + 2 * melbet.DAY:
                i += 1
    return results


def cmd_settle(api, args):
    db, now = db_open(args.db), int(time.time())
    # pending matches; and, from the last 3 days, those still missing data (a corner count
    # can come after the score) or, with --recheck, every settled one
    rows = db.execute("""SELECT id, league_id, kickoff, status, score, note, corners, home, away FROM matches m
                         WHERE kickoff < ? AND (status='pending' OR (kickoff > ? AND (? OR EXISTS (
                           SELECT 1 FROM odds WHERE match_id=m.id AND outcome='no-data'))))""",
                      (now - args.after * 60, now - 3 * melbet.DAY, int(args.recheck))).fetchall()
    results = fetch_results(api, [r[:3] for r in rows])
    # A live match can be given a new id while its result keeps the old one: fall back to
    # the one result with the same league, kickoff and teams.
    by_key = {}
    for r in results.values():
        by_key.setdefault((r.league_id, int(r.kickoff.timestamp()), r.home, r.away), []).append(r)
    found = {}
    for mid, lid, ko, *_, home, away in rows:
        same = by_key.get((lid, ko, home, away), [])
        if mid in results or len(same) == 1:
            found[mid] = results.get(mid) or same[0]
    report, corrected = [], []
    for mid, _, _, old_status, old_score, old_note, old_corners, _, _ in rows:
        r = found.get(mid)
        if not r:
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
        report.append((mid, r, prices))
    db.commit()
    pending = [row for row in rows if row[3] == "pending"]
    waiting = sum(row[0] not in found for row in pending)
    stale = sum(row[0] not in found and row[2] < now - 2 * melbet.DAY for row in pending)
    if args.json:
        return dump([dict(r.as_dict(args.tz), match_id=mid, prices=s) for mid, r, s in report])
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
    print(f"\nsettled {len(report) - len(corrected)} matches; {waiting} kicked off over {args.after} min ago "
          f"but have no result yet" + (f" ({stale} of them for over 2 days: check by hand)" if stale else ""))
    if args.recheck or corrected:
        print(f"{len(corrected)} settled results changed or gained a corner count since, and were settled again"
              + "".join(f"\n  {c}" for c in corrected))


def cmd_run(api, args):
    """Keep the database current until stopped: collect and settle on a schedule,
    and recheck the last 3 days' results once a day. Errors are logged, not fatal."""
    def log(msg):
        print(f"[{datetime.now(args.tz):%Y-%m-%d %H:%M:%S %Z}] {msg}", flush=True)

    base = dict(vars(args), json=False, live=False)
    jobs = [  # name, seconds between runs, command, its arguments, next run
        ["collect", args.collect_every * 60, cmd_collect, argparse.Namespace(**base), 0.0],
        ["settle", args.settle_every * 60, cmd_settle, argparse.Namespace(**base, recheck=False, brief=True), 0.0],
        ["recheck", 24 * 3600, cmd_settle, argparse.Namespace(**base, recheck=True, brief=True), time.time() + 3600],
    ]
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)       # docker stop, systemctl stop: same as Ctrl+C
    span = f"kicking off within {args.hours:g} h" if args.hours else "upcoming"
    log(f"running: collect every {args.collect_every:g} min ({span} matches{', every market' if args.full else ''}), "
        f"settle every {args.settle_every:g} min, recheck daily; database {os.path.abspath(args.db)}. "
        f"Stop with Ctrl+C.")
    try:
        while True:
            for job in jobs:
                if time.time() < job[4]:
                    continue
                name, every, command, job_args, _ = job
                start = time.time()
                job[4] = start + every
                log(f"{name} started")
                try:
                    code = command(api, job_args)
                    log(f"{name} done in {time.time() - start:.0f} s" + (" (with problems, see above)" if code else ""))
                except Exception as e:        # network down, Melbet changed something, ...
                    log(f"{name} failed: {type(e).__name__}: {e}")
            time.sleep(max(1.0, min(job[4] for job in jobs) - time.time()))
    except KeyboardInterrupt:
        pass
    log("stopped")


def main():
    if hasattr(signal, "SIGPIPE"):                  # not on Windows
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # quiet exit when piped to head
    for stream in (sys.stdout, sys.stderr):         # team names are not all ASCII
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8")
        stream.reconfigure(errors="replace")
    env = os.environ.get
    db = env("MELBET_DB", "football.db")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--base", default=env("MELBET_BASE", melbet.BASE),
                        help="site mirror (default %(default)s, or $MELBET_BASE)")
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
    s.add_argument("--db", default=db, help="SQLite file (default %(default)s, or $MELBET_DB)")
    s = add("settle", "fetch results and settle the saved prices")
    s.add_argument("--db", default=db, help="SQLite file (default %(default)s, or $MELBET_DB)")
    s.add_argument("--after", type=int, default=100, help="minutes after kickoff before looking for a result")
    s.add_argument("--recheck", action="store_true",
                   help="also re-fetch results settled in the last 3 days and re-settle any Melbet corrected "
                        "or completed (e.g. a corner count published late)")
    s = add("run", "keep collecting and settling on a schedule until stopped (for a server or an always-on PC)")
    s.add_argument("--db", default=db, help="SQLite file (default %(default)s, or $MELBET_DB)")
    s.add_argument("--collect-every", type=float, default=15, metavar="MIN", help="minutes (default 15)")
    s.add_argument("--settle-every", type=float, default=15, metavar="MIN", help="minutes (default 15)")
    s.add_argument("--hours", type=float, help="collect only matches kicking off within this many hours")
    s.add_argument("--full", action="store_true", help="collect every market, plus halves and corners")
    s.add_argument("--after", type=int, default=100, help="minutes after kickoff before looking for a result")
    args = ap.parse_args()
    api = melbet.Melbet(base=args.base, progress=sys.stderr.isatty())
    sys.exit(globals()[f"cmd_{args.cmd}"](api, args) or 0)


if __name__ == "__main__":
    main()
