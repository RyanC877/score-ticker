# Score Ticker

A small always-on-top bar that scrolls live scores for the teams you follow.
Pick your teams once; the ticker checks each day's schedule and shows their
games across the bottom (or top) of your screen: start times before the game,
live scores while it's on, finals after it ends.

![Score Ticker showing two live soccer matches and tonight's NHL, NCAAM and NBA games](docs/ticker.png)

- **No API key, no account, no installs.** One Python file using only the
  standard library. Scores come from ESPN's public scoreboard feed.
- **Close to real time.** Feeds with a live game are re-checked every 15 seconds.
- **Light on requests.** Leagues with nothing live are checked every 5 minutes,
  and the ticker wakes up 10 minutes before your next game starts.

## Supported leagues

| US & college | Soccer |
|---|---|
| NFL, NBA, WNBA, MLB, NHL | Premier League, LaLiga, Serie A, Bundesliga, Ligue 1 |
| College football (FBS + FCS) | MLS, Liga MX |
| Men's & women's college basketball (all of Division I) | |

For soccer clubs, cup and continental games are included as well (FA Cup,
EFL Cup, Copa del Rey, Coppa Italia, DFB-Pokal, Coupe de France, Champions
League, Europa League, Conference League, US Open Cup, CONCACAF Champions Cup).

## Run it

You need **Python 3.8 or newer**.

**Windows:** install Python from [python.org](https://www.python.org/downloads/)
(tick *Add python.exe to PATH*), then double-click **`run_windows.bat`**.

**macOS / Linux:**

```sh
./run.sh
# or
python3 score_ticker.py
```

On Linux, if you see `No module named 'tkinter'`, install your distro's Tk
package (`sudo apt install python3-tk`, `sudo dnf install python3-tkinter`).
On macOS with Homebrew Python, run `brew install python-tk`.

The first launch opens the team picker. Choose a league, search, double-click
teams to add them, then **Save & close**.

## Using the ticker

| Action | What it does |
|---|---|
| **Click a game** | Opens the ESPN game page in your browser |
| **Hover** | Pauses scrolling so you can read |
| **⚙** | Opens the team picker |
| **Right-click** | Menu: pick teams, refresh now, pause, top/bottom of screen, scroll speed, show/hide finished games, show/hide next games, quit |
| **Drag up or down** | Moves the bar; the position is remembered |
| **✕** | Quits |

The badge on the left shows how many of your games are live. Live games show
a red dot with the clock, period or match minute; upcoming games show your
local start time. A score turns gold for 20 seconds when it changes. Teams
with no game today show their next game (`NEXT`). Your teams are drawn in
their team colors. When everything fits on screen, the bar holds still
instead of scrolling.

![Team picker](docs/picker.png)

## Console mode

```sh
python score_ticker.py --once               # today's games for your teams, then exit
python score_ticker.py --once --league nhl  # every game in a league today
python score_ticker.py --pick               # open the team picker on launch
python score_ticker.py --config my.json     # use a different config file
```

League ids for `--league`: `nfl nba wnba mlb nhl ncaaf ncaam ncaaw mls ligamx epl laliga seriea bundesliga ligue1`.

## Settings

Your teams and settings are saved here:

- Windows: `%APPDATA%\ScoreTicker\config.json`
- macOS: `~/Library/Application Support/ScoreTicker/config.json`
- Linux: `~/.config/score-ticker/config.json`

Most settings are in the right-click menu. The file also lets you change
these:

| Key | Default | Meaning |
|---|---|---|
| `live_poll_seconds` | `15` | How often feeds with a live game are re-checked (minimum 5) |
| `idle_poll_seconds` | `300` | How often everything else is re-checked (minimum 60) |
| `height` | `34` | Bar height in pixels; the text scales with it |
| `speed` | `1.5` | Pixels per frame at roughly 60 fps |

## How it works

1. Each tracked team maps to an ESPN scoreboard endpoint
   (`site.api.espn.com/apis/site/v2/sports/{sport}/{league}/scoreboard`),
   requested for your **local** calendar date. Until 6 AM, the previous day
   is requested too, so games that run past midnight keep updating.
   College scoreboards use ESPN's `groups` filter (FBS/FCS, all of Division I);
   without it ESPN lists only featured games.
2. Games are matched by ESPN team id rather than by name, which avoids mix-ups
   such as Michigan and Michigan State. Soccer clubs keep the same id in every
   competition, so their cup games are found too.
3. A feed is "hot" from 10 minutes before one of your games starts until ESPN
   marks it final. Hot feeds are polled every `live_poll_seconds` with a
   cache-busting parameter; the rest are polled every `idle_poll_seconds`.
   If a request fails, that feed keeps its last good data and is retried
   after 30 seconds.
4. For teams with no game today, the team's schedule endpoint provides its
   next game. This is cached for 3 hours.
5. Fetching runs on a background thread, so the bar keeps scrolling smoothly
   while it waits on the network.

## Tests

```sh
python -m unittest discover -s tests -v
```

The tests use real ESPN responses saved in `tests/fixtures`. The GUI tests
run when a display is available; set `SCORE_TICKER_LIVE=1` to also check
every league and cup endpoint against ESPN.

## Notes

- ESPN's scoreboard feed is public but unofficial and undocumented, so it can
  change without notice. Scores usually update within seconds of ESPN's own
  site, and can run a little behind a TV broadcast.
- This project isn't affiliated with or endorsed by ESPN or any league. It
  shows schedules and scores only; it doesn't stream or link to video.

## License

[MIT](LICENSE)
