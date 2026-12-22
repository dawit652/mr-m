"""Reliability: retries, mirrors, failures that stay contained, refresh and lookup schedules,
the database, and the supervisor that keeps `run` going.

Run:  python3 -m unittest -v
"""
import argparse
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest import mock

import requests

import football
import melbet

NOW = int(time.time())
REPO = os.path.dirname(os.path.abspath(football.__file__))


class Response:
    def __init__(self, status=200, body=None, text="", headers=None):
        self.status_code, self._body, self.text = status, body, text
        self.headers = headers or {}
        self.history, self.url = [], "https://melbet.test/service-api/p"

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body

    @property
    def is_redirect(self):
        return self.status_code in (301, 302, 303, 307, 308) and "Location" in self.headers


class Session:
    """Answers requests from a script of Responses and exceptions to raise."""

    def __init__(self, script):
        self.script, self.urls, self.headers = list(script), [], {}

    def get(self, url, params=None, timeout=None, allow_redirects=True):
        self.urls.append(url)
        step = self.script.pop(0) if self.script else requests.ConnectionError("script ended")
        if isinstance(step, Exception):
            raise step
        return step

    def close(self):
        pass


class Offline(unittest.TestCase):
    """A client whose requests are answered by a script, with no real waiting."""

    def client(self, script, base=melbet.MIRRORS):
        self.session = Session(script)
        for patch in (mock.patch.object(melbet.requests, "Session", return_value=self.session),
                      mock.patch.object(melbet.time, "sleep"),
                      redirect_stderr(io.StringIO())):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        return melbet.Melbet(base=base)


def match(mid, league=1, kickoff=NOW + 86400, odds=()):
    return melbet.Match(id=mid, league=f"League {league}", league_id=league, home=f"H{mid}", away=f"A{mid}",
                        kickoff=datetime.fromtimestamp(kickoff, timezone.utc), odds=list(odds))


class Requests(Offline):
    def test_network_error_is_tried_again(self):
        api = self.client([requests.ConnectionError("reset"), Response(body={"Value": [1]})])
        self.assertEqual(api._get("p", []), {"Value": [1]})
        self.assertEqual(len(self.session.urls), 2)

    def test_answer_cut_off_mid_way_is_tried_again(self):    # not a ConnectionError: 1.0 stopped here
        api = self.client([requests.exceptions.ChunkedEncodingError("IncompleteRead"), Response(body={})])
        self.assertEqual(api._get("p", []), {})

    def test_page_that_is_not_json_moves_to_the_next_mirror(self):
        page = Response(text="<html>", headers={"Content-Type": "text/html"})
        api = self.client([page, page, Response(body={"ok": 1})], base="https://melbet-a.test,https://melbet-b.test")
        self.assertEqual(api._get("p", []), {"ok": 1})
        self.assertTrue(self.session.urls[2].startswith("https://melbet-b.test/service-api/p"))
        self.assertEqual(api.host, "melbet-b.test")

    def test_wrong_request_fails_at_once(self):
        api = self.client([Response(406, text="wrong parameter order")])
        with self.assertRaises(melbet.FeedError):
            api._get("p", [])
        self.assertEqual(len(self.session.urls), 1)

    def test_gives_up_after_eight_tries(self):
        api = self.client([Response(503)] * 30, base="https://melbet-a.test")
        with self.assertRaises(melbet.FeedError) as e:
            api._get("p", [])
        self.assertIn("in 8 tries", str(e.exception))

    def test_rate_limit_slows_down_then_speeds_up_again(self):
        api = self.client([Response(429)] + [Response(body={})] * 201)
        api._get("p", [])
        self.assertGreater(api.delay, api.min_delay)
        for _ in range(200):
            api._get("p", [])
        self.assertEqual(api.delay, api.min_delay)

    def test_follows_melbet_to_a_new_domain(self):
        moved = Response(308, headers={"Location": "https://melbet-new.test/"})
        api = self.client([requests.ConnectionError(), requests.ConnectionError(), moved, Response(body={"v": 1})],
                          base="https://melbet-old.test")
        self.assertEqual(api._get("p", []), {"v": 1})
        self.assertEqual(api.bases, ["https://melbet-old.test", "https://melbet-new.test"])
        self.assertEqual(api.host, "melbet-new.test")

    def test_ignores_a_redirect_to_another_site(self):
        moved = Response(302, headers={"Location": "https://example.com/"})
        api = self.client([requests.ConnectionError(), requests.ConnectionError(), moved, Response(body={})],
                          base="https://melbet-old.test")
        api._get("p", [])
        self.assertEqual(api.bases, ["https://melbet-old.test"])

    def test_a_restart_remembers_where_melbet_went_and_avoids_a_stuck_mirror(self):
        api = self.client([], base="https://melbet-a.test,https://melbet-b.test")
        api.remember(["https://melbet-new.test", "https://evil.test"], avoid="https://melbet-a.test")
        self.assertEqual(api.bases, ["https://melbet-b.test", "https://melbet-new.test", "https://melbet-a.test"])
        self.assertEqual(api.base, "https://melbet-b.test")

    def test_feed_redirect_moves_the_client(self):
        r = Response(body={})
        r.history, r.url = [Response(308)], "https://melbet.org/service-api/p?x=1"
        api = self.client([r], base="https://melbet-0905.com")
        api._get("p", [])
        self.assertEqual(api.base, "https://melbet.org")

    def test_price_in_an_unknown_shape_is_skipped(self):
        odds = melbet._odds([dict(G=1, T=1, C=2.5), dict(G=1, C=3.1), "junk", dict(G=1, T=3, C=2.9)])
        self.assertEqual([o.type for o in odds], [1, 3])


