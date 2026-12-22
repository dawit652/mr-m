"""Melbet football feed: every league and match, kickoff times, odds, live
scores, results and settlement.

Every endpoint is public JSON under /service-api. The API enforces rules that
README.md documents:
- a fixed query-parameter order;
- at most 50 games per list request;
- at most `countevents` prices per match;
- results windows of whole days that start on a whole hour.

The client keeps going when the site doesn't: it retries network errors, 5xx and
answers that aren't JSON, waits out the rate limit, moves to another mirror when
one stops answering, and follows Melbet when it moves to a new domain.
"""
from __future__ import annotations

import random
import re
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests

__version__ = "1.1.0"
BASE = "https://melbet-0905.com"
# Mirrors, tried in this order when one stops answering. Since December 2026 melbet-0905.com's
# web pages redirect to melbet.org; its data feed still answers on melbet-0905.com.
MIRRORS = (BASE, "https://melbet.org")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
FOOTBALL = 1
PAGE = 50            # a list request never returns more than 50 games
ALL_MARKETS = 10000  # countevents: a match request returns at most this many prices
DAY = 86400          # results windows must last exactly 1 or 2 days...
HOUR = 3600          # ...and start on a whole hour (UTC)
MAX_DELAY = 2.0      # seconds between requests, at most, after Melbet's rate limit (HTTP 429)
TIMEOUT = (10, 30)   # seconds to connect, and to wait for each part of an answer
RETRY_WAITS = (1, 3, 10, 30, 60, 60, 60)    # after a failed try: 8 tries in all, about 4 minutes
RATE_LIMIT_WAITS = (2, 5, 10, 20, 30, 60, 60, 60, 60, 60)   # after each 429: about 6 minutes in all
WRONG_REQUEST = (400, 406, 422)             # our request is wrong: trying again can't help
BAD_DATA = (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError)

# Market groups (G) and outcome types (T) whose meaning was verified against
# real prices (README, "Market codes"). Prices in other groups are collected
# and shown with their raw codes, but never settled.
MARKETS = {1: "1X2", 8: "Double chance", 2: "Handicap", 17: "Total",
           15: "Home total", 62: "Away total", 19: "Both teams to score",
           14: "Total even/odd", 136: "Correct score",
           99: "Asian total", 2854: "Asian handicap"}
PICKS = {1: "1", 2: "X", 3: "2", 4: "1X", 5: "12", 6: "X2", 7: "Home", 8: "Away",
         9: "Over", 10: "Under", 11: "Over", 12: "Under", 13: "Over", 14: "Under",
         180: "Yes", 181: "No", 182: "Even", 183: "Odd",
         3827: "Over", 3828: "Under", 3829: "Home", 3830: "Away"}
SETTLEABLE = {(1, 1), (1, 2), (1, 3), (8, 4), (8, 5), (8, 6), (2, 7), (2, 8),
              (17, 9), (17, 10), (15, 11), (15, 12), (62, 13), (62, 14),
              (19, 180), (19, 181), (14, 182), (14, 183), (136, 731),
              (99, 3827), (99, 3828), (2854, 3829), (2854, 3830)}
HANDICAPS = {7, 8, 3829, 3830}
TOTALS = {9, 10, 11, 12, 13, 14, 3827, 3828}

# Sub-games whose score the results publish: (stat, period) -> scope.
SCOPES = {("", ""): "match", ("", "1st half"): "1st half", ("", "2nd half"): "2nd half",
          ("Corners", ""): "corners", ("Corners", "1st half"): "corners 1st half",
          ("Corners", "2nd half"): "corners 2nd half"}

WON, LOST, VOID, HALF_WON, HALF_LOST = "won", "lost", "void", "half-won", "half-lost"
SETTLED = (WON, HALF_WON, VOID, HALF_LOST, LOST)
UNSUPPORTED = "unsupported"   # market or scope not verified: settle it by hand
NO_DATA = "no-data"           # the result doesn't include this scope (e.g. no corners)
CHECK = "check"               # unusual result status (not a cancellation): settle by hand


class FeedError(RuntimeError):
    pass


