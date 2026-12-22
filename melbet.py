"""Melbet football feed: fixtures (kickoff + odds), live scores, results, settlement.

Every endpoint is public JSON under /service-api. They enforce rules that
README.md documents: a fixed query-parameter order, at most 50 games per
request, and whole-day windows for results.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests

BASE = "https://melbet-0905.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
FOOTBALL = 1
PAGE = 50        # the feed never returns more than 50 games per request
DAY = 86400      # results windows must last exactly 1 or 2 days...
HOUR = 3600      # ...and start on a whole hour (UTC)

# Market groups (G) and outcome types (T), each checked against real odds
# (see README, "Market codes").
MARKETS = {1: "1X2", 8: "Double chance", 2: "Handicap", 17: "Total",
           15: "Home total", 62: "Away total", 19: "Both teams to score",
           14: "Total even/odd", 136: "Correct score"}
PICKS = {1: "1", 2: "X", 3: "2", 4: "1X", 5: "12", 6: "X2", 7: "Home", 8: "Away",
         9: "Over", 10: "Under", 11: "Over", 12: "Under", 13: "Over", 14: "Under",
         180: "Yes", 181: "No", 182: "Even", 183: "Odd"}
SETTLEABLE = {(1, 1), (1, 2), (1, 3), (8, 4), (8, 5), (8, 6), (2, 7), (2, 8),
              (17, 9), (17, 10), (15, 11), (15, 12), (62, 13), (62, 14),
              (19, 180), (19, 181), (14, 182), (14, 183), (136, 731)}

WON, LOST, VOID, HALF_WON, HALF_LOST = "won", "lost", "void", "half-won", "half-lost"


class FeedError(RuntimeError):
    pass


def correct_score(line):
    """Correct-score lines encode home + away/1000: 2.001 -> (2, 1), missing -> (0, 0)."""
    line = line or 0.0
    home = int(line + 1e-9)
    return home, round((line - home) * 1000)


@dataclass
class Odd:
    group: int            # market group, G
    type: int             # outcome type, T
    line: float | None    # P: handicap, total or encoded score; None means 0
    price: float          # decimal odds, C

    @property
    def market(self):
        return MARKETS.get(self.group, f"G{self.group}")

    @property
    def pick(self):
        if self.type == 731:
            return "%d:%d" % correct_score(self.line)
        name = PICKS.get(self.type, f"T{self.type}")
        if self.type in (7, 8):
            return f"{name} {self.line or 0:+g}"
        if 9 <= self.type <= 14:
            return f"{name} {self.line or 0:g}"
        return name

    def as_dict(self):
        return dict(market=self.market, pick=self.pick, group=self.group, type=self.type,
                    line=self.line, price=self.price)


def _odds(entries, group=None):
    return [Odd(group or e["G"], e["T"], e.get("P"), e["C"])
            for e in entries if "C" in e and not e.get("B")]   # B = suspended


@dataclass
class Match:
    id: int
    league: str
    league_id: int
    home: str
    away: str
    kickoff: datetime                      # UTC
    odds: list[Odd] = field(default_factory=list)
    score: tuple[int, int] | None = None   # live only, from here down
    half_time: tuple[int, int] | None = None
    period: str = ""
    minute: str = ""
    red_cards: tuple[int, int] | None = None

    @classmethod
    def from_feed(cls, g):
        m = cls(id=g["I"], league=g.get("L", ""), league_id=g.get("LI"),
                home=g.get("O1", ""), away=g.get("O2", ""),
                kickoff=datetime.fromtimestamp(g["S"], timezone.utc),
                odds=_odds(g.get("E", [])))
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

    def price(self, type_, line=None):
        for o in self.odds:
            if o.type == type_ and (line is None or (o.line or 0) == line):
                return o
        return None

    def as_dict(self, tz=timezone.utc):
        d = dict(id=self.id, league=self.league, league_id=self.league_id,
                 home=self.home, away=self.away,
                 kickoff_utc=self.kickoff.isoformat(),
                 kickoff_local=self.kickoff.astimezone(tz).isoformat(),
                 odds=[o.as_dict() for o in self.odds])
        if self.score is not None:
            d.update(score=self.score, half_time=self.half_time, period=self.period,
                     minute=self.minute, red_cards=self.red_cards)
        return d


SCORE_RE = re.compile(r"\s*(\d+):(\d+)\s*(?:\((.*)\))?\s*$")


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
        m = SCORE_RE.match(g.get("score") or "")
        periods = []
        if m and m[3]:
            for part in m[3].split(","):
                if ":" in part:
                    a, b = part.split(":")
                    periods.append((int(a), int(b)))
        return cls(id=g["id"], league=g.get("champName", ""), league_id=g.get("champId"),
                   home=g.get("opp1", ""), away=g.get("opp2", ""),
                   kickoff=datetime.fromtimestamp(g["dateStart"], timezone.utc),
                   score=g.get("score") or "", headline=(int(m[1]), int(m[2])) if m else None,
                   periods=periods, status=g.get("status") or "", info=g.get("dopInfo") or "",
                   extras={x["title"]: x.get("score", "") for x in g.get("subGame") or [] if x.get("title")})

    @property
    def canceled(self):
        return bool(self.status)

    @property
    def full_time(self):
        """Score after 90 minutes + stoppage time: what football bets settle on."""
        if self.periods:
            first_two = self.periods[:2]
            return sum(p[0] for p in first_two), sum(p[1] for p in first_two)
        return self.headline

    @property
    def half_time(self):
        return self.periods[0] if len(self.periods) >= 2 else None

    @property
    def penalties(self):
        m = SCORE_RE.match(self.extras.get("Penalty Shootout", ""))
        return (int(m[1]), int(m[2])) if m else None

    def as_dict(self, tz=timezone.utc):
        return dict(id=self.id, league=self.league, league_id=self.league_id,
                    home=self.home, away=self.away, kickoff_utc=self.kickoff.isoformat(),
                    kickoff_local=self.kickoff.astimezone(tz).isoformat(),
                    full_time=self.full_time, half_time=self.half_time,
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


def settle(odd: Odd, result: Result):
    """WON, LOST, VOID, HALF_WON or HALF_LOST; None if the market isn't supported.

    Football bets settle on regular time (90 min + stoppage): extra time and
    penalties don't count. A canceled match (any status) voids every bet."""
    if result.canceled:
        return VOID
    if (odd.group, odd.type) not in SETTLEABLE:
        return None
    if result.full_time is None:
        return None
    h, a = result.full_time
    t, p = odd.type, odd.line or 0.0
    simple = {1: h > a, 2: h == a, 3: h < a, 4: h >= a, 5: h != a, 6: h <= a,
              180: h > 0 and a > 0, 181: not (h > 0 and a > 0),
              182: (h + a) % 2 == 0, 183: (h + a) % 2 == 1,
              731: (h, a) == correct_score(odd.line)}
    if t in simple:
        return WON if simple[t] else LOST
    margin = {7: lambda q: h + q - a, 8: lambda q: a + q - h,
              9: lambda q: h + a - q, 10: lambda q: q - h - a,
              11: lambda q: h - q, 12: lambda q: q - h,
              13: lambda q: a - q, 14: lambda q: q - a}[t]
    return _line(margin, p)