class ListPrices(unittest.TestCase):
    GAME = dict(I=5, L="League", LI=1, O1="H", O2="A", S=NOW + 3600,
                E=[dict(G=1, T=1, C=1.9), dict(G=17, T=9, P=2.5, C=1.85), dict(G=2, T=7, P=0.5, C=2.2, B=True)])

    def lines(self, **extra):
        return [(o.group, o.type, o.line or 0, o.price) for o in melbet.Match.from_feed(dict(self.GAME, **extra)).odds]

    def test_the_other_handicap_and_total_lines_are_read_too(self):
        ae = [dict(G=17, ME=[dict(G=17, T=9, P=2.5, C=1.85), dict(G=17, T=9, P=3.5, C=3.1)]),
              dict(G=2, ME=[dict(G=2, T=7, P=0.5, C=2.2), dict(G=2, T=7, P=1, C=1.4), dict(G=2, T=8, P=1, C=9, B=True)])]
        self.assertEqual(self.lines(AE=ae), [(1, 1, 0, 1.9), (17, 9, 2.5, 1.85),       # main prices, once each
                                             (17, 9, 3.5, 3.1), (2, 7, 1, 1.4)])       # none that is suspended

    def test_unreadable_extra_lines_do_not_cost_the_match(self):
        for junk in (7, "x", [None], ["x"], [dict(ME=5)], [dict(ME=[None, "x", dict(T=1)])]):
            self.assertEqual(self.lines(AE=junk), [(1, 1, 0, 1.9), (17, 9, 2.5, 1.85)], junk)