def correct_score(line):
    """Correct-score lines encode home + away/1000: 2.001 -> (2, 1), missing -> (0, 0)."""
    line = line or 0.0
    home = int(line + 1e-9)
    return home, round((line - home) * 1000)


def scope_of(stat, period):
    """Scope name of a sub-game, e.g. ('Corners', '1st half') -> 'corners 1st half'."""
    stat, period = stat or "", period or ""
    return SCOPES.get((stat, period)) or f"{stat} {period}".strip().lower()


@dataclass
class Odd:
    group: int            # market group, G
    type: int             # outcome type, T
    line: float | None    # P: handicap, total or encoded score; None means 0
    price: float          # decimal odds, C
    text: str = ""        # the price exactly as the site shows it, CV
    player: str = ""      # players' stats: whose price it is, PL.N

    @property
    def market(self):
        return MARKETS[self.group] if self.settleable else f"G{self.group}"

    @property
    def pick(self):
        if not self.settleable:
            return (f"T{self.type}" + (f" {self.player}" if self.player else "")
                    + (f" ({self.line:g})" if self.line is not None else ""))
        if self.type == 731:
            return "%d:%d" % correct_score(self.line)
        if self.type in HANDICAPS:
            return f"{PICKS[self.type]} {self.line or 0:+g}"
        if self.type in TOTALS:
            return f"{PICKS[self.type]} {self.line or 0:g}"
        return PICKS[self.type]

    @property
    def shown(self):
        return self.text or f"{self.price:g}"

    @property
    def settleable(self):
        return (self.group, self.type) in SETTLEABLE

    def as_dict(self):
        d = dict(market=self.market, pick=self.pick, group=self.group, type=self.type,
                 line=self.line, price=self.price, price_text=self.shown, settleable=self.settleable)
        if self.player:
            d["player"] = self.player
        return d


def _odds(entries, group=None):
    out = []
    for e in entries or []:
        try:
            if "C" in e and not e.get("B"):     # B = suspended
                out.append(Odd(group or e["G"], e["T"], e.get("P"), e["C"], e.get("CV", ""),
                               (e.get("PL") or {}).get("N", "")))
        except BAD_DATA:
            continue          # one price in a shape we can't read: keep the others
    return out


def _more_lines(g):
    """The other handicap and total lines of a game in a list: the feed sends them apart from
    the main prices (E), in AE, and repeats some main ones there."""
    try:
        main = {(e.get("G"), e.get("T"), e.get("P") or 0.0) for e in g.get("E") or []}
        return [o for block in g.get("AE") or [] for o in _odds(block.get("ME"), block.get("G"))
                if (o.group, o.type, o.line or 0.0) not in main]
    except BAD_DATA:
        return []             # never lose the match, or its main prices, over these


@dataclass
class Match:
    id: int
    league: str
    league_id: int
    home: str
    away: str
    kickoff: datetime                      # UTC
    odds: list[Odd] = field(default_factory=list)
    prices_expected: int | None = None     # EC: how many prices Melbet has for the match
    score: tuple[int, int] | None = None   # live only, from here down
    half_time: tuple[int, int] | None = None
    period: str = ""
    minute: str = ""
    red_cards: tuple[int, int] | None = None
    priced: bool = True     # False: from a listing without prices (the saved ones still stand)

    @classmethod
    def from_feed(cls, g):
        m = cls(id=g["I"], league=g.get("L") or g.get("LE", ""), league_id=g.get("LI"),
                home=g.get("O1", ""), away=g.get("O2", ""),
                kickoff=datetime.fromtimestamp(g["S"], timezone.utc),
                odds=_odds(g.get("E", [])) + _more_lines(g), prices_expected=g.get("EC"))
        sc = g.get("SC")
        if sc is not None:
            fs = sc.get("FS") or {}
            m.score = (fs.get("S1", 0), fs.get("S2", 0))
            m.period = sc.get("CPS", "")        # "" until kickoff ("Starting in ..." in SLS)
            # TS = seconds played; SLS is text such as "31 minutes" or "Event in progress"
            m.minute = f"{sc['TS'] // 60}'" if sc.get("TS") is not None else sc.get("SLS", "")
            for p in sc.get("PS") or []:
                if p.get("Key") == 1 and sc.get("CP", 1) >= 2:
                    v = p.get("Value") or {}
                    m.half_time = (v.get("S1", 0), v.get("S2", 0))
            for block in sc.get("ST") or []:
                for st in block.get("Value") or []:
                    if block.get("Key") == 0 and st.get("ID") == 71:
                        m.red_cards = (int(st.get("S1") or 0), int(st.get("S2") or 0))
        return m

    def price(self, type_, line=None, group=None):
        for o in self.odds:
            if o.type == type_ and (line is None or (o.line or 0) == line) \
                    and (group is None or o.group == group):
                return o
        return None

    def as_dict(self, tz=timezone.utc):
        d = dict(id=self.id, league=self.league, league_id=self.league_id,
                 home=self.home, away=self.away,
                 kickoff_utc=self.kickoff.isoformat(),
                 kickoff_local=self.kickoff.astimezone(tz).isoformat(),
                 prices_expected=self.prices_expected, odds=[o.as_dict() for o in self.odds])
        if self.score is not None:
            d.update(score=self.score, half_time=self.half_time, period=self.period,
                     minute=self.minute, red_cards=self.red_cards)
        return d


