# mr-m: Melbet football feed

Kickoff times, odds, live scores, results and bet settlement for football (sport id `1`) on
`melbet-0905.com`. Everything comes from the site's public JSON API, checked against the live site
on 2026-12-22.

| File | What it is |
|---|---|
| `football.py` | Command-line tool: fixtures, live, odds, results, collect, settle |
| `melbet.py` | Library behind it: API client, parsers, settlement rules |
| `test_settlement.py` | Settlement tests built on real results (`python3 -m unittest test_settlement`) |
| `discover.py` | The endpoint probe from the first investigation |

Needs Python 3.10+ and `requests`.

## Usage

```bash
python3 football.py fixtures --hours 6             # kickoff (Ethiopia time) + 1X2, main total, BTTS
python3 football.py live                           # live: minute, score, half-time, red cards, 1X2
python3 football.py odds 777091545                 # every market of one match (pre-match or live)
python3 football.py results --date 2026-12-21      # 90-minute and half-time scores, ET/penalties, cancellations
python3 football.py collect --hours 24             # save fixtures + prices to football.db
python3 football.py settle                         # fetch results, settle every saved price
```

Options for every command:
- `--json`: machine-readable output.
- `--league REGEX`: only leagues whose name matches.
- `--tz`: display time zone (default `Africa/Addis_Ababa`).
- `--all`: include formats that aren't real football (see below).

`collect --full` saves every market instead of only the main ones, at the cost of one extra request per match.

To keep prices and settlements current, run `collect` every few minutes and `settle` every 15 minutes:
```bash
*/10 * * * * cd /path/to/mr-m && python3 football.py collect --hours 48
*/15 * * * * cd /path/to/mr-m && python3 football.py settle
```

`settle` writes an outcome on every saved price: `won`, `lost`, `void`, `half-won`, `half-lost` or
`unsupported`. With `--json` it also gives the return per unit staked.

```
781557732  Chelsea 0:2 Aston Villa (HT 0:2)  |  England. Premier League
    won         1X2 2 @ 5.2, Handicap Away -1.5 @ 9, Double chance X2 @ 2.2, Total Under 2.5 @ 2, Correct score 0:2 @ 21
    void        Handicap Away -2 @ 7
    half-lost   Total Over 2.25 @ 1.7
    lost        1X2 1 @ 1.62, 1X2 X @ 4.1, Total Over 2.5 @ 1.8, Both teams to score Yes @ 1.75
```

### Real football only, by default

Sport `1` also carries simulated and special-bet games. Without `--all`, leagues and teams are dropped
by name when they match any of these:
- **Short formats:** Short Football 2x2 to 5x5, Subsoccer, Student League, Volta.
- **eSports and virtual:** FC 26 / FIFA eSports, Esoccer, Virtual eComp, SRL.
- **Special bets:** "Alternative Matches", "Statistics Round", "Team vs Player", combined "Home v Away" games,
  "Team A/Team B" games, teams such as "Toronto+".

This is a name-based filter (`SPECIAL` in `football.py`), so check it when new leagues appear.

## Endpoints

Base: `https://melbet-0905.com/service-api/`. No login, cookies or special headers are needed: any browser
User-Agent works. The HTML pages redirect by region (308 to melbet.org); the API does not.
Site parameters: `country=213` (Ethiopia), `partner=8` / `ref=8`, `gr=882`, `lng=en`.

### Rules the API enforces

- **Parameter order.** Any other order gets **406** (old feed) or **400** (newer feeds). Copy the URLs below exactly.
  - **LineFeed:** `gr` goes last.
  - **LiveFeed:** `gr` goes right after `lng`.
  - **Results API and `main-line-feed`:** alphabetical order.
- **At most 50 games per request.** `count` above 50 is ignored, and several leagues in one `champs=` gets 406. To get
  everything, list the leagues and ask for each one (`melbet.Melbet.matches` does this whenever a request comes back full).
  Pre-match has about 175 football leagues and 1,800 games; live has about 50 games at once.