class Leagues(Offline):
    def setUp(self):
        self.api = self.client([])

    def test_one_failing_league_costs_nothing_else(self):
        api = self.api
        api.leagues = lambda live, hours: [dict(LI=i, L=f"League {i}", GC=1) for i in (1, 2, 3)]

        def league_matches(lg, live, thorough, fresh):
            if lg["LI"] == 2:
                raise melbet.FeedError("down")
            return [match(lg["LI"] * 10, lg["LI"])]
        api.league_matches = league_matches
        self.assertEqual([m.id for m in api.matches()], [10, 30])
        self.assertEqual(len(api.failed), 1)
        self.assertIn("League 2", api.failed[0])

    def test_three_failures_in_a_row_mean_melbet_is_down(self):
        api, tried = self.api, []
        api.leagues = lambda live, hours: [dict(LI=i, L=f"League {i}", GC=1) for i in range(1, 7)]
        api.league_matches = lambda lg, *_: tried.append(lg["LI"]) or (_ for _ in ()).throw(melbet.FeedError("x"))
        self.assertEqual(api.matches(), [])
        self.assertEqual(tried, [1, 2, 3])
        self.assertIn("3 more leagues not tried", api.failed[-1])

    def quick(self, thorough, fresh=frozenset()):
        api, listed, fetched = self.api, [], []
        sizes = {1: (10, 10), 2: (50, 60), 3: (7, 8)}          # league: (games in its list, Melbet's count)
        api._list = lambda live, lid: [match(lid * 100 + i, lid) for i in range(sizes[lid][0])]
        api._champ = lambda lid, live=False: listed.append(lid) or (
            [dict(I=999, S=NOW + 3600, O1="X", O2="Y", LI=2, L="League 2")] if lid == 2 else [])
        api.game = lambda mid, live=False, main_only=False, expected=None: fetched.append(mid) or (match(mid, 2), [])
        games = []
        for lid, (n, gc) in sizes.items():
            games += api.league_matches(dict(LI=lid, L=f"League {lid}", GC=gc), thorough=thorough, fresh=fresh)
        return listed, fetched, {m.id: m for m in games}

    def test_quick_round_skips_listings_that_cannot_add_a_game(self):
        listed, fetched, games = self.quick(thorough=False)
        self.assertEqual(listed, [2, 3])     # 2: its list is capped at 50; 3: fewer than Melbet counts
        self.assertEqual(fetched, [999])
        self.assertTrue(games[999].priced)
        listed, _, _ = self.quick(thorough=True)
        self.assertEqual(listed, [1, 2, 3])

    def test_game_with_fresh_prices_is_not_fetched_again(self):
        _, fetched, games = self.quick(thorough=False, fresh=frozenset({999}))
        self.assertEqual(fetched, [])
        self.assertFalse(games[999].priced)


class Schedules(unittest.TestCase):
    def test_refresh_by_time_to_kickoff(self):
        due, now = football.refresh_due, NOW
        self.assertTrue(due(now, now + 3600, now - 1))              # within 3 h: every round
        self.assertFalse(due(now, now + 5 * 3600, now - 600))       # within 24 h: hourly
        self.assertTrue(due(now, now + 5 * 3600, now - 3600))
        self.assertFalse(due(now, now + 2 * 86400, now - 3 * 3600))  # later: every 4 h
        self.assertTrue(due(now, now + 2 * 86400, now - 4 * 3600))
        self.assertTrue(due(now, now + 2 * 86400, None))            # never fetched

    def test_full_queue_puts_soon_kickoffs_first(self):
        games = [match(1, kickoff=NOW + 2 * 3600), match(2, kickoff=NOW + 3600), match(3, kickoff=NOW + 9 * 86400),
                 match(4, kickoff=NOW + 2 * 86400), match(5, kickoff=NOW + 3 * 86400)]
        last = {3: NOW - 5 * 3600, 4: NOW - 9 * 3600, 5: NOW - 600}
        self.assertEqual([m.id for m in football.full_queue(games, last, NOW)], [2, 1, 4, 3])

    def test_result_lookups_back_off(self):
        due, now, plan = football.lookup_due, NOW, football.LOOKUPS
        self.assertTrue(due(now, now - 3600, now - 60, plan))            # under 6 h after kickoff: every time
        self.assertFalse(due(now, now - 86400, now - 600, plan))         # under 2 days: hourly
        self.assertTrue(due(now, now - 86400, now - 3600, plan))
        self.assertFalse(due(now, now - 5 * 86400, now - 3600, plan))    # under 14 days: every 6 h
        self.assertTrue(due(now, now - 5 * 86400, now - 6 * 3600, plan))
        self.assertFalse(due(now, now - 15 * 86400, None, plan))         # past the plan