SCORE_RE = re.compile(r"\s*(\d+):(\d+)\s*(?:\((.*)\))?\s*$")


def parse_score(text):
    """'3:2 (2:1,0:1,0:0,1:0)' -> ((3, 2), [(2, 1), (0, 1), (0, 0), (1, 0)])."""
    m = SCORE_RE.match(text or "")
    if not m:
        return None, []
    periods = []
    for part in (m[3] or "").split(","):
        if ":" in part:
            a, b = part.split(":")
            periods.append((int(a), int(b)))
    return (int(m[1]), int(m[2])), periods


def regular_time(headline, periods):
    """The first two periods (90 min + stoppage), or the headline if there aren't two."""
    if len(periods) >= 2:
        return sum(p[0] for p in periods[:2]), sum(p[1] for p in periods[:2])
    return headline


@dataclass
class Result:
    id: int
    league: str
    league_id: int
    home: str
    away: str
    kickoff: datetime
    score: str                              # as published: "3:2 (2:1,0:1,0:0,1:0)"
    headline: tuple[int, int] | None        # includes extra time and the shootout "goal"
    periods: list[tuple[int, int]]          # 1st half, 2nd half[, extra time, shootout]
    status: str                             # "" or e.g. "Match canceled"
    info: str                               # dopInfo: round, "Final", ...
    extras: dict[str, str]                  # sub-games: Corners, Penalty Shootout, ...

    @classmethod
    def from_api(cls, g):
        headline, periods = parse_score(g.get("score"))
        return cls(id=g["id"], league=g.get("champName", ""), league_id=g.get("champId"),
                   home=g.get("opp1", ""), away=g.get("opp2", ""),
                   kickoff=datetime.fromtimestamp(g["dateStart"], timezone.utc),
                   score=g.get("score") or "", headline=headline, periods=periods,
                   status=g.get("status") or "", info=g.get("dopInfo") or "",
                   extras={x["title"]: x.get("score", "") for x in g.get("subGame") or [] if x.get("title")})

    @property
    def canceled(self):
        return "cancel" in self.status.lower()

    @property
    def full_time(self):
        """Score after 90 minutes + stoppage time: what football bets settle on."""
        return regular_time(self.headline, self.periods)

    @property
    def half_time(self):
        return self.periods[0] if len(self.periods) >= 2 else None

    @property
    def penalties(self):
        return parse_score(self.extras.get("Penalty Shootout"))[0]

    def score_for(self, scope):
        """The score a scope settles on, or None when the result doesn't have it."""
        if scope == "match":
            return self.full_time
        half = 1 if scope.endswith("2nd half") else 0
        if scope in ("1st half", "2nd half"):
            return self.periods[half] if len(self.periods) >= 2 else None
        if scope in ("corners", "corners 1st half", "corners 2nd half"):
            headline, periods = parse_score(self.extras.get("Corners"))
            if scope == "corners":
                return regular_time(headline, periods)
            return periods[half] if len(periods) >= 2 else None
        return None

    def as_dict(self, tz=timezone.utc):
        return dict(id=self.id, league=self.league, league_id=self.league_id,
                    home=self.home, away=self.away, kickoff_utc=self.kickoff.isoformat(),
                    kickoff_local=self.kickoff.astimezone(tz).isoformat(),
                    full_time=self.full_time, half_time=self.half_time,
                    second_half=self.score_for("2nd half"), corners=self.score_for("corners"),
                    extra_time=len(self.periods) > 2, penalties=self.penalties,
                    status=self.status or "finished", score=self.score, info=self.info,
                    extras=self.extras)