- **`tf=<minutes>`** limits pre-match to games kicking off within that time, both in the match list and in the
  league list (put it right after `lng`).
- **Results windows** must last exactly 1 or 2 days (`dateTo - dateFrom` = 86400 or 172800) and start on a whole
  hour (`dateFrom % 3600 == 0`). Otherwise the API answers 400. Ethiopia midnight (21:00 UTC) works, and the end
  can be in the future.

### Pre-match (LineFeed)

| What | URL |
|---|---|
| Leagues (+ game count `GC`) | `LineFeed/GetChampsZip?sport=1&lng=en&tf=1440&country=213&partner=8&gr=882` (`tf` optional) |
| Matches + main odds | `LineFeed/Get1x2_VZip?sports=1&count=50&lng=en&tf=1440&mode=4&country=213&partner=8&getEmpty=true&gr=882` |
| Matches in one league | `LineFeed/Get1x2_VZip?champs=<LI>&count=50&lng=en&mode=4&country=213&partner=8&getEmpty=true&gr=882` |
| Every market of one match | `LineFeed/GetGameZip?id=<I>&lng=en&isSubGames=true&GroupEvents=true&countevents=250&grMode=4&partner=8&topGroups=&country=213&marketType=1&gr=882` |

### Live (LiveFeed)

| What | URL |
|---|---|
| Live leagues | `LiveFeed/GetChampsZip?sport=1&lng=en&gr=882&country=213&partner=8` |
| Live matches + score + odds | `LiveFeed/Get1x2_VZip?sports=1&count=50&lng=en&gr=882&mode=4&country=213&partner=8&getEmpty=true&noFilterBlockEvent=true` |
| One live league | same, with `champs=<LI>` in place of `sports=1` |
| Every market of one live match | `LiveFeed/GetGameZip?id=<I>&lng=en&isSubGames=true&GroupEvents=true&countevents=250&grMode=4&partner=8&topGroups=&country=213&marketType=1&gr=882` |

### Results

| What | URL |
|---|---|
| Sports with results | `result/web/api/v2/sports?country=213&dateFrom=<unix>&dateTo=<unix+86400>&fcountry=213&gr=882&lng=en&ref=8` |
| Football leagues with results | `result/web/api/v2/champs?country=213&dateFrom=…&dateTo=…&fcountry=213&gr=882&lng=en&ref=8&sportIds=1` |
| Finished games of one league | `result/web/api/v3/games?champId=<id>&country=213&dateFrom=…&dateTo=…&fcountry=213&gr=882&lng=en&ref=8` |

Each request takes one `champId` (`champIds=` or `sportId=` alone gets 400). A busy day has
about 160 leagues and 2,900 games, most of them simulated; only a few hundred are real football.

### Newer feed (main-line-feed/v1)

From the DevTools capture. These need `country=213` too, which the capture doesn't show:
`topChamps`, `leftMenuSports`, `expressDay` and `betsOnFavoriteEvents`, e.g.
`main-line-feed/v1/expressDay?cfView=3&country=213&fcountry=213&gr=882&lng=en&ref=8`.

## Data

**IDs are shared.** A match's `I` in the pre-match and live feeds is its `id` in the results, and the league id
`LI` is the results' `champId`. 14 games saved from the live feed turned up in the results under the same id,
teams and kickoff (`S` = `dateStart`), and in 20 of 20 checks `LI` equalled `champId`.

### Match (Get1x2_VZip / GetGameZip)

| Key | Meaning |
|---|---|
| `I` | match id |
| `S` | **kickoff**, unix seconds UTC |
| `LI`, `L` | league id, league name |
| `O1`, `O2` | home and away team |
| `E` | main odds: `{G, T, C, P}` = market group, outcome type, **price**, line. `B: true` = suspended |
| `GE` | GetGameZip: every market, `[{G, E: [[{T, C, P}, …], …]}]` |
| `SG` | GetGameZip: sub-games with their own ids (`CI`): 1st half, 2nd half, corners, … |
| `WP` | the bookmaker's win probabilities `{P1, PX, P2}` |

