# mr-m: Melbet football feed

Every football league and match on `melbet-0905.com` (sport id `1`): kickoff times, odds, live scores, results and bet
settlement. Everything comes from the site's public JSON API, checked against the live site on 2026-12-22.

| File | What it is |
|---|---|
| `football.py` | Command-line tool: leagues, fixtures, live, odds, results, collect, settle, run, status |
| `melbet.py` | Library behind it: API client, parsers, settlement rules |
| `test_settlement.py` | Settlement tests built on real results |
| `test_reliability.py` | Reliability tests: retries, mirrors, contained failures, schedules, the supervisor. `python3 -m unittest -v` runs both |
| `discover.py` | The endpoint probe from the first investigation |
| `pyproject.toml` | Makes it installable as the `melbet-football` command: `pip install .` |
| `Dockerfile`, `compose.yaml` | The server image: `docker compose up -d --build` |
| `deploy/melbet-football.service` | The same as a systemd service, for a Linux server without Docker |
| `.github/workflows/build.yml` | Tests on Windows, macOS and Linux, builds the executables and the image, publishes releases |
| `.github/smoke_run.py` | The build's check that `run` starts, and stops cleanly, in each executable |

## Install

### On your PC: Windows, macOS or Linux

**Without Python.** Download the executable for your system from the latest successful
[build](https://github.com/dawit652/mr-m/actions/workflows/build.yml): open the run, then *Artifacts* at the bottom
(signed in to GitHub). Once a release is published, it is also on the
[Releases](https://github.com/dawit652/mr-m/releases) page: there it isn't zipped, and its name includes the system,
e.g. `melbet-football-windows-x64.exe`.
- **Windows** (`melbet-football-windows-x64`): unzip it and run `.\melbet-football.exe fixtures` in PowerShell in that
  folder. SmartScreen may warn about an unknown publisher: *More info*, then *Run anyway*.
- **macOS**, Apple silicon (`melbet-football-macos-arm64`):
  `chmod +x melbet-football && xattr -d com.apple.quarantine melbet-football`, then `./melbet-football fixtures`.
- **Linux** x64, glibc 2.35 or newer (Ubuntu 22.04, Debian 12 or later) (`melbet-football-linux-x64`):
  `chmod +x melbet-football`, then `./melbet-football fixtures`.

**With Python 3.10 or newer:**
```bash
pip install git+https://github.com/dawit652/mr-m
```
This installs the `melbet-football` command. Every command below works the same with `melbet-football` in place of
`python3 football.py`.

To keep collecting and settling while the PC is on, run `melbet-football run`, and stop it with Ctrl+C. To start it
automatically on Windows, use Task Scheduler: *Create Basic Task*, trigger *When I log on*, action *Start a program*
with the executable and the arguments
`run --db C:\Users\<you>\melbet\football.db --log C:\Users\<you>\melbet\run.log`. Check on it any time with
`melbet-football status --db C:\Users\<you>\melbet\football.db`.

### On a server

With Docker, from a clone of this repository:
```bash
git clone https://github.com/dawit652/mr-m && cd mr-m
docker compose up -d --build
```
It restarts with the server and keeps its database in the `data` volume across updates. Follow the log with
`docker compose logs -f`, and check on it with `docker compose exec melbet melbet-football status`; `docker ps` also
shows it as `healthy` or `unhealthy`. Run any other command against the same database with
`docker compose exec melbet melbet-football fixtures --hours 6`. Update with `git pull && docker compose up -d --build`.

Without Docker, on Linux with systemd: the steps are at the top of `deploy/melbet-football.service`.

### Publishing a release

Push a tag from a clone (`git tag v1.1.0 && git push origin v1.1.0`), or on GitHub: *Releases*, *Draft a new
release*, a new tag such as `v1.1.0` on `main`, *Publish release*. Either way the build attaches the Windows and Linux
executables to the release, about 10 minutes later.

The macOS executable follows once it is built. GitHub is often short of macOS machines and then cancels that job, which
marks the whole build as failed although the release is complete without it. To add it later (within 30 days), open the
build on the *Actions* tab and choose *Re-run failed jobs*.

### What `run` does

`run` keeps the database current until it is stopped:
- every 15 minutes it collects every upcoming match with its main prices and its handicap and total lines
  (`--collect-every`, `--hours`);
- every 15 minutes it settles what has finished (`--settle-every`);
- once a day it rechecks the last 3 days of results, and with `--keep-days N` it forgets matches older than N days,
  so that the database stops growing.

`--full` also collects every market and the halves and corners: about 6 requests a match. The settings can also come
from the environment: `MELBET_DB` (database file), `MELBET_TZ` (time zone), `MELBET_BASE` (site mirrors),
`MELBET_KEEP_DAYS` and `MELBET_LOG` (a log file, rolled over at 5 MB, as with `--log`).

It spends requests where they matter:
- Every round fetches every league's price list, so the main prices of every match listed there are at most one round
  old. A league's full listing (see "Every match, nothing left out") can only add games when the list is cut at 50 or
  has fewer games than Melbet counts, so in between, `run` fetches it only then. Every league's listing is still
  fetched once an hour. On 2026-12-22 that left out 171 of 182 listings and missed no game. On the whole feed, a
  thorough round took 266 seconds and 677 requests (1,858 matches, 81,870 prices), and the quick round after it
  84 seconds and 202 requests. It didn't list 15 of those matches: Melbet itself had taken them down by then.
- Games only in a listing (past a list's 50) get their prices one by one, and with `--full` every match gets every
  market, as often as its kickoff needs: within 3 hours of kickoff every round, within 24 hours hourly, later every
  4 hours. With `--full`, a round spends at most 60% of the collect interval on fetching every market, soonest
  kickoff first, and leaves the rest for the next rounds. In 60 seconds a round fetched every market of 67 matches;
  every market of the 26 Premier League matches (40,795 prices) took 43 seconds.
- A result is looked up at every settle for 6 hours after kickoff, then hourly until 2 days after, then every
  6 hours. A match still without a result 14 days after kickoff gets the status `no-result`, and its prices stay
  unsettled: nothing is settled on a guess.

The PC or server must be able to reach Melbet (`melbet-0905.com` or one of its mirrors).

### When something breaks

`run` is built to recover by itself:
- **It restarts.** `run` is a supervisor: it starts the worker (the same program, with `--worker`) and starts it
  again whenever it stops: a crash, a kill, running out of memory. The waits between restarts grow from 5 seconds to
  5 minutes, and drop back once a worker has run for 10 minutes.
- **A hang is caught.** A watchdog restarts the worker after 10 minutes without progress (`MELBET_WATCHDOG`, in
  seconds), e.g. a connection that sends a byte now and then and so never times out. The next worker starts on
  another mirror.
- **Mirrors.** Melbet is tried at `melbet-0905.com`, then `melbet.org` (`--base` or `MELBET_BASE`: a comma-separated
  list, tried in order). Two failures in a row on one move to the next. When every mirror has failed, it asks their
  home pages where Melbet has moved, because a retired mirror redirects to its successor. On 2026-12-22,
  `melbet-0905.com`'s pages already redirected to `melbet.org` while its API still answered. Mirrors found that way
  are remembered across restarts. `melbet.org` could not be reached from the test machine, so it is untested as an
  API mirror.
- **Retries.** Network errors, server errors and pages that aren't JSON (a maintenance or block page) are retried
  with growing waits, for about 5 minutes in all with the two mirrors. Melbet's rate limit makes it wait, then go
  more slowly, and speed up again later. A league or match that keeps failing is skipped for that round and fetched
  again in the next, without holding up the others. After 3 failing leagues in a row, the round stops early, because
  then Melbet itself isn't answering. Every problem is reported, and `fixtures`, `live`, `results`, `collect` and
  `settle` then exit with 1.
- **The database** is SQLite in WAL mode: other commands can read it while `run` writes. A crash loses nothing that
  was already written, and a power cut can undo the last few writes; neither damages the file. Matches are saved in
  small batches and settled one by one, so an interruption keeps what was done. If the file is corrupt all the same
  (a failing disk), it is moved aside as `football.db.corrupt-<time>`, for `sqlite3 .recover`, and `run` carries on at
  once with a new one.
- **Matches Melbet takes down** before kickoff are marked (`withdrawn_at`) and no longer count as upcoming. Often
  they are listed again at once under a new id: 11 matches in five minutes, on 2026-12-22. The saved prices of the old
  copy are kept, and settled from the same match's result.
- **Stopping** with Ctrl+C, `docker stop` or `systemctl stop` finishes the current write and exits cleanly. If the
  supervisor is killed outright, the worker notices and stops too.

`status` shows how it is doing (output of a test run, `run --full --league 'England. Premier League$'`; only the
path is changed):
```
database  /home/me/melbet/football.db, 4.2 MB, 40795 prices
worker    alive 10 s ago; pid 1617, version 1.1.0, started 70 s ago
collect   ok; last success 27 s ago (took 43 s): saved 26 matches and 40795 prices, every market of 26
settle    ok; last success 27 s ago (took 0 s): settled 0 matches, 0 waiting for a result
matches   26 upcoming, 0 waiting for a result, 0 finished, 0 canceled, 0 to check by hand, 0 without a result
```
`status --check 90` exits with 1 unless the worker is alive and both collect and settle have succeeded in the last
90 minutes (keep it above `--collect-every`). The Docker image uses it as its health check.

Each of these was tried: crashing the worker with `kill -9`, killing the supervisor, and stopping with SIGTERM (also
in the built Linux executable); starting on a corrupt database; and going past broken mirrors to the real feed, with
local servers that refused connections, answered with an HTML page, or trickled bytes forever.

## Usage

```bash
python3 football.py leagues                        # every league: pre-match and live match counts
python3 football.py fixtures                       # every upcoming match: kickoff (Ethiopia time), 1X2, main total, BTTS
python3 football.py fixtures --hours 6             # only those kicking off in the next 6 hours
python3 football.py live                           # live: minute, score, half-time, red cards, 1X2
python3 football.py odds 777091545 --subgames      # every price of one match, plus halves, corners, ...
python3 football.py results --date 2026-12-21      # 90-minute, half-time and corner scores, ET/penalties, cancellations
python3 football.py collect --full                 # save every match with all its prices (+ halves, corners)
python3 football.py settle                         # fetch results, settle every saved price
python3 football.py run                            # keep collecting and settling until stopped
python3 football.py status                         # is run working? its last collect and settle, match counts
```

Options for every command:
- `--json`: machine-readable output.
- `--league REGEX`: only leagues whose name matches. It also limits what is fetched, so it is much faster.
- `--real-only`: leave out simulated and special-bet formats (see below).
- `--tz`: display time zone (default `Africa/Addis_Ababa`). Kickoff times are also given in UTC in `--json`.

`collect` options:
- `--hours N`: only matches kicking off within N hours.
- `--full`: every price of the match plus its halves and corners sub-games, instead of only the main prices. That
  is about 6 requests a match (20 La Liga matches: 31,378 prices in 27 seconds). Sub-games that can't be settled
  (players' stats, cards, ...) are left out; `odds ID --subgames` shows them.
- `--live`: save in-play matches and their current prices instead of pre-match ones.

To keep prices and settlements current, use `run` (above), or schedule the commands yourself, e.g. with cron:
```bash
*/10 * * * * cd /path/to/mr-m && python3 football.py collect --hours 48
*/15 * * * * cd /path/to/mr-m && python3 football.py settle
0 6 * * *    cd /path/to/mr-m && python3 football.py settle --recheck
```

`settle` writes an outcome on every saved price: `won`, `lost`, `void`, `half-won`, `half-lost`, or one of the
three below, which a person must settle. With `--json` it also gives the return per unit staked.
- `unsupported`: a market or sub-game whose meaning isn't verified.
- `no-data`: the result doesn't publish that scope, e.g. no corner count.
- `check`: the result has an unusual status that isn't a cancellation.

Nothing is settled on a partial score, because the results list only finished matches. On 2026-12-22 none of 111
in-play matches in 42 leagues appeared in the results under its id, while matches that had just finished did, with
their final score. (A live match can get a new id. A result under another id is used only when it is the single
result with the same league, kickoff and teams.)

A corner count can be published after the score: one came 5 minutes later. Until then the corner prices are
`no-data`, and `settle` keeps checking such matches for 3 days. `settle --recheck` also re-fetches every result
settled in the last 3 days, and re-settles any that Melbet has changed since.

Real output from 2026-12-22, for in-play prices saved with `collect --live --full` (`…` marks shortened lists):
```
781662104  Fasil Kenema (Women) 1:1 Addis Ababa Ketema (Women) (HT 1:1, corners 1:3)  |  Ethiopia. Higher League. Women
    corners           won         Home total Under 1.5 @ 1.675, Total Under 4.5 @ 2.92, Away total Over 2.5 @ 1.08, …
    corners           void        Away total Over 3 @ 1.175, Away total Under 3 @ 3.58
    corners           lost        Home total Over 1.5 @ 2.04, Total Over 4.5 @ 1.3, Away total Over 3.5 @ 1.712, …
    corners           unsupported G87 T739 (5) @ 2.14, G88 T749 (2) @ 6.47, …
    corners 2nd half  won         Home total Under 0.5 @ 1.675, Total Under 1.5 @ 2.92, Away total Over 0.5 @ 1.08, …
    match             won         1X2 X @ 2.104, Double chance 1X @ 1.575, Total Under 2.5 @ 2.66, Correct score 1:1 @ 2.66, …
    match             half-won    Asian handicap Home +0.25 @ 2.055
    match             void        Handicap Home +0 @ 3.57, Handicap Away +0 @ 1.265
    match             half-lost   Asian handicap Away -0.25 @ 1.715
    match             lost        1X2 1 @ 6.48, 1X2 2 @ 2.216, Total Over 2.5 @ 1.44, Asian total Over 2.75 @ 1.63, …
    match             unsupported G20 T388 (3) @ 4.7, G27 T424 (1) @ 1.625, …
```
The result was `1:1 (1:1,0:0)` with corners `1:3 (1:2,0:1)`. Eight in-play matches in six leagues were saved that
way and settled: 715 prices in verified markets (match, 2nd half, corners, corners 2nd half), and 2,234 left
`unsupported`. All 715 outcomes agreed with a separate, simpler implementation of the rules, and the printed outcomes
were also checked by hand.

### Every match, nothing left out

The match list endpoint returns **at most 50 games** per request, so the tool asks league by league, and for each
league it combines two sources:
1. the price list (`Get1x2_VZip`), which has the main prices and the other handicap and total lines, but stops at
   50 games;
2. the full listing (`GetChampZip`), which has every game but no prices.

Games only in the listing get their prices one by one (`GetGameZip`). Both sources are needed: the biggest league had
108 games and the price list stopped at 50. In another case the price list carried a game the listing didn't.

After `fixtures`, `live` and `collect` a coverage line on stderr compares the games fetched with Melbet's own
per-league counts (`GC`). Those counts lag behind games being added or kicking off, so a few leagues usually differ
by a game or two. The tool always reports the games themselves, never the counts.

A full pre-match scan on 2026-12-22 found **1,812 matches in 175 leagues** in 4 minutes 21 seconds; `live` had 67 matches in
40 leagues and took 33 seconds. Neither hit Melbet's rate limit (see "Rules the API enforces").

### Prices are exactly what the site shows

- Each price is the feed's `C` with its display text `CV`. They were equal on all 58,652 prices checked, and the
  tool shows and stores the text.
- Suspended prices (`B: true`) are left out.
- `odds` and `collect --full` get every price of a match. The site's own `countevents=250` cut an EPL match to 256 of
  its 1,192 prices, so the tool asks for the feed's own price count `EC` plus 50, and asks again if a response is
  still cut short. For 20 La Liga matches the prices saved equalled `EC` minus the suspended ones, every time.
- In the list feed, 352 of 352 prices of 12 matches equalled the same match's full market list.
- What is saved was compared with Melbet's raw feed, read by separate code. All 4,898 list prices of 149 matches in
  15 leagues were equal, and so were all 2,691 prices of 6 matches saved with `--full`. Over the whole feed, all
  1,861 upcoming matches in both had the same kickoff and teams. Melbet had added 1 more since, and the database had
  2 more: second copies that Melbet's price list itself carries, under another id.
- The `odds` table keeps every price that was seen, because `settle` needs them. For the prices still on offer when
  each match was last looked at, read the `current_odds` view instead: Melbet withdraws prices all the time.

### Real football only, with --real-only

Sport `1` also carries simulated and special-bet games, all included by default. With `--real-only`, leagues and
teams are dropped by name when they match any of these:
- **Short formats:** Short Football 2x2 to 5x5, Subsoccer, Student League, Volta.
- **eSports and virtual:** FC 26 / FIFA eSports, Esoccer, Virtual eComp, SRL.
- **Special bets:** "Alternative Matches", "Statistics Round", "Team vs Player", "Enhanced Daily Specials",
  combined "Home v Away" games, "Team A/Team B" games, teams such as "Toronto+".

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
- **At most 50 games per list request.** `count` above 50 is ignored. Several leagues in one `champs=` gets 406,
  and so does `skip=`. Use `GetChampZip` for a league's complete list.
- **`countevents`** caps the prices in `GetGameZip`. Ask for the match's `EC` (+ a margin): see the rate limit.
- **`tf=<minutes>`** limits pre-match to games kicking off within that time, both in the match list and in the
  league list (put it right after `lng`). The league list's `GC` counts are not limited by it.
- **Results windows** must last exactly 1 or 2 days (`dateTo - dateFrom` = 86400 or 172800) and start on a whole
  hour (`dateFrom % 3600 == 0`). Otherwise the API answers 400. Ethiopia midnight (21:00 UTC) works, and the end
  can be in the future.
- **Rate limit:** HTTP 429 (empty body, no `Retry-After`). Asking for thousands of prices counts heavily: with
  `countevents=10000`, ten match pages in 4.5 seconds were enough, and a block could last over two minutes. Asking for
  `EC + 50`, 33 pages in 14 seconds went through. List requests at about 2.5 a second never hit it. On 429 the tool
  waits (up to 2 minutes in all) and slows down.

### Pre-match (LineFeed)

| What | URL |
|---|---|
| Leagues (+ game count `GC`) | `LineFeed/GetChampsZip?sport=1&lng=en&tf=1440&country=213&partner=8&gr=882` (`tf` optional) |
| Matches + main odds (max 50) | `LineFeed/Get1x2_VZip?sports=1&count=50&lng=en&tf=1440&mode=4&country=213&partner=8&getEmpty=true&gr=882` |
| One league + main odds (max 50) | `LineFeed/Get1x2_VZip?champs=<LI>&count=50&lng=en&mode=4&country=213&partner=8&getEmpty=true&gr=882` |
| Every game of one league, no odds | `LineFeed/GetChampZip?champ=<LI>&lng=en&country=213&partner=8&gr=882` (games in `Value.G`) |
| Every price of one match | `LineFeed/GetGameZip?id=<I>&lng=en&isSubGames=true&GroupEvents=true&countevents=10000&grMode=4&partner=8&topGroups=&country=213&marketType=1&gr=882` |

### Live (LiveFeed)

| What | URL |
|---|---|
| Live leagues | `LiveFeed/GetChampsZip?sport=1&lng=en&gr=882&country=213&partner=8` |
| Live matches + score + odds (max 50) | `LiveFeed/Get1x2_VZip?sports=1&count=50&lng=en&gr=882&mode=4&country=213&partner=8&getEmpty=true&noFilterBlockEvent=true` |
| One live league | same, with `champs=<LI>` in place of `sports=1` |
| Every game of one live league | `LiveFeed/GetChampZip?champ=<LI>&lng=en&country=213&partner=8&gr=882` |
| Every price of one live match | `LiveFeed/GetGameZip?id=<I>&…` (same parameters as pre-match) |

### Results

| What | URL |
|---|---|
| Sports with results | `result/web/api/v2/sports?country=213&dateFrom=<unix>&dateTo=<unix+86400>&fcountry=213&gr=882&lng=en&ref=8` |
| Football leagues with results | `result/web/api/v2/champs?country=213&dateFrom=…&dateTo=…&fcountry=213&gr=882&lng=en&ref=8&sportIds=1` |
| Finished games of one league | `result/web/api/v3/games?champId=<id>&country=213&dateFrom=…&dateTo=…&fcountry=213&gr=882&lng=en&ref=8` |

Each request takes one `champId` (`champIds=` or `sportId=` alone gets 400). A busy day has
about 160 leagues and 2,900 games, most of them simulated.

### Newer feed (main-line-feed/v1)

From the DevTools capture. These need `country=213` too, which the capture doesn't show:
`topChamps`, `leftMenuSports`, `expressDay` and `betsOnFavoriteEvents`, e.g.
`main-line-feed/v1/expressDay?cfView=3&country=213&fcountry=213&gr=882&lng=en&ref=8`.

## Data

**IDs are usually shared.** A match's `I` in the feeds is normally its `id` in the results, and the league id `LI` is
the results' `champId` (20 of 20 checks). But a live match can be given a new id while its result keeps the old
one. On 2026-12-22 two of three Indonesian Super League matches did that: Dewa United v Bali United was 781667188
live and 781667062 in the results. `settle` therefore falls back to the single result with the same league,
kickoff (`S` = `dateStart`) and team names, and records the id it used in `matches.result_id`.

### Match (Get1x2_VZip / GetGameZip)

| Key | Meaning |
|---|---|
| `I` | match id |
| `S` | **kickoff**, unix seconds UTC |
| `LI`, `L` | league id, league name |
| `O1`, `O2` | home and away team |
| `E` | main odds: `{G, T, C, CV, P}` = market group, outcome type, **price**, price as displayed, line. `B: true` = suspended |
| `AE` | list feeds only: the other handicap and total lines, `[{G, ME: [{G, T, C, CV, P}, …]}]`; repeats some of `E` |
| `EC` | how many prices Melbet has for the match (suspended ones included) |
| `GE` | GetGameZip: every market, `[{G, E: [[{T, C, CV, P}, …], …]}]` |
| `SG` | GetGameZip: sub-games (1st half, 2nd half, corners, …), `TG` = stat, `PN` = period. Pre-match: fetch by `CI`; live: by `I` |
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
| 99 | Asian total | 3827 / 3828 | over / under `P` (quarter lines) | 623 of 624 quarter-line prices lie between the neighbouring G17 lines' prices (20 matches) |
| 2854 | Asian handicap | 3829 / 3830 | home / away, `P` added to that team | same check against G2 and 1X2/double chance |

Every other group or pick (about 80% of a big match's prices, e.g. G20, G864, and T 11273/11274 inside G19) is
shown and stored with its raw codes and settled as `unsupported`.

**Sub-games** use the same codes, applied to their own score:

| Scope | Sub-game (`TG`, `PN`) | Settles on |
|---|---|---|
| `match` | the match | first two periods of `score` |
| `1st half`, `2nd half` | `""`, "1st half" / "2nd half" | first / second period of `score` |
| `corners` | "Corners", `""` | first two periods of the result's Corners `subGame` |
| `corners 1st half`, `corners 2nd half` | "Corners", "1st half" / "2nd half" | first / second period of Corners |

The corners sub-game's prices fit corner counts: its draw was 7.9, its totals ran from 5.5 to 12.5. Other sub-games
(yellow cards, players' stats, quick events, accumulator outcomes, …) are stored and settled as `unsupported`.

## Settlement rules (`melbet.settle`)

- **90 minutes.** Bets settle on regular time plus stoppage time, which is the sum of the first two periods.
  Extra time and penalties don't count.
- **Cancellations.** A `status` containing "cancel" ("Match canceled") voids every bet. Any other status gives `check`.
- **Whole lines** (handicap 0, ±1, total 2, …) are void (stake returned) on an exact tie. **Half lines** can't tie.
- **Quarter lines** (±0.25, 2.25, …) split the stake over the two neighbouring lines, giving `half-won` or `half-lost`.
- **In-play prices** settle on the whole match, goals before the bet included. Checked on live lines: at 1:0 in
  the 61st minute, Over 1.5 cost 1.315 and Home -1 cost 1.64. If the bet counted only goals after it, those prices
  would be about 2.8 and 7.
- **Returns per unit staked:** won = price, half-won = (price + 1) / 2, void = 1, half-lost = 0.5, lost = 0.

Not handled:
- Markets and sub-games whose codes aren't verified (above): they are flagged, never guessed.
- Melbet's house rules for rare cases, such as abandoned or awarded matches: these come out as `check`.