# --- settlement -------------------------------------------------------------

def _sign(x):
    return (x > 0) - (x < 0)


def _line(margin, line):
    """Settle a handicap/total. margin(line) > 0 wins, == 0 is a push.
    Quarter lines (2.25, -0.75, ...) put half the stake on each neighbouring line."""
    if (line * 4) % 2 == 1:
        a, b = _sign(margin(line - 0.25)), _sign(margin(line + 0.25))
        if a == b:
            return {1: WON, 0: VOID, -1: LOST}[a]
        return HALF_WON if 1 in (a, b) else HALF_LOST
    return {1: WON, 0: VOID, -1: LOST}[_sign(margin(line))]


def settle(odd: Odd, result: Result, scope="match"):
    """Outcome of one price: won, lost, void, half-won or half-lost; otherwise
    unsupported (market or scope not verified), no-data (the result lacks the
    scope's score) or check (unusual result status). Those last three must be
    settled by hand.

    Football bets settle on regular time (90 min + stoppage): extra time and
    penalties don't count. A canceled match voids every bet."""
    if result.canceled:
        return VOID
    if result.status:
        return CHECK
    if not odd.settleable or scope not in SCOPES.values():
        return UNSUPPORTED
    score = result.score_for(scope)
    if score is None:
        return NO_DATA
    h, a = score
    t, p = odd.type, odd.line or 0.0
    simple = {1: h > a, 2: h == a, 3: h < a, 4: h >= a, 5: h != a, 6: h <= a,
              180: h > 0 and a > 0, 181: not (h > 0 and a > 0),
              182: (h + a) % 2 == 0, 183: (h + a) % 2 == 1,
              731: (h, a) == correct_score(odd.line)}
    if t in simple:
        return WON if simple[t] else LOST
    home = lambda q: h + q - a
    away = lambda q: a + q - h
    over = lambda q: h + a - q
    under = lambda q: q - h - a
    margin = {7: home, 3829: home, 8: away, 3830: away, 9: over, 3827: over,
              10: under, 3828: under, 11: lambda q: h - q, 12: lambda q: q - h,
              13: lambda q: a - q, 14: lambda q: q - a}[t]
    return _line(margin, p)


def payout(outcome, price, stake=1.0):
    """Amount returned to the bettor, stake included (None if not settled)."""
    return {WON: stake * price, HALF_WON: stake * (price + 1) / 2, VOID: stake,
            HALF_LOST: stake / 2, LOST: 0.0}.get(outcome)


# --- client -----------------------------------------------------------------