### Live score (`SC`, LiveFeed only)

| Key | Meaning |
|---|---|
| `FS.S1`, `FS.S2` | **score**; a missing key means 0 |
| `CPS`, `CP` | period name ("1st half", "Half-time", "2nd half") and number; `CPS` is empty before kickoff |
| `TS` | seconds played (`TS // 60` is the minute shown on the site) |
| `SLS` | status text: "31 minutes", "Starting in <1 minutes", "Event in progress" |
| `PS` | period scores: `Key` 1 = 1st half, … |
| `ST` | stats: attacks, shots, corners, cards (ID 71 = red cards) |
| `I` | "Pre-match betting" when the match is listed as live but hasn't started |

### Result (v3/games)

| Key | Meaning |
|---|---|
| `score` | `"0:2 (0:2,0:0)"`: headline, then the periods. Sometimes there is no space before `(` |
| `status` | `null`, or e.g. `"Match canceled"`. A cancelled match can still show `"0:0 (0:0)"` |
| `subGame` | `[{title, score}]`: Corners, Yellow Cards, Extra-Time, **Penalty Shootout**, … |
| `dopInfo` | round or stage: "Tour 16", "Final", … |
| `dateStart` | kickoff, same as the feed's `S` |

Periods after extra time: `(1st half, 2nd half, extra time, shootout)`. The shootout winner is counted as one goal,
and the headline adds everything up. For example, Lyon v Nancy `3:2 (2:1,0:1,0:0,1:0)` was 2:2 after 90 minutes,
then Lyon won 4:1 on penalties. The feed only lists finished games: none of 38 games that were live at the time
appeared in it.

## Market codes

Each code was checked against real odds.

| G | Market | T | Pick | How it was checked |
|---|---|---|---|---|
| 1 | 1X2 | 1 / 2 / 3 | home / draw / away | prices match the feed's `WP` probabilities |
| 8 | Double chance | 4 / 5 / 6 | 1X / 12 / X2 | prices match the sum of the 1X2 probabilities |
| 2 | Handicap | 7 / 8 | home / away, `P` added to that team | each line pairs with its opposite at ~9% margin; monotone in `P` |
| 17 | Total | 9 / 10 | over / under `P` | over gets dearer as `P` rises |
| 15 | Home total | 11 / 12 | over / under `P` | agrees with the home team's strength |
| 62 | Away total | 13 / 14 | over / under `P` | agrees with the away team's strength |
| 19 | Both teams to score | 180 / 181 | yes / no | yes rises with the over-2.5 price (correlation 0.55 over 25 matches) |
| 14 | Total even/odd | 182 / 183 | even / odd | even was the favourite in 9 of 9 matches, as a Poisson model predicts |
| 136 | Correct score | 731 | `P` = home + away/1000 | `0.001` = 0:1 was the shortest price for an away favourite |

Other groups (e.g. 20, 864, and T 3827-3830 in the list feed) are shown as raw codes and not settled.

## Settlement rules (`melbet.settle`)

- **90 minutes.** Bets settle on regular time plus stoppage time, which is the sum of the first two periods.
  Extra time and penalties don't count.
- **Cancellations.** Any non-empty `status` ("Match canceled") voids every bet.
- **Whole lines** (handicap 0, ±1, total 2, …) are void (stake returned) on an exact tie. **Half lines** can't tie.
- **Quarter lines** (±0.25, 2.25, …) split the stake over the two neighbouring lines, giving `half-won` or `half-lost`.
- **Returns per unit staked:** won = price, half-won = (price + 1) / 2, void = 1, half-lost = 0.5, lost = 0.

Not handled:
- Markets on sub-games (1st half, corners): their ids work with `odds`, but `settle` only covers the main match.
- Corrections that Melbet makes after a result is published: a settled match is not re-checked.
- Melbet's house rules for rare cases, such as abandoned or awarded matches.
