#!/usr/bin/env python3
"""Discover the football (soccer) feed endpoints of a Melbet mirror.

Melbet runs on the same platform as the 1xBet family, so its odds feed sits
under /service-api/{LineFeed,LiveFeed}/... (sport id 1 = football).

Steps:
  1. Load the page and its JS bundles, and pull every API-looking path out of them
     (this finds new endpoints such as topChamps, leftMenuSports, expressDay).
     Skipped when the page redirects by region; the API itself does not redirect.
  2. Probe the known football endpoints with the site's parameters
     (country=213 / Ethiopia, gr=882, partner/ref=8, lng=en).
  3. Save each JSON response to samples/ and write ENDPOINTS.md.

Usage:  python3 discover.py [--base https://melbet-0905.com]
"""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
OUT = Path(__file__).parent

# Parameter ORDER MATTERS: the feed answers 406 when it differs from what the
# site's own app sends. LineFeed wants gr last; LiveFeed wants gr right after lng.
C = dict(country=213, partner=8)          # Ethiopia, partner/ref 8
# The newer feed answers 400 without country=213 (not visible in the capture).
M = dict(country=213, fcountry=213, gr=882, lng="en", ref=8)

LINE = "/service-api/LineFeed"
LIVE = "/service-api/LiveFeed"
MAIN = "/service-api/main-line-feed/v1"

PROBES = {
    # name: (path, params)  -- sport id 1 = football
    "line_sports":  (f"{LINE}/GetSportsShortZip", dict(sports=1, lng="en", **C, virtualSports="true", gr=882)),
    "line_champs":  (f"{LINE}/GetChampsZip", dict(sport=1, lng="en", **C, gr=882)),
    "line_matches": (f"{LINE}/Get1x2_VZip", dict(sports=1, count=50, lng="en", mode=4, **C,
                                                 getEmpty="true", gr=882)),
    "live_champs":  (f"{LIVE}/GetChampsZip", dict(sport=1, lng="en", gr=882, **C)),
    "live_matches": (f"{LIVE}/Get1x2_VZip", dict(sports=1, count=50, lng="en", gr=882, mode=4, **C,
                                                 getEmpty="true", noFilterBlockEvent="true")),
    # newer feed, names from the screenshot
    "topChamps":      (f"{MAIN}/topChamps", M),
    "leftMenuSports": (f"{MAIN}/leftMenuSports", M),
    "expressDay":     (f"{MAIN}/expressDay", {"cfView": 3, **M}),
    "betsOnFavoriteEvents": (f"{MAIN}/betsOnFavoriteEvents", {"cfView": 3, **M}),
}

API_RE = re.compile(r"""["'`](/?(?:service-api|web-api|api|LineFeed|LiveFeed|main-line-feed)[A-Za-z0-9_\-/{}$.]*)["'`]""")
NAME_RE = re.compile(r"""["'`]((?:Get|get)[A-Za-z0-9]*Zip|topChamps|leftMenuSports|expressDay|betsOnFavoriteEvents|phone-data|welcome-bonuses)["'`]""")


def session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                      "Accept-Language": "en"})
    return s


def scan_bundles(s, base):
    """Return API paths and endpoint names found in the page's JS."""
    r = s.get(f"{base}/en/line", timeout=30, allow_redirects=False)
    if r.status_code != 200:
        print(f"  page returned {r.status_code} -> {r.headers.get('location')} (geo redirect); skipping JS scan")
        return set(), [], []
    html = r.text
    scripts = {urljoin(base, m) for m in re.findall(r'<script[^>]+src="([^"]+)"', html)}
    paths, names = set(API_RE.findall(html)), set(NAME_RE.findall(html))
    for url in sorted(scripts):
        try:
            js = s.get(url, timeout=30).text
        except requests.RequestException as e:
            print(f"  ! {url}: {e}", file=sys.stderr)
            continue
        paths |= set(API_RE.findall(js))
        names |= set(NAME_RE.findall(js))
    return scripts, sorted(paths), sorted(names)


def probe(s, base):
    (OUT / "samples").mkdir(exist_ok=True)
    results = []
    for name, (path, params) in PROBES.items():
        try:
            r = s.get(base + path, params=params, timeout=30)
            ok = "json" in r.headers.get("content-type", "")
            if ok:
                (OUT / "samples" / f"{name}.json").write_text(json.dumps(r.json(), indent=1, ensure_ascii=False))
            results.append((name, r.url, r.status_code, ok, len(r.content)))
        except requests.RequestException as e:
            results.append((name, base + path, "ERR", False, str(e)[:80]))
        print(f"  {results[-1][2]}  json={results[-1][3]}  {name}")
    # Single-match markets: take a real game id from the line and live lists
    for kind, feed in (("line", LINE), ("live", LIVE)):
        f = OUT / "samples" / f"{kind}_matches.json"
        games = json.loads(f.read_text()).get("Value") or [] if f.exists() else []
        if not games:
            continue
        name, path = f"{kind}_game", f"{feed}/GetGameZip"
        params = dict(id=games[0]["I"], lng="en", isSubGames="true", GroupEvents="true",
                      countevents=250, grMode=4, partner=8, topGroups="", country=213,
                      marketType=1, gr=882)
        r = s.get(base + path, params=params, timeout=30)
        ok = "json" in r.headers.get("content-type", "")
        if ok:
            (OUT / "samples" / f"{name}.json").write_text(json.dumps(r.json(), indent=1, ensure_ascii=False))
        results.append((name, r.url, r.status_code, ok, len(r.content)))
        print(f"  {r.status_code}  json={ok}  {name}")
    return results


def summarize_matches(path):
    """Football fixtures with 1X2 odds from a Get1x2_VZip sample."""
    data = json.loads(path.read_text())
    rows = []
    for g in data.get("Value") or []:
        odds = {e.get("T"): e.get("C") for e in g.get("E", [])}
        rows.append(f"{g.get('I')} | {g.get('L')} | {g.get('O1')} v {g.get('O2')} | "
                    f"1={odds.get(1)} X={odds.get(2)} 2={odds.get(3)}")
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://melbet-0905.com")
    base = ap.parse_args().base.rstrip("/")
    s = session()

    print("Scanning JS bundles...")
    scripts, paths, names = scan_bundles(s, base)
    print(f"  {len(scripts)} scripts, {len(paths)} API paths, {len(names)} endpoint names")

    print("Probing football endpoints...")
    results = probe(s, base)

    md = [f"# Football endpoints for {base}\n", "## Probe results\n",
          "| name | status | json | url |", "|---|---|---|---|"]
    md += [f"| {n} | {st} | {ok} | `{u}` |" for n, u, st, ok, _ in results]
    md += ["\n## API paths found in JS bundles\n"] + [f"- `{p}`" for p in paths]
    md += ["\n## Endpoint names found in JS bundles\n"] + [f"- `{n}`" for n in names]
    for name in ("line_matches", "live_matches"):
        f = OUT / "samples" / f"{name}.json"
        if f.exists():
            md += [f"\n## Sample: {name}\n", "```"] + summarize_matches(f)[:20] + ["```"]
    (OUT / "ENDPOINTS.md").write_text("\n".join(md) + "\n")
    print("Wrote ENDPOINTS.md and samples/")


if __name__ == "__main__":
    main()