def payout(outcome, price, stake=1.0):
    """Amount returned to the bettor, stake included."""
    return stake * {WON: price, HALF_WON: (price + 1) / 2, VOID: 1.0,
                    HALF_LOST: 0.5, LOST: 0.0}[outcome]


# --- client -----------------------------------------------------------------

class Melbet:
    def __init__(self, base=BASE, country=213, partner=8, gr=882, lng="en", delay=0.2):
        self.base, self.delay = base.rstrip("/"), delay
        self.country, self.partner, self.gr, self.lng = country, partner, gr, lng
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json"})

    def _get(self, path, params):
        """GET with retries. params is a list of pairs, sent in that order:
        the feed answers 406/400 to any other order."""
        url = f"{self.base}/service-api/{path}"
        for attempt in range(4):
            try:
                r = self.s.get(url, params=params, timeout=30)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 3:
                    raise
            else:
                if r.status_code == 200:
                    time.sleep(self.delay)
                    return r.json()
                if r.status_code not in (429, 500, 502, 503, 504) or attempt == 3:
                    raise FeedError(f"HTTP {r.status_code} for {r.url}: {r.text[:200]}")
            time.sleep(2 ** attempt)

    # pre-match and live -----------------------------------------------------

    def leagues(self, live=False, hours=None):
        """Football leagues with games: dicts with LI (id), L (name), GC (game count)."""
        if live:
            p = [("sport", FOOTBALL), ("lng", self.lng), ("gr", self.gr),
                 ("country", self.country), ("partner", self.partner)]
        else:
            p = [("sport", FOOTBALL), ("lng", self.lng)]
            p += [("tf", int(hours * 60))] if hours else []
            p += [("country", self.country), ("partner", self.partner), ("gr", self.gr)]
        return self._get(f"{'LiveFeed' if live else 'LineFeed'}/GetChampsZip", p).get("Value") or []

    def _list(self, live, hours=None, league_id=None):
        who = [("champs", league_id)] if league_id else [("sports", FOOTBALL)]
        if live:
            p = who + [("count", PAGE), ("lng", self.lng), ("gr", self.gr), ("mode", 4),
                       ("country", self.country), ("partner", self.partner),
                       ("getEmpty", "true"), ("noFilterBlockEvent", "true")]
        else:
            p = who + [("count", PAGE), ("lng", self.lng)]
            p += [("tf", int(hours * 60))] if hours and not league_id else []
            p += [("mode", 4), ("country", self.country), ("partner", self.partner),
                  ("getEmpty", "true"), ("gr", self.gr)]
        feed = "LiveFeed" if live else "LineFeed"
        return [Match.from_feed(g) for g in self._get(f"{feed}/Get1x2_VZip", p).get("Value") or []]

    def matches(self, live=False, hours=None, league_id=None):
        """Every football match, pre-match (kicking off within `hours`) or live.
        One request when it fits in 50 games, otherwise one per league."""
        games = self._list(live, hours, league_id)
        if len(games) >= PAGE and not league_id:
            found = {}
            for lg in self.leagues(live, hours):
                for m in self._list(live, None, lg["LI"]):
                    found[m.id] = m
            games = list(found.values())
        if hours and not live:
            end = time.time() + hours * 3600
            games = [m for m in games if m.kickoff.timestamp() <= end]
        return sorted(games, key=lambda m: (m.kickoff, m.id))

    def game(self, match_id, live=False):
        """One match with every market, or None if the feed doesn't have it.
        Returns (Match, sub_games); sub-games (1st half, corners, ...) have
        their own ids, which work here too."""
        p = [("id", match_id), ("lng", self.lng), ("isSubGames", "true"), ("GroupEvents", "true"),
             ("countevents", 250), ("grMode", 4), ("partner", self.partner), ("topGroups", ""),
             ("country", self.country), ("marketType", 1), ("gr", self.gr)]
        v = self._get(f"{'LiveFeed' if live else 'LineFeed'}/GetGameZip", p).get("Value")
        if not v or "I" not in v:
            return None
        m = Match.from_feed(v)
        m.odds = [o for grp in v.get("GE", []) for col in grp.get("E", []) for o in _odds(col, grp["G"])]
        subs = [dict(id=x.get("CI"), name=" ".join(filter(None, (x.get("TG"), x.get("PN")))))
                for x in v.get("SG", [])]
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
        return self._get("result/web/api/v2/champs", p).get("items") or []

    def results(self, start, days=1, league_id=None, league_filter=None):
        """Finished football matches that kicked off in [start, start + days).
        start is a unix time, rounded down to the hour; days must be 1 or 2."""
        if league_id:
            ids = [league_id]
        else:
            ids = [c["id"] for c in self.result_leagues(start, days)
                   if not league_filter or re.search(league_filter, c["name"], re.I)]
        out = []
        for cid in ids:
            data = self._get("result/web/api/v3/games", self._rparams(start, days, champId=cid))
            out += [Result.from_api(g) for g in data.get("items") or []]
        return sorted(out, key=lambda r: (r.kickoff, r.id))
