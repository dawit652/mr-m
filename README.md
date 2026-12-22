# mr-m: Melbet football endpoints

The football (sport id `1`) feed endpoints of `melbet-0905.com`, found by probing the site
(2026-12-22). `discover.py` checks them all again and saves sample responses to `samples/`.

```bash
python3 discover.py            # or: --base https://<other-mirror>
```

Base: `https://melbet-0905.com/service-api`. No login, cookies or special headers are needed:
any browser User-Agent works. The HTML pages redirect by region (308 to melbet.org), but the API does not.

## ⚠️ Parameter order matters

The old feed (`LineFeed`/`LiveFeed`) answers **406 NotAcceptable** if the query parameters are not
in the order the site's own app sends them. Use the exact URLs below. The patterns:
- **LineFeed:** `gr=882` goes **last**.
- **LiveFeed:** `gr=882` goes **right after `lng`**.

Site parameters: `country=213` (Ethiopia), `partner=8` / `ref=8`, `gr=882`, `lng=en`.

## Pre-match (LineFeed)

| What | URL (after `/service-api/`) |
|---|---|
| Sports list + counts | `LineFeed/GetSportsShortZip?sports=1&lng=en&country=213&partner=8&virtualSports=true&gr=882` |
| Football leagues | `LineFeed/GetChampsZip?sport=1&lng=en&country=213&partner=8&gr=882` |
| Football matches + main odds | `LineFeed/Get1x2_VZip?sports=1&count=50&lng=en&mode=4&country=213&partner=8&getEmpty=true&gr=882` |
| Matches in one league | `LineFeed/Get1x2_VZip?champs=<LI>&count=50&lng=en&mode=4&country=213&partner=8&getEmpty=true&gr=882` |
| All markets for one match | `LineFeed/GetGameZip?id=<I>&lng=en&isSubGames=true&GroupEvents=true&countevents=250&grMode=4&partner=8&topGroups=&country=213&marketType=1&gr=882` |

## Live (LiveFeed)

| What | URL (after `/service-api/`) |
|---|---|
| Live football leagues | `LiveFeed/GetChampsZip?sport=1&lng=en&gr=882&country=213&partner=8` |
| Live matches + odds + score | `LiveFeed/Get1x2_VZip?sports=1&count=50&lng=en&gr=882&mode=4&country=213&partner=8&getEmpty=true&noFilterBlockEvent=true` |
| All markets for one live match | `LiveFeed/GetGameZip?id=<I>&lng=en&gr=882&isSubGames=true&GroupEvents=true&countevents=250&grMode=4&partner=8&topGroups=&country=213&marketType=1` |

## Newer feed (main-line-feed/v1)

These are the requests from the DevTools capture. They need **`country=213`**, which the capture
doesn't show. Without it they return 400.

| What | URL (after `/service-api/`) |
|---|---|
| Top leagues | `main-line-feed/v1/topChamps?country=213&fcountry=213&gr=882&lng=en&ref=8` |
| Left menu sports | `main-line-feed/v1/leftMenuSports?country=213&fcountry=213&gr=882&lng=en&ref=8` |
| Express (accumulator) of the day | `main-line-feed/v1/expressDay?cfView=3&country=213&fcountry=213&gr=882&lng=en&ref=8` |
| Bets on favorite events | `main-line-feed/v1/betsOnFavoriteEvents?cfView=3&country=213&fcountry=213&gr=882&lng=en&ref=8` |

These return plain JSON arrays with readable keys (`id`, `name`, `opponent1`, `startTs`, …).

## Response fields (LineFeed / LiveFeed)

Responses look like `{"Success": true, "Value": [...]}`. Each match in `Value`:

| Key | Meaning |
|---|---|
| `I` | match id (use in `GetGameZip?id=`) |
| `LI`, `L` | league id, league name |
| `O1`, `O2` / `O1I`, `O2I` | home/away team name / team id |
| `S` | start time (unix seconds) |
| `CN`, `COI` | country name, country id |
| `E` | main odds: list of `{T, C, P?}`. `T` = outcome type, `C` = odds, `P` = line (handicap/total) |
| `SC` | **live only**: score. `SC.FS.S1/S2` = goals, `SC.SLS` = minute text, `SC.CPS` = period, `SC.ST` = stats (attacks, shots, cards, corners) |
| `GE` | **GetGameZip only**: all markets, grouped by `G` |

Outcome types `T` in `E`: `1` = home win, `2` = draw, `3` = away win, `4` = 1X, `5` = 12, `6` = X2,
`9`/`10` = total over/under (`P` = line), `7`/`8` = handicap home/away (`P` = line).
Market groups `G`: `1` = 1X2, `8` = double chance, `17` = totals, `2` = handicap, `19` = both teams to score.
(Only `T` 1/2/3 was checked against the site; the rest follow the usual meaning on this platform.)