class Melbet:
    """Client for the site's public JSON API.

    base is a mirror, or several (a list or a comma-separated string) tried in order: when
    one stops answering, the client moves to the next, and when every one has failed it asks
    their home pages where Melbet has moved (a retired mirror redirects to its successor).
    beat, when set, is called with how many seconds the client expects to wait, before each
    request and each pause: the `run` worker's watchdog listens to it."""

    def __init__(self, base=MIRRORS, country=213, partner=8, gr=882, lng="en", delay=0.25,
                 progress=False):
        bases = base.split(",") if isinstance(base, str) else base
        self.bases = list(dict.fromkeys(b.strip().rstrip("/") for b in bases if b and b.strip())) or [BASE]
        self.base = self.bases[0]
        self.delay = self.min_delay = delay
        self.progress = progress
        self.country, self.partner, self.gr, self.lng = country, partner, gr, lng
        self.coverage = []   # after matches(): per league, Melbet's game count and games fetched
        self.failed = []     # after matches() or results(): leagues that couldn't be fetched
        self.malformed = 0   # games or results sent in a shape that couldn't be read (skipped)
        self.beat = lambda expect=0.0: None
        self._ok = self._misses = 0
        self._looked = None  # when the mirrors' home pages were last asked where Melbet is
        self.s = None
        self._new_session()

    @property
    def host(self):
        return urllib.parse.urlsplit(self.base).netloc

    def _new_session(self):
        old, self.s = self.s, requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json"})
        if old is not None:
            old.close()

    def _get(self, path, params):
        """GET JSON from the API. params is a list of pairs, sent in that order: the feed
        answers 406/400 to any other order.

        Anything short of a wrong request is tried again: network errors, 5xx, an answer that
        isn't JSON (a block or maintenance page), 403/404 from a retired mirror. Two failures
        in a row on one mirror move to the next, which is tried at once; once every mirror has
        failed, the waits grow (8 tries on one mirror, about 4 minutes, plus two for each other
        mirror). Melbet's rate limit (429) makes it wait, then go more slowly."""
        problems, failed_here, step, limited = [], set(), -1, 0
        while True:
            self.beat(sum(TIMEOUT) + 5)
            try:
                r = self.s.get(f"{self.base}/service-api/{path}", params=params, timeout=TIMEOUT)
            except requests.RequestException as e:
                problem = type(e).__name__
                self._new_session()              # its pooled connections may be broken
            else:
                if r.status_code == 200:
                    try:
                        data = r.json()
                    except ValueError:
                        data = None
                    if isinstance(data, dict):
                        if r.history:            # the mirror redirected: go there directly
                            self._moved(r.url)
                        self._answered()
                        return data
                    problem = f"HTTP 200 but not JSON ({r.headers.get('Content-Type') or 'no type'})"
                elif r.status_code == 429 and limited < len(RATE_LIMIT_WAITS):
                    # Melbet's limit: full match pages count more than lists, and a block can
                    # last a few minutes. Wait it out, then go a little slower.
                    self._slow_down()
                    self._wait(RATE_LIMIT_WAITS[limited])
                    limited += 1
                    continue
                elif r.status_code in WRONG_REQUEST:
                    raise FeedError(f"HTTP {r.status_code} for {r.url}: {r.text[:200]}")
                else:
                    problem = f"HTTP {r.status_code}"
            problems.append(f"{self.host}: {problem}")
            failed_here.add(self.base)
            if len(problems) >= len(RETRY_WAITS) + 1 + 2 * (len(self.bases) - 1):
                raise FeedError(f"Melbet did not answer {path} in {len(problems)} tries: "
                                + "; ".join(dict.fromkeys(problems)))
            if self._missed(problem) and self.base not in failed_here:
                step = 0                          # a mirror that hasn't failed yet: try it now
            else:
                step = min(step + 1, len(RETRY_WAITS) - 1)
            self._wait(RETRY_WAITS[step])

    def _answered(self):
        self._misses = 0
        self._ok += 1
        if self.delay > self.min_delay and self._ok >= 200:    # calm for a while: speed up again
            self.delay = max(self.min_delay, round(self.delay / 1.5, 2))
            self._ok = 0
        self.beat(self.delay + 5)
        time.sleep(self.delay)

    def _slow_down(self):
        self._ok = 0
        if self.delay < MAX_DELAY:
            self.delay = min(round(self.delay * 1.5, 2), MAX_DELAY)
            print(f"  Melbet rate limit: slowing to one request every {self.delay:g}s",
                  file=sys.stderr, flush=True)

    def _wait(self, seconds):
        seconds *= random.uniform(0.8, 1.2)       # spread out, so that retries don't come in step
        self.beat(seconds + 5)
        time.sleep(seconds)

    def _missed(self, problem):
        """After two failures in a row on one mirror, move to the next one (True if it did);
        after the last one, ask the mirrors' home pages whether Melbet has moved."""
        self._misses += 1
        if self._misses < 2:
            return False
        self._misses = 0
        i = self.bases.index(self.base)
        if i == len(self.bases) - 1:
            self._discover()
        nxt = self.bases[(i + 1) % len(self.bases)]
        if nxt != self.base:
            print(f"  Melbet: {self.host} is not answering ({problem}); switching to "
                  f"{urllib.parse.urlsplit(nxt).netloc}", file=sys.stderr, flush=True)
            self.base = nxt
            return True
        return False

    def _discover(self):
        """Ask each mirror's home page where the site lives now: Melbet redirects a retired
        mirror to its successor (melbet-0905.com's pages go to melbet.org). At most every 10 min."""
        now = time.monotonic()
        if self._looked is not None and now - self._looked < 600:
            return
        self._looked = now
        for base in list(self.bases):
            self.beat(sum(TIMEOUT) + 5)
            try:
                r = self.s.get(base + "/", timeout=TIMEOUT, allow_redirects=False)
            except requests.RequestException:
                continue
            if r.is_redirect:
                self._add_mirror(urllib.parse.urljoin(base + "/", r.headers["Location"]), base)

    def _moved(self, url):
        new = self._add_mirror(url, self.base)
        if new and new != self.base:
            self.base = new

    def _add_mirror(self, url, came_from=None):
        """Add the site at url to the mirrors if it is a Melbet site; return it (None if not)."""
        u = urllib.parse.urlsplit(str(url))
        if u.scheme not in ("http", "https") or \
                not any(label.startswith("melbet") for label in (u.hostname or "").split(".")):
            return None
        base = f"{u.scheme}://{u.netloc}"
        if base not in self.bases:
            self.bases.append(base)
            if came_from:
                print(f"  Melbet: {urllib.parse.urlsplit(came_from).netloc} redirects to {u.netloc}: "
                      f"added it as a mirror", file=sys.stderr, flush=True)
        return base

    def remember(self, learned=(), avoid=None):
        """Start from what an earlier run learned: the mirrors Melbet redirected it to are added
        after the given ones, and the mirror `avoid` (one a run got stuck on) is tried last."""
        for base in learned:
            self._add_mirror(base)
        if avoid in self.bases and len(self.bases) > 1:
            self.bases.remove(avoid)
            self.bases.append(avoid)
            self.base = self.bases[0]

    def _say(self, text):
        if self.progress:
            print(text, file=sys.stderr, flush=True)

    @staticmethod
    def _feed(live):
        return "LiveFeed" if live else "LineFeed"

    def _match(self, g):
        """A Match from a feed game, or None (counted in self.malformed) if it can't be read."""
        try:
            return Match.from_feed(g)
        except BAD_DATA:
            self.malformed += 1
            return None

    # leagues and matches -----------------------------------------------------

    def leagues(self, live=False, hours=None):
        """Football leagues: dicts with LI (id), L (name), GC (Melbet's game count).
        hours limits pre-match to leagues with a game kicking off in that time."""
        if live:
            p = [("sport", FOOTBALL), ("lng", self.lng), ("gr", self.gr),
                 ("country", self.country), ("partner", self.partner)]
        else:
            p = [("sport", FOOTBALL), ("lng", self.lng)]
            p += [("tf", int(hours * 60))] if hours else []
            p += [("country", self.country), ("partner", self.partner), ("gr", self.gr)]
        return [lg for lg in self._get(f"{self._feed(live)}/GetChampsZip", p).get("Value") or []
                if isinstance(lg, dict) and lg.get("LI")]

    def _list(self, live, league_id=None):
        """One list request: up to 50 games with their main prices."""
        who = [("champs", league_id)] if league_id else [("sports", FOOTBALL)]
        if live:
            p = who + [("count", PAGE), ("lng", self.lng), ("gr", self.gr), ("mode", 4),
                       ("country", self.country), ("partner", self.partner),
                       ("getEmpty", "true"), ("noFilterBlockEvent", "true")]
        else:
            p = who + [("count", PAGE), ("lng", self.lng), ("mode", 4),
                       ("country", self.country), ("partner", self.partner),
                       ("getEmpty", "true"), ("gr", self.gr)]
        games = self._get(f"{self._feed(live)}/Get1x2_VZip", p).get("Value") or []
        return [m for m in map(self._match, games) if m]

    def _champ(self, league_id, live=False):
        """Every game of one league, without prices: no 50-game cap."""
        p = [("champ", league_id), ("lng", self.lng), ("country", self.country),
             ("partner", self.partner), ("gr", self.gr)]
        games = (self._get(f"{self._feed(live)}/GetChampZip", p).get("Value") or {}).get("G") or []
        return [g for g in games if isinstance(g, dict) and g.get("I")]

    def league_matches(self, league, live=False, thorough=True, fresh=frozenset()):
        """Every game of one league (a dict from leagues()), with prices: the union of the
        price list and the full league listing. Games only in the listing (past the price
        list's 50) are fetched one by one, except those in `fresh` (their saved prices are
        recent), which come without prices (priced=False).

        thorough=False skips the full listing when the price list is evidently complete:
        under 50 games and at least Melbet's count for the league. Checked on all 182
        leagues on 2026-12-22, the listing then never had a game the list lacked."""
        games = self._list(live, league["LI"])
        counted = league.get("GC") or 0
        listed = thorough or len(games) >= PAGE or len(games) < counted
        missing = []
        if listed:
            have = {m.id for m in games}
            missing = [g for g in self._champ(league["LI"], live) if g["I"] not in have]
        for g in missing:
            found = None if g["I"] in fresh else self.game(g["I"], live, main_only=True)
            m = found[0] if found else self._match(g)
            if m is None:
                continue
            m.priced = bool(found)
            games.append(m)
        self.coverage.append(dict(league=league.get("L", ""), counted=counted, fetched=len(games),
                                  listing_only=len(missing), listing=listed))
        return games

    def matches(self, live=False, hours=None, league_filter=None, thorough=True, fresh=frozenset()):
        """Every football match Melbet lists: pre-match (optionally only those
        kicking off within `hours`) or live; league_filter is a regex on league
        names; thorough and fresh: see league_matches. Afterwards self.coverage holds,
        per league, Melbet's summary count (GC, which can lag) and the number of games
        fetched, and self.failed the leagues that kept failing: they are skipped, so one
        league's trouble costs nothing else (after three in a row it stops: then it's
        Melbet that is down, not a league).
        Live uses one request when that is clearly complete (under 50 games and
        equal to the summary counts), otherwise it goes league by league."""
        every = self.leagues(live, None if live else hours)
        leagues = [lg for lg in every if not league_filter or re.search(league_filter, lg.get("L", ""), re.I)]
        self.failed, self.malformed = [], 0
        if live:
            games = self._list(True)
            if len(games) < PAGE and len(games) == sum(lg.get("GC", 0) for lg in every):
                ids = {lg["LI"] for lg in leagues}
                games = [m for m in games if m.league_id in ids]
                self.coverage = [dict(league=lg.get("L", ""), counted=lg.get("GC", 0), listing_only=0, listing=False,
                                      fetched=sum(m.league_id == lg["LI"] for m in games)) for lg in leagues]
                return sorted(games, key=lambda m: (m.kickoff, m.id))
        found, self.coverage, streak = {}, [], 0
        for i, lg in enumerate(leagues, 1):
            if i % 25 == 0 or i == len(leagues):
                self._say(f"  {i}/{len(leagues)} leagues")
            try:
                games = self.league_matches(lg, live, thorough, fresh)
            except Exception as e:      # this league only: the others carry on
                self.failed.append(f"{lg.get('L') or lg['LI']}: {type(e).__name__}: {e}"[:300])
                streak += 1
                if streak == 3 and i < len(leagues):
                    self.failed.append(f"{len(leagues) - i} more leagues not tried: Melbet is not answering")
                    break
                continue
            streak = 0
            for m in games:
                found[m.id] = m
        games = list(found.values())
        if hours and not live:
            end = time.time() + hours * 3600
            games = [m for m in games if m.kickoff.timestamp() <= end]
        return sorted(games, key=lambda m: (m.kickoff, m.id))

    def game(self, match_id, live=False, expected=None, main_only=False):
        """One match (or sub-game) with all its prices, or None if the feed doesn't
        have it. expected is the feed's own price count (EC) when known: Melbet's
        rate limit tolerates asking for about that many far better than for
        thousands. A response that comes back cut short is asked for again in
        full. main_only asks for the first 100 prices (the main markets).
        Returns (Match, sub_games); each sub-game is a dict with its id, stat,
        period, scope and price count."""
        want = 100 if main_only else (expected + 50 if expected else 1000)
        for _ in range(3):
            p = [("id", match_id), ("lng", self.lng), ("isSubGames", "true"), ("GroupEvents", "true"),
                 ("countevents", want), ("grMode", 4), ("partner", self.partner), ("topGroups", ""),
                 ("country", self.country), ("marketType", 1), ("gr", self.gr)]
            v = self._get(f"{self._feed(live)}/GetGameZip", p).get("Value")
            if not isinstance(v, dict) or "I" not in v:
                return None
            sent = sum(len(col) for grp in v.get("GE") or [] for col in grp.get("E") or [])
            if main_only or sent < want or (v.get("EC") or 0) <= sent:
                break
            want = min(v["EC"] + 50, ALL_MARKETS)       # cut short: ask for all of them
        m = Match.from_feed(v)
        m.odds = [o for grp in v.get("GE") or [] for col in grp.get("E") or [] for o in _odds(col, grp.get("G"))]
        # pre-match sub-games are fetched by CI, live ones (which have no CI) by I
        subs = [dict(id=x.get("CI") or x.get("I"), stat=x.get("TG") or "", period=x.get("PN") or "",
                     scope=scope_of(x.get("TG"), x.get("PN")), prices=x.get("EC"))
                for x in v.get("SG") or [] if x.get("CI") or x.get("I")]
        return m, subs

    # results -----------------------------------------------------------------

    def _rparams(self, start, days, **extra):
        start = int(start) // HOUR * HOUR          # the API answers 400 otherwise
        p = dict(country=self.country, dateFrom=start, dateTo=start + days * DAY,
                 fcountry=self.country, gr=self.gr, lng=self.lng, ref=self.partner, **extra)
        return sorted(p.items())       # the results API wants alphabetical order

    def result_leagues(self, start, days=1):
        """Leagues with finished football games that kicked off in [start, start + days)."""
        p = self._rparams(start, days, sportIds=FOOTBALL)
        return [c for c in self._get("result/web/api/v2/champs", p).get("items") or []
                if isinstance(c, dict) and c.get("id")]

    def results(self, start, days=1, league_id=None, league_filter=None):
        """Finished football matches that kicked off in [start, start + days).
        start is a unix time, rounded down to the hour; days must be 1 or 2.
        Results only list a match once it has finished (checked on 2026-12-22 against
        111 matches in play). For one league_id, a failure raises; across leagues, a
        league that keeps failing is skipped and listed in self.failed."""
        if league_id:
            ids = [league_id]
        else:
            ids = [c["id"] for c in self.result_leagues(start, days)
                   if not league_filter or re.search(league_filter, c.get("name", ""), re.I)]
            self.failed = []
        out, streak = [], 0
        for i, cid in enumerate(ids, 1):
            if len(ids) > 20 and i % 20 == 0:
                self._say(f"  results: league {i}/{len(ids)}")
            try:
                data = self._get("result/web/api/v3/games", self._rparams(start, days, champId=cid))
            except Exception as e:
                if league_id:
                    raise
                self.failed.append(f"league {cid}: {type(e).__name__}: {e}"[:300])
                streak += 1
                if streak == 3 and i < len(ids):
                    self.failed.append(f"{len(ids) - i} more leagues not tried: Melbet is not answering")
                    break
                continue
            streak = 0
            for g in data.get("items") or []:
                try:
                    out.append(Result.from_api(g))
                except BAD_DATA:
                    self.malformed += 1
        return sorted(out, key=lambda r: (r.kickoff, r.id))