class Database(unittest.TestCase):
    def test_database_from_version_1_0_gains_the_new_columns(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                  CREATE TABLE matches (id INTEGER PRIMARY KEY, league_id INTEGER, league TEXT, home TEXT,
                    away TEXT, kickoff INTEGER, status TEXT DEFAULT 'pending', score TEXT, full_time TEXT,
                    half_time TEXT, corners TEXT, note TEXT, settled_at INTEGER);
                  CREATE TABLE odds (match_id INTEGER, scope TEXT, grp INTEGER, type INTEGER, line REAL,
                    price REAL, price_text TEXT, market TEXT, pick TEXT, first_seen INTEGER, updated_at INTEGER,
                    outcome TEXT, PRIMARY KEY (match_id, scope, grp, type, line));
                  INSERT INTO matches(id, kickoff) VALUES (1, 100);""")
            with closing(football.db_open(path)) as db:
                cols = {r[1] for r in db.execute("PRAGMA table_info(matches)")}
                self.assertLessEqual(set(football.ADDED_COLUMNS), cols)
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("SELECT id, status FROM matches").fetchall(), [(1, "pending")])


class Corruption(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.path, self.logs = d.name, os.path.join(d.name, "t.db"), []
        with open(self.path, "wb") as f:
            f.write(b"not a database " * 4000)

    def moved_aside(self):
        return [f for f in os.listdir(self.dir) if f.startswith("t.db.corrupt-")]

    def test_worker_starts_with_a_new_database_when_its_own_is_corrupt(self):
        football.start_database(self.path, self.logs.append)
        self.assertEqual(len(self.moved_aside()), 1)
        with closing(football.db_open(self.path)) as db:
            self.assertEqual(football.meta_get(db, "worker")["pid"], os.getpid())

    def test_job_that_finds_the_database_corrupt_runs_again_at_once(self):
        args = argparse.Namespace(db=self.path, summary="")
        job = football.Job("collect", 900, lambda api, a: football.db_open(a.db).close(), args)
        with redirect_stderr(io.StringIO()):
            self.assertFalse(football.run_job(job, None, args, self.logs.append))
        self.assertEqual(len(self.moved_aside()), 1)
        self.assertLessEqual(job.next, time.monotonic())
        self.assertTrue(football.run_job(job, None, args, self.logs.append))


class FakeFeed:
    """Stands in for melbet.Melbet in collect and settle."""

    def __init__(self, games=(), results=(), fail=(), pages=None):
        self.games, self.results_list, self.fail = list(games), list(results), set(fail)
        self.pages = pages      # the matches that still have a page, by id (None: every match has)
        self.coverage, self.failed, self.malformed = [], [], 0
        self.fresh, self.fetched, self.looked_up = None, [], []

    def beat(self, expect=0.0):
        pass

    def matches(self, live=False, hours=None, league_filter=None, thorough=True, fresh=frozenset()):
        self.fresh = fresh
        return self.games

    def game(self, mid, live=False, expected=None, main_only=False):
        self.fetched.append(mid)
        if self.pages is not None:
            return (self.pages[mid], []) if mid in self.pages else None
        return match(mid, odds=[melbet.Odd(17, 9, 2.5, 1.9), melbet.Odd(17, 10, 2.5, 1.9)]), []

    def results(self, start, days=2, league_id=None):
        self.looked_up.append(league_id)
        if league_id in self.fail:
            raise melbet.FeedError("down")
        return [r for r in self.results_list if r.league_id == league_id]


class WithDatabase(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = os.path.join(d.name, "t.db")

    def args(self, **kw):
        base = dict(db=self.path, json=False, tz=timezone.utc, real_only=False, league=None)
        return argparse.Namespace(**{**base, **kw})

    def quiet(self, fn, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = fn(*args)
        return code, out.getvalue()

    def row(self, mid, cols="status, checked_at"):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(f"SELECT {cols} FROM matches WHERE id=?", (mid,)).fetchone()


class Collecting(WithDatabase):
    def test_run_refreshes_each_match_as_often_as_its_kickoff_needs(self):
        feed = FakeFeed([match(1, kickoff=NOW + 3600), match(2, kickoff=NOW + 10 * 3600),
                         match(3, kickoff=NOW + 3 * 86400)])
        args = self.args(live=False, hours=None, full=True, tiered=True, thorough=False, budget=600)
        self.assertEqual(self.quiet(football.cmd_collect, feed, args)[0], 0)
        self.assertEqual(feed.fetched, [1, 2, 3])                 # first time: every match
        feed.fetched = []
        self.quiet(football.cmd_collect, feed, args)
        self.assertEqual(feed.fetched, [1])                       # straight after: only the one kicking off soon
        self.assertEqual(feed.fresh, frozenset({2, 3}))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM odds WHERE match_id=3").fetchone()[0], 2)


    def test_current_odds_leaves_out_withdrawn_prices(self):
        line = lambda p, c: melbet.Odd(17, 9, p, c)
        args = self.args(live=False, hours=None, full=False)
        self.quiet(football.cmd_collect, FakeFeed([match(1, odds=[line(2.5, 1.9), line(3.5, 3.0)])]), args)
        with closing(sqlite3.connect(self.path)) as db:       # that round was a while ago
            db.execute("UPDATE odds SET updated_at = updated_at - 900")
            db.commit()
        self.quiet(football.cmd_collect, FakeFeed([match(1, odds=[line(2.5, 1.8)])]), args)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT line, price FROM current_odds").fetchall(), [(2.5, 1.8)])
            self.assertEqual(db.execute("SELECT count(*) FROM odds").fetchone()[0], 2)    # still there to settle

    def rounds(self, *feeds, **kw):
        """Collect from each feed in turn, a quarter of an hour apart."""
        for feed in feeds:
            with closing(football.db_open(self.path)) as db:
                db.execute("UPDATE matches SET seen_at = seen_at - 900, priced_at = priced_at - 900")
                db.execute("UPDATE odds SET updated_at = updated_at - 900")
                db.commit()
            self.quiet(football.cmd_collect, feed, self.args(**{**dict(live=False, hours=None, full=False), **kw}))

    def test_match_that_melbet_replaced_is_marked_withdrawn(self):
        price = [melbet.Odd(1, 1, None, 1.9)]
        a, b, again = match(1, odds=price), match(2, odds=price), match(3, odds=price)
        again.home, again.away = b.home, b.away                    # b again, under a new id
        second = FakeFeed([a, again], pages={2: b})                # and its old page is still there
        self.rounds(FakeFeed([a, b]), second)
        self.assertEqual([self.row(i, "withdrawn_at IS NOT NULL")[0] for i in (1, 2, 3)], [0, 1, 0])
        self.assertEqual(second.fetched, [])                       # no request needed to tell
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT match_id FROM current_odds ORDER BY 1")], [1, 3])
        self.assertIn("2 upcoming", self.quiet(football.cmd_status, None, self.args(check=None))[1])
        self.rounds(FakeFeed([a, b, again]))                  # it is back
        self.assertEqual(self.row(2, "withdrawn_at"), (None,))

    def test_match_that_melbet_took_down_is_marked_withdrawn(self):
        self.rounds(FakeFeed([match(1), match(2)]), FakeFeed([match(1)], pages={}))
        self.assertEqual([self.row(i, "withdrawn_at IS NOT NULL")[0] for i in (1, 2)], [0, 1])

    def test_match_that_moved_out_of_range_gets_its_new_kickoff(self):
        moved = match(2, kickoff=NOW + 9 * 86400)
        self.rounds(FakeFeed([match(1), match(2)]), FakeFeed([match(1)], pages={2: moved}), hours=48)
        self.assertEqual(self.row(2, "kickoff, withdrawn_at"), (NOW + 9 * 86400, None))

    def test_nothing_is_marked_withdrawn_when_a_league_failed_or_kickoff_is_near(self):
        failed = FakeFeed([match(1)], pages={})
        failed.failed, failed.coverage = ["League 1: down"], [dict(league="x", counted=1, fetched=1, listing_only=0)]
        self.rounds(FakeFeed([match(1), match(2), match(3, kickoff=NOW + 300)]), failed)
        self.assertEqual(self.row(2, "withdrawn_at"), (None,))
        self.rounds(FakeFeed([match(1), match(2)], pages={}))
        self.assertEqual(self.row(3, "withdrawn_at"), (None,))         # it is about to go live

    def test_collect_fails_when_no_league_could_be_fetched(self):
        feed = FakeFeed()
        feed.failed = ["League 1: FeedError: down", "5 more leagues not tried: Melbet is not answering"]
        with self.assertRaises(melbet.FeedError):
            self.quiet(football.cmd_collect, feed, self.args(live=False, hours=None, full=False))


class Settling(WithDatabase):
    def add(self, mid, league, kickoff):
        with closing(football.db_open(self.path)) as db:
            db.execute("INSERT INTO matches(id, league_id, league, home, away, kickoff) VALUES(?,?,?,?,?,?)",
                       (mid, league, f"League {league}", f"H{mid}", f"A{mid}", kickoff))
            db.execute("INSERT INTO odds(match_id, scope, grp, type, line, price, price_text, market, pick) "
                       "VALUES(?, 'match', 1, 1, 0, 2.0, '2', '1X2', '1')", (mid,))
            db.commit()

    @staticmethod
    def result(mid, league, kickoff, score="2:1 (1:0,1:1)"):
        return melbet.Result.from_api(dict(id=mid, champName=f"League {league}", champId=league, opp1=f"H{mid}",
                                           opp2=f"A{mid}", dateStart=kickoff, score=score))

    def settle(self, feed):
        return self.quiet(football.cmd_settle, feed, self.args(after=100, recheck=False, brief=True))[0]

    def test_settles_waits_backs_off_and_gives_up(self):
        self.add(1, 10, NOW - 3 * 3600)        # its result is out
        self.add(2, 20, NOW - 86400)           # no result yet
        self.add(3, 30, NOW - 15 * 86400)      # none 15 days on: one last look, then no-result
        feed = FakeFeed(results=[self.result(1, 10, NOW - 3 * 3600)])
        self.assertEqual(self.settle(feed), 0)
        self.assertEqual(self.row(1)[0], "finished")
        self.assertEqual(self.row(2)[0], "pending")
        self.assertIsNotNone(self.row(2)[1])
        self.assertEqual(self.row(3)[0], "no-result")
        self.assertEqual(sorted(feed.looked_up), [10, 20, 30])
        feed.looked_up = []
        self.settle(feed)                       # straight after: match 2 isn't due again for an hour
        self.assertEqual(feed.looked_up, [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT outcome FROM odds WHERE match_id=1").fetchone()[0], "won")

    def test_league_that_fails_is_looked_up_again_next_time(self):
        self.add(4, 40, NOW - 3 * 3600)
        self.add(5, 50, NOW - 3 * 3600)
        feed = FakeFeed(fail={40})
        self.assertEqual(self.settle(feed), 1)
        self.assertEqual(self.row(4), ("pending", None))
        feed.fail.clear()
        feed.results_list = [self.result(4, 40, NOW - 3 * 3600)]
        self.assertEqual(self.settle(feed), 0)
        self.assertEqual(self.row(4)[0], "finished")

    def test_withdrawn_copy_settles_from_the_result_under_the_new_id(self):
        ko = NOW - 3 * 3600
        self.add(7, 70, ko)
        with closing(football.db_open(self.path)) as db:
            db.execute("UPDATE matches SET withdrawn_at=?", (ko - 86400,))
            db.commit()
        result = self.result(8, 70, ko)
        result.home, result.away = "H7", "A7"
        self.assertEqual(self.settle(FakeFeed(results=[result])), 0)
        self.assertEqual(self.row(7, "status, result_id"), ("finished", 8))

    def test_settle_fails_when_no_result_could_be_fetched(self):     # so that `status --check` sees it
        self.add(6, 60, NOW - 3 * 3600)
        with self.assertRaises(melbet.FeedError):
            self.settle(FakeFeed(fail={60}))


class Status(WithDatabase):
    def test_check_needs_a_live_worker_and_recent_successes(self):
        with closing(football.db_open(self.path)) as db:
            football.meta_set(db, "alive", NOW)
            football.meta_set(db, "worker", dict(pid=1, started=NOW - 60, version="x"))
            football.meta_set(db, "job collect", dict(started=NOW - 99, finished=NOW - 50, ok=True, ok_at=NOW - 50))
            football.meta_set(db, "job settle", dict(started=NOW - 99, finished=NOW - 90, ok=False,
                                                     ok_at=NOW - 7200, error="FeedError: down"))
            db.commit()
        code, out = self.quiet(football.cmd_status, None, self.args(check=60.0))
        self.assertEqual(code, 1)
        self.assertIn("settle hasn't succeeded for over 60 min", out)
        with closing(football.db_open(self.path)) as db:
            football.meta_set(db, "job settle", dict(started=NOW - 99, finished=NOW - 90, ok=True, ok_at=NOW - 90))
            db.commit()
        self.assertEqual(self.quiet(football.cmd_status, None, self.args(check=60.0))[0], 0)


class Logs(unittest.TestCase):
    def test_log_file_rolls_over(self):
        with tempfile.TemporaryDirectory() as d:
            log = football.LogFile(os.path.join(d, "run.log"), size=100, keep=2)
            for i in range(50):
                log.write(f"line {i:03}\n")
            self.assertEqual(sorted(os.listdir(d)), ["run.log", "run.log.1", "run.log.2"])
            self.assertLessEqual(os.path.getsize(os.path.join(d, "run.log")), 110)

    def test_output_never_fails(self):
        closed = io.StringIO()
        closed.close()
        out = football.Tee(closed)
        out.write("x")
        out.flush()


class Supervisor(unittest.TestCase):
    def test_worker_that_crashes_is_started_again(self):
        with tempfile.TemporaryDirectory() as d:
            counter, script = os.path.join(d, "n"), os.path.join(d, "worker.py")
            with open(script, "w") as f:
                f.write(textwrap.dedent(f"""
                    import os, sys
                    path = {counter!r}
                    n = int(open(path).read()) + 1 if os.path.exists(path) else 1
                    open(path, "w").write(str(n))
                    sys.exit(0 if n == 3 else 3)
                    """))
            logs = []
            self.assertEqual(football.supervise([sys.executable, script], logs.append, first_wait=0.05,
                                                max_wait=0.1), 0)
            with open(counter) as f:
                self.assertEqual(f.read(), "3")
            self.assertEqual(len(logs), 2)
            self.assertIn("exit code 3", logs[0])

    def test_watchdog_restarts_a_stuck_worker(self):
        hb, exits, logs = football.Heartbeat(), [], []
        hb.until = time.monotonic() - 10            # it said it would be back 10 s ago
        api = argparse.Namespace(base="https://melbet-a.test", host="melbet-a.test", bases=["https://melbet-a.test"])

        def fake_exit(code):
            exits.append(code)
            raise SystemExit
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.db")
            football.db_open(path).close()
            with self.assertRaises(SystemExit):
                football.watchdog(hb, path, logs.append, limit=1, interval=0.01, exit=fake_exit, api=api)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(football.meta_get(db, "stuck")["base"], "https://melbet-a.test")
        self.assertEqual(exits, [75])
        self.assertIn("on melbet-a.test", logs[0])

    def test_worker_stops_when_its_supervisor_goes(self):
        code = textwrap.dedent(f"""
            import sys, threading, time
            sys.path.insert(0, {REPO!r})
            import football
            threading.Thread(target=football.watch_supervisor, args=(print,), daemon=True).start()
            try:
                print("ready", flush=True)
                for _ in range(600):
                    time.sleep(0.1)
                print("still running")
            except KeyboardInterrupt:
                print("stopped cleanly", flush=True)
            """)
        child = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 text=True)
        self.assertEqual(child.stdout.readline().strip(), "ready")
        child.stdin.close()
        child.stdin = None          # or Python 3.10's communicate() flushes the closed pipe
        out, _ = child.communicate(timeout=60)
        self.assertIn("stopped cleanly", out)


if __name__ == "__main__":
    unittest.main()
