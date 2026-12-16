#!/usr/bin/env python3
"""
Score Ticker - a tiny always-on-top live score bar for the teams you follow.

Pick teams from the NFL, NBA, WNBA, MLB, NHL, college football and basketball,
MLS, Liga MX and the big European soccer leagues. The ticker checks today's
schedule for those teams and scrolls their games across the edge of your
screen: start times before the game, live scores while it's on, finals after.

Data comes from ESPN's public scoreboard JSON (the same feed espn.com uses).
No API key, no accounts, no third-party packages: Python 3.8+ standard library
only (tkinter ships with the python.org installers for Windows and macOS).

    python score_ticker.py             launch the ticker (team picker on first run)
    python score_ticker.py --pick      open the team picker first
    python score_ticker.py --once      print today's games for your teams and exit
    python score_ticker.py --once --league nba   print every NBA game today

This project is not affiliated with or endorsed by ESPN. The scoreboard feed is
unofficial and undocumented, so it may change without notice.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

__version__ = "1.0.0"
APP_NAME = "Score Ticker"
API_ROOT = "https://site.api.espn.com/apis/site/v2/sports"
USER_AGENT = f"ScoreTicker/{__version__} (open-source desktop score ticker)"

# --------------------------------------------------------------------------
# Leagues
# --------------------------------------------------------------------------
_UEFA = ["uefa.champions", "uefa.europa", "uefa.europa.conf"]


@dataclass(frozen=True)
class League:
    key: str            # our short id, stored in the config file
    label: str          # what the ticker shows
    name: str           # what the team picker shows
    sport: str          # ESPN sport path segment
    slug: str           # ESPN league path segment
    # ESPN "groups" filter. Without it the college scoreboards only list the
    # featured/ranked slate. 80 = FBS, 81 = FCS, 50 = all of Division I.
    groups: Tuple[str, ...] = ()
    # Soccer clubs also play cup and continental games under other slugs. ESPN
    # uses the same team id everywhere, so these are checked for your clubs too.
    extras: Tuple[str, ...] = ()


LEAGUES: Dict[str, League] = {lg.key: lg for lg in [
    League("nfl", "NFL", "NFL", "football", "nfl"),
    League("nba", "NBA", "NBA", "basketball", "nba"),
    League("wnba", "WNBA", "WNBA", "basketball", "wnba"),
    League("mlb", "MLB", "MLB", "baseball", "mlb"),
    League("nhl", "NHL", "NHL", "hockey", "nhl"),
    League("ncaaf", "NCAAF", "College Football", "football", "college-football", ("80", "81")),
    League("ncaam", "NCAAM", "Men's College Basketball", "basketball", "mens-college-basketball", ("50",)),
    League("ncaaw", "NCAAW", "Women's College Basketball", "basketball", "womens-college-basketball", ("50",)),
    League("mls", "MLS", "MLS", "soccer", "usa.1", (), ("usa.open", "concacaf.champions")),
    League("ligamx", "LIGA MX", "Liga MX", "soccer", "mex.1", (), ("concacaf.champions",)),
    League("epl", "EPL", "Premier League", "soccer", "eng.1", (), ("eng.fa", "eng.league_cup", *_UEFA)),
    League("laliga", "LALIGA", "LaLiga", "soccer", "esp.1", (), ("esp.copa_del_rey", *_UEFA)),
    League("seriea", "SERIE A", "Serie A", "soccer", "ita.1", (), ("ita.coppa_italia", *_UEFA)),
    League("bundesliga", "BUNDESLIGA", "Bundesliga", "soccer", "ger.1", (), ("ger.dfb_pokal", *_UEFA)),
    League("ligue1", "LIGUE 1", "Ligue 1", "soccer", "fra.1", (), ("fra.coupe_de_france", *_UEFA)),
]}

# Labels for soccer cup competitions that are only polled as "extras".
EXTRA_LABELS = {
    "uefa.champions": "UCL", "uefa.europa": "UEL", "uefa.europa.conf": "UECL",
    "eng.fa": "FA CUP", "eng.league_cup": "EFL CUP", "esp.copa_del_rey": "COPA DEL REY",
    "ita.coppa_italia": "COPPA ITALIA", "ger.dfb_pokal": "DFB-POKAL",
    "fra.coupe_de_france": "COUPE DE FRANCE", "usa.open": "US OPEN CUP",
    "concacaf.champions": "CONCACAF CC",
}


def team_key(league_key: str, team_id: str) -> Tuple[str, str]:
    """Identity of a team across feeds. Soccer ids are shared by every
    competition, so a club is tracked in its league *and* its cup games."""
    lg = LEAGUES.get(league_key)
    return ("soccer" if lg and lg.sport == "soccer" else league_key, str(team_id))


@dataclass(frozen=True)
class Feed:
    """One ESPN scoreboard endpoint we poll."""
    league_key: str   # the League this feed belongs to (for soccer cups: the parent league)
    sport: str
    slug: str
    groups: Tuple[str, ...] = ()

    @property
    def label(self) -> str:
        lg = LEAGUES[self.league_key]
        return lg.label if self.slug == lg.slug else EXTRA_LABELS.get(self.slug, self.slug.upper())

    def urls(self, days: List[str], bust: bool = False) -> List[str]:
        out = []
        for day in days:
            for group in (self.groups or (None,)):
                q = {"dates": day, "limit": "500"}
                if group:
                    q["groups"] = group
                if bust:  # skip any CDN copy while games are live
                    q["_"] = str(int(time.time()))
                out.append(f"{API_ROOT}/{self.sport}/{self.slug}/scoreboard?{urllib.parse.urlencode(q)}")
        return out


def feeds_for(teams: List[dict]) -> List[Feed]:
    seen, feeds = set(), []
    for t in teams:
        lg = LEAGUES.get(t.get("league", ""))
        if not lg:
            continue
        for slug in (lg.slug, *lg.extras):
            f = Feed(lg.key, lg.sport, slug, lg.groups if slug == lg.slug else ())
            if (f.sport, f.slug) not in seen:
                seen.add((f.sport, f.slug))
                feeds.append(f)
    return feeds


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def fetch_json(url: str, timeout: float = 12.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
@dataclass
class Side:
    id: str
    abbr: str
    name: str
    score: str
    color: str
    alt_color: str
    winner: bool = False
    tracked: bool = False


@dataclass
class Game:
    id: str
    label: str
    league_key: str
    sport: str
    state: str          # "pre" | "in" | "post"
    status_name: str    # e.g. STATUS_SCHEDULED, STATUS_HALFTIME, STATUS_FINAL, STATUS_POSTPONED
    detail: str         # ESPN short detail: "8:00 PM EST", "3:45 - 2nd", "Top 5th", "28'", "Final/OT"
    start: float        # epoch seconds
    home: Side
    away: Side
    link: str = ""

    @property
    def soccer(self) -> bool:
        return self.sport == "soccer"

    @property
    def postponed(self) -> bool:
        return any(w in self.status_name for w in ("POSTPONED", "CANCELED", "CANCELLED", "SUSPENDED", "DELAYED"))


def _parse_time(value: str) -> Optional[float]:
    if not value:
        return None
    try:
        v = value.replace("Z", "+00:00")
        if len(v) == 22 and v[16] == "+":  # "2026-12-16T01:00+00:00" (no seconds)
            v = v[:16] + ":00" + v[16:]
        return datetime.fromisoformat(v).timestamp()
    except ValueError:
        return None


def _side(c: dict, league_key: str, tracked: set) -> Side:
    t = c.get("team") or {}
    tid = str(t.get("id", ""))
    return Side(
        id=tid,
        abbr=str(t.get("abbreviation") or t.get("shortDisplayName") or t.get("name") or "?")[:8],
        name=str(t.get("displayName") or t.get("name") or ""),
        score=str(c.get("score") if c.get("score") is not None else ""),
        color=str(t.get("color") or ""),
        alt_color=str(t.get("alternateColor") or ""),
        winner=bool(c.get("winner")),
        tracked=team_key(league_key, tid) in tracked,
    )


def parse_scoreboard(payload: dict, feed: Feed, tracked: Optional[set] = None) -> List[Game]:
    """ESPN scoreboard JSON -> games. With `tracked`, only games involving a
    tracked team are returned; with None, every game is returned."""
    games = []
    for ev in payload.get("events") or []:
        comp = (ev.get("competitions") or [{}])[0]
        sides = comp.get("competitors") or []
        home = next((c for c in sides if c.get("homeAway") == "home"), None)
        away = next((c for c in sides if c.get("homeAway") == "away"), None)
        if not home or not away:
            continue
        status = ev.get("status") or comp.get("status") or {}
        stype = status.get("type") or {}
        start = _parse_time(ev.get("date") or comp.get("date") or "")
        if start is None:
            continue
        h = _side(home, feed.league_key, tracked or set())
        a = _side(away, feed.league_key, tracked or set())
        if tracked is not None and not (h.tracked or a.tracked):
            continue
        links = [ln for ln in ev.get("links") or [] if ln.get("href")]
        best = next((ln for ln in links if "summary" in (ln.get("rel") or [])), links[0] if links else {})
        link = best.get("href", "")
        games.append(Game(
            id=f"{feed.sport}:{ev.get('id')}",
            label=feed.label,
            league_key=feed.league_key,
            sport=feed.sport,
            state=str(stype.get("state") or "pre"),
            status_name=str(stype.get("name") or ""),
            detail=str(stype.get("shortDetail") or stype.get("detail") or stype.get("description") or ""),
            start=start,
            home=h,
            away=a,
            link=link,
        ))
    return games


def parse_teams(payload: dict) -> List[dict]:
    teams = []
    for lg in (payload.get("sports") or [{}])[0].get("leagues") or []:
        for item in lg.get("teams") or []:
            t = item.get("team") or {}
            if t.get("isActive") is False or not t.get("id"):
                continue
            teams.append({
                "id": str(t["id"]),
                "abbr": str(t.get("abbreviation") or ""),
                "name": str(t.get("displayName") or t.get("name") or ""),
            })
    teams.sort(key=lambda t: t["name"].lower())
    return teams


def fetch_teams(league_key: str, fetcher: Callable[[str], dict] = fetch_json) -> List[dict]:
    lg = LEAGUES[league_key]
    return parse_teams(fetcher(f"{API_ROOT}/{lg.sport}/{lg.slug}/teams?limit=1000"))


# --------------------------------------------------------------------------
# Display helpers (shared by the GUI and the console output)
# --------------------------------------------------------------------------
def local_time_text(ts: float, now: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(ts)
    hm = dt.strftime("%I:%M %p").lstrip("0")
    today = datetime.fromtimestamp(now if now is not None else time.time()).date()
    if dt.date() == today:
        return hm
    if dt.date() - today == timedelta(days=1):
        return f"Tomorrow {hm}"
    if 0 < (dt.date() - today).days < 7:
        return f"{dt.strftime('%a')} {hm}"
    return f"{dt.month}/{dt.day} {hm}"


def status_text(g: Game, now: Optional[float] = None) -> str:
    if g.postponed:
        return g.detail or "Postponed"
    if g.state == "pre":
        return local_time_text(g.start, now)
    if g.state == "post":
        d = (g.detail or "Final").upper()
        return "FINAL" if d in ("FT", "FULL TIME") else d
    return g.detail or "Live"


def ordered(games: List[Game]) -> List[Game]:
    """Live games first, then upcoming by start time, then finals (latest first)."""
    rank = {"in": 0, "pre": 1, "post": 2}
    return sorted(games, key=lambda g: (rank.get(g.state, 1), -g.start if g.state == "post" else g.start))


def matchup_text(g: Game, now: Optional[float] = None) -> str:
    if g.soccer:
        mid = f"{g.home.score}-{g.away.score}" if g.state != "pre" else "vs"
        core = f"{g.home.abbr} {mid} {g.away.abbr}"
    elif g.state == "pre":
        core = f"{g.away.abbr} @ {g.home.abbr}"
    else:
        core = f"{g.away.abbr} {g.away.score}  {g.home.abbr} {g.home.score}"
    return f"{g.label:<8} {core:<22} {status_text(g, now)}"


# --------------------------------------------------------------------------
# Engine: decides what to fetch and when (no GUI, fully testable)
# --------------------------------------------------------------------------
@dataclass
class Snapshot:
    games: List[Game]
    upcoming: List[Game]            # next game for tracked teams with none today
    updated: float
    error: str = ""
    no_teams: bool = False

    @property
    def live_count(self) -> int:
        return sum(1 for g in self.games if g.state == "in")


class ScoreEngine:
    HOT_LEAD = 10 * 60          # start fast polling this long before a game starts
    HOT_TAIL = 8 * 3600         # ...and stop if a game is somehow still "live" after this
    NEXT_GAME_TTL = 3 * 3600    # how often to look up "next game" for idle teams

    def __init__(self, config: dict, fetcher: Callable[[str], dict] = fetch_json,
                 clock: Callable[[], float] = time.time):
        self.fetch = fetcher
        self.clock = clock
        self.teams = list(config.get("teams") or [])
        self.tracked = {team_key(t["league"], t["id"]) for t in self.teams if t.get("league") in LEAGUES}
        self.live_poll = max(5, int(config.get("live_poll_seconds", 15)))
        self.idle_poll = max(60, int(config.get("idle_poll_seconds", 300)))
        self.feeds = feeds_for(self.teams)
        self.by_feed: Dict[Feed, List[Game]] = {}
        self.feed_days: Dict[Feed, Tuple[str, ...]] = {}
        self.last_full = 0.0
        self.failed: set = set()    # feeds whose last fetch failed; retried every 30 s
        self.next_cache: Dict[Tuple[str, str], Tuple[float, Optional[Game]]] = {}
        self.error = ""

    # -- calendar ----------------------------------------------------------
    def days(self) -> List[str]:
        """Today's local date. Until 6 AM also yesterday, so late games that
        cross midnight keep updating instead of vanishing."""
        now = datetime.fromtimestamp(self.clock())
        days = [now.strftime("%Y%m%d")]
        if now.hour < 6:
            days.insert(0, (now - timedelta(days=1)).strftime("%Y%m%d"))
        return days

    # -- polling -----------------------------------------------------------
    def is_hot(self, g: Game, now: float) -> bool:
        if g.postponed or g.state == "post":
            return False
        return g.state == "in" or (g.start - self.HOT_LEAD <= now <= g.start + self.HOT_TAIL)

    def hot_feeds(self, now: float) -> List[Feed]:
        return [f for f, games in self.by_feed.items() if any(self.is_hot(g, now) for g in games)]

    def _fetch_feed(self, feed: Feed, days: List[str], bust: bool) -> List[Game]:
        merged: Dict[str, Game] = {}
        for url in feed.urls(days, bust=bust):
            for g in parse_scoreboard(self.fetch(url), feed, self.tracked):
                merged[g.id] = g
        return list(merged.values())

    def poll(self) -> Snapshot:
        now = self.clock()
        if not self.tracked:
            return Snapshot([], [], now, no_teams=True)
        days = self.days()
        full = (now - self.last_full >= self.idle_poll or not self.by_feed
                or any(self.feed_days.get(f) != tuple(days) for f in self.feeds))
        if full:
            targets = list(self.feeds)
        else:
            hot = self.hot_feeds(now)
            targets = hot + [f for f in self.feeds if f in self.failed and f not in hot]
        errors = []
        for feed in targets:
            try:
                self.by_feed[feed] = self._fetch_feed(feed, days, bust=not full)
                self.feed_days[feed] = tuple(days)
                self.failed.discard(feed)
            except Exception as e:  # keep the last good data for this feed
                errors.append(f"{feed.slug}: {e.__class__.__name__}")
                self.failed.add(feed)
                if self.feed_days.get(feed) != tuple(days):
                    self.by_feed[feed] = []  # never show yesterday's data as today's
        if full and len(errors) < len(targets):
            self.last_full = now
        self.error = "; ".join(errors)

        games: Dict[str, Game] = {}
        for feed_games in self.by_feed.values():
            for g in feed_games:
                games[g.id] = g
        today = ordered(list(games.values()))
        return Snapshot(today, self.upcoming(today, now), now, self.error)

    def next_delay(self) -> float:
        now = self.clock()
        if self.hot_feeds(now):
            return float(self.live_poll)
        if self.failed:
            return 30.0
        starts = [g.start - self.HOT_LEAD - now for gs in self.by_feed.values() for g in gs
                  if g.state == "pre" and not g.postponed and g.start - self.HOT_LEAD > now]
        delay = min([self.idle_poll] + starts)
        return max(float(self.live_poll), delay)

    # -- next game for teams that are off today -------------------------------
    def upcoming(self, today: List[Game], now: float) -> List[Game]:
        playing = set()
        for g in today:
            for s in (g.home, g.away):
                if s.tracked:
                    playing.add(team_key(g.league_key, s.id))
        out = []
        for t in self.teams:
            lg = LEAGUES.get(t.get("league", ""))
            if not lg:
                continue
            k = team_key(lg.key, t["id"])
            if k in playing:
                continue
            cached = self.next_cache.get(k)
            if cached and now - cached[0] < self.NEXT_GAME_TTL and (not cached[1] or cached[1].start > now):
                g = cached[1]
            else:
                g = self._lookup_next(lg, t, now)
                self.next_cache[k] = (now, g)
            if g and g.id not in {x.id for x in out}:
                out.append(g)
        return sorted(out, key=lambda g: g.start)

    def _lookup_next(self, lg: League, team: dict, now: float) -> Optional[Game]:
        url = f"{API_ROOT}/{lg.sport}/{lg.slug}/teams/{team['id']}/schedule"
        if lg.sport == "soccer":
            url += "?fixture=true"
        try:
            payload = self.fetch(url)
        except Exception:
            return None
        feed = Feed(lg.key, lg.sport, lg.slug)
        # Team schedules use the scoreboard's event shape, except that status
        # lives on the competition and scores can be objects.
        events = []
        for ev in payload.get("events") or []:
            ev = dict(ev)
            comp = dict((ev.get("competitions") or [{}])[0])
            ev.setdefault("status", comp.get("status") or {})
            comp["competitors"] = [dict(c, score=(c.get("score") or {}).get("displayValue", "")
                                        if isinstance(c.get("score"), dict) else c.get("score"))
                                   for c in comp.get("competitors") or []]
            ev["competitions"] = [comp]
            events.append(ev)
        future = [g for g in parse_scoreboard({"events": events}, feed, self.tracked)
                  if g.state == "pre" and g.start > now and not g.postponed]
        return min(future, key=lambda g: g.start) if future else None


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
DEFAULTS = {
    "teams": [],
    "position": "bottom",        # "top" | "bottom"
    "y": None,                   # set when the bar is dragged somewhere else
    "height": 34,
    "speed": 1.5,                # pixels per frame (~60 fps)
    "live_poll_seconds": 15,
    "idle_poll_seconds": 300,
    "show_finals": True,
    "show_upcoming": True,
}


def default_config_path() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "ScoreTicker", "config.json")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/ScoreTicker/config.json")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "score-ticker", "config.json")


class ConfigStore:
    def __init__(self, path: Optional[str] = None):
        self.path = path or default_config_path()
        self.data = dict(DEFAULTS)
        self.exists = False
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                self.data.update({k: v for k, v in loaded.items() if k in DEFAULTS})
                self.exists = True
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            print(f"[score-ticker] Ignoring unreadable config {self.path}: {e}", file=sys.stderr)

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2)
        os.replace(tmp, self.path)
        self.exists = True


# --------------------------------------------------------------------------
# Log file and crash reporting
#
# On Windows the ticker runs under pythonw.exe, which has no console, so an
# error would otherwise vanish without a trace. Everything important goes to
# a log file next to the config, and a crash also pops up a message box.
# --------------------------------------------------------------------------
LOG_PATH = ""
LAST_DETACHED: Optional[subprocess.Popen] = None  # the background process launch_detached started


def init_log(config_path: str) -> str:
    global LOG_PATH
    LOG_PATH = os.path.join(os.path.dirname(config_path) or ".", "score_ticker.log")
    try:
        os.makedirs(os.path.dirname(LOG_PATH) or ".", exist_ok=True)
        # keep the log small: start fresh once it passes ~200 KB
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 200_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
    except OSError:
        pass
    return LOG_PATH


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n"
    if LOG_PATH:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass
    if sys.stderr is not None:  # None under pythonw.exe
        try:
            sys.stderr.write(line)
        except Exception:
            pass


def show_error(title: str, text: str) -> None:
    """A message box that works even when tkinter itself is what failed."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 | 0x40000)  # MB_ICONERROR | MB_TOPMOST
            return
        except Exception:
            pass
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(title, text, parent=r)
        r.destroy()
    except Exception:
        pass


def report_crash(where: str, exc: BaseException) -> None:
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log(f"CRASH in {where}:\n{detail}")
    show_error(f"{APP_NAME} - error",
               f"{APP_NAME} hit an error and has to close.\n\n{exc.__class__.__name__}: {exc}\n\n"
               f"Details were saved to:\n{LOG_PATH or '(no log file)'}")


def environment_summary() -> str:
    return (f"{APP_NAME} {__version__} | Python {sys.version.split()[0]} ({sys.executable}) | "
            f"{sys.platform} | config dir {os.path.dirname(LOG_PATH)}")


def launch_detached(argv: List[str], wait: float = 4.0) -> int:
    """Start the ticker in its own windowless process (pythonw.exe on Windows) so
    closing the console doesn't close the ticker. If that process dies within
    the first few seconds, print why, so the launcher window can show it."""
    exe = sys.executable
    flags = 0
    if os.name == "nt":
        pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(pyw):
            exe = pyw
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    cmd = [exe, os.path.abspath(__file__)] + [a for a in argv if a != "--detach"]
    start = os.path.getsize(LOG_PATH) if LOG_PATH and os.path.exists(LOG_PATH) else 0
    global LAST_DETACHED
    proc = LAST_DETACHED = subprocess.Popen(cmd, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    new_log = ""
    if LOG_PATH and os.path.exists(LOG_PATH):
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as fh:
            fh.seek(start)
            new_log = fh.read()
    if proc.poll() is not None:
        print(f"{APP_NAME} closed right after starting (exit code {proc.returncode}).")
        print(new_log.strip() or "It didn't write any details. Try: python score_ticker.py")
        print(f"\nLog file: {LOG_PATH}")
        return 1
    print(f"{APP_NAME} is running. Look for the bar at the bottom of your screen.")
    if "window shown" in new_log:
        print(new_log.strip().splitlines()[-1].split("  ", 1)[-1])
    print(f"Log file: {LOG_PATH}")
    return 0


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
BG = "#0d1117"
CHROME = "#161b22"
FG = "#e6edf3"
DIM = "#8b949e"
LIVE = "#ff5c5c"
TIME = "#7cc4ff"
FLASH = "#ffd33d"


def _hex_to_rgb(h: str) -> Optional[Tuple[int, int, int]]:
    h = (h or "").strip().lstrip("#")
    if len(h) != 6:
        return None
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return None


def _luma(rgb: Tuple[int, int, int]) -> float:
    r, g, b = (c / 255 for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def readable_color(color: str, alt: str = "") -> str:
    """The team's primary color, made readable on the dark bar. Near-black or
    near-white primaries fall back to the alternate color; dark colors are
    lifted toward white until they have enough contrast."""
    options = [c for c in (_hex_to_rgb(color), _hex_to_rgb(alt)) if c]
    if not options:
        return FG
    rgb = next((c for c in options if 0.15 < _luma(c) < 0.9), options[0])
    lum = _luma(rgb)
    if lum < 0.42:
        t = min(1.0, (0.42 - lum) / max(0.01, 1 - lum) + 0.18)
        rgb = tuple(int(c + (255 - c) * t) for c in rgb)
    return "#%02x%02x%02x" % rgb


def _windows_setup() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
    except Exception:
        pass


def _work_area(root) -> Tuple[int, int, int, int]:
    """(x, y, width, height) of the usable screen area, i.e. excluding the
    Windows taskbar so the bar sits right above it instead of covering it."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        except Exception:
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def run_gui(store: ConfigStore, open_picker: bool = False,
            fetcher: Callable[[str], dict] = fetch_json) -> None:
    _windows_setup()
    import tkinter as tk
    log(f"starting: {environment_summary()}")
    log(f"Tk {tk.TkVersion}")
    root = tk.Tk()

    def on_callback_error(exc_type, exc, tb):  # an error inside a click/timer handler
        exc.__traceback__ = tb
        report_crash("a window event", exc)
        root.after_idle(root.destroy)  # report once, then close instead of limping on
    root.report_callback_exception = on_callback_error

    app = TickerApp(root, store, fetcher)
    if open_picker or not store.data.get("teams"):
        root.after(200, app.open_picker)

    def confirm_visible():
        root.update_idletasks()
        log(f"window shown at x={root.winfo_x()} y={root.winfo_y()} "
            f"size={root.winfo_width()}x{root.winfo_height()} visible={bool(root.winfo_viewable())} "
            f"screen={root.winfo_screenwidth()}x{root.winfo_screenheight()} work_area={_work_area(root)}")
    root.after(1500, confirm_visible)
    root.mainloop()
    log("closed")


class TickerApp:
    BADGE_W = 104
    BUTTONS_W = 58
    GAP = 34

    def __init__(self, root, store: ConfigStore, fetcher: Callable[[str], dict] = fetch_json):
        import tkinter as tk
        import tkinter.font as tkfont
        self.tk = tk
        self.root = root
        self.store = store
        self.fetcher = fetcher
        self.cfg = store.data
        self.snapshot: Optional[Snapshot] = None
        self.prev_scores: Dict[str, Tuple[str, str]] = {}
        self.flash_until: Dict[str, float] = {}
        self.offset = 0.0
        self.strip_w = 0.0
        self.scrolling = False
        self.hovered = False
        self.paused = False
        self.drag_start: Optional[Tuple[int, int, int]] = None
        self.dragged = False
        self.picker = None

        families = set(tkfont.families(root))
        family = next((f for f in ("Segoe UI", "Helvetica Neue", "Arial", "DejaVu Sans", "Liberation Sans")
                       if f in families), "TkDefaultFont")
        h = int(self.cfg.get("height", 34))
        size = max(9, int(h * 0.34))
        self.font = tkfont.Font(root=root, family=family, size=size, weight="bold")
        self.font_reg = tkfont.Font(root=root, family=family, size=size)
        self.font_small = tkfont.Font(root=root, family=family, size=max(7, size - 3), weight="bold")

        root.title(APP_NAME)
        # Borderless bar. Set before the window is first shown: on Windows,
        # toggling it on a window that is already mapped can leave it hidden.
        root.overrideredirect(True)
        root.configure(bg=BG)
        try:
            root.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0, cursor="hand2")
        self.canvas.pack(fill="both", expand=True)
        self.place_window()
        root.deiconify()

        self.menu = tk.Menu(root, tearoff=0)
        self.var_finals = tk.BooleanVar(value=bool(self.cfg.get("show_finals", True)))
        self.var_upcoming = tk.BooleanVar(value=bool(self.cfg.get("show_upcoming", True)))
        self.var_paused = tk.BooleanVar(value=False)
        self.menu.add_command(label="Pick teams…", command=self.open_picker)
        self.menu.add_command(label="Refresh now", command=self.refresh_now)
        self.menu.add_checkbutton(label="Pause scrolling", variable=self.var_paused, command=self.toggle_pause)
        self.menu.add_separator()
        pos = tk.Menu(self.menu, tearoff=0)
        pos.add_command(label="Bottom of screen", command=lambda: self.set_position("bottom"))
        pos.add_command(label="Top of screen", command=lambda: self.set_position("top"))
        self.menu.add_cascade(label="Position", menu=pos)
        spd = tk.Menu(self.menu, tearoff=0)
        for name, value in (("Slow", 0.8), ("Normal", 1.5), ("Fast", 2.6)):
            spd.add_command(label=name, command=lambda v=value: self.set_option("speed", v))
        self.menu.add_cascade(label="Scroll speed", menu=spd)
        self.menu.add_checkbutton(label="Show finished games", variable=self.var_finals,
                                  command=lambda: self.set_option("show_finals", self.var_finals.get()))
        self.menu.add_checkbutton(label="Show next game for teams off today", variable=self.var_upcoming,
                                  command=lambda: self.set_option("show_upcoming", self.var_upcoming.get()))
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self.quit)

        c = self.canvas
        c.bind("<Configure>", lambda e: self.render())
        c.bind("<Enter>", lambda e: self._set_hover(True))
        c.bind("<Leave>", lambda e: self._set_hover(False))
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        for btn in ("<Button-3>", "<Button-2>", "<Control-Button-1>"):
            c.bind(btn, self.on_menu)

        # Background worker: fetches on its own schedule, hands snapshots to the UI thread.
        self.results: "queue.Queue[Snapshot]" = queue.Queue()
        self.wake = threading.Event()
        self.engine_lock = threading.Lock()
        self.engine = ScoreEngine(self.cfg, fetcher)
        self.running = True
        threading.Thread(target=self.worker, name="score-fetch", daemon=True).start()

        self.render()
        self.root.after(250, self.drain_results)
        self.root.after(16, self.tick)
        self.root.after(5000, self.keep_on_top)

    # -- window -------------------------------------------------------------
    def place_window(self) -> None:
        x, y, w, h = _work_area(self.root)
        bar_h = int(self.cfg.get("height", 34))
        if isinstance(self.cfg.get("y"), (int, float)):
            top = int(min(max(self.cfg["y"], y), y + h - bar_h))
        elif self.cfg.get("position") == "top":
            top = y
        else:
            top = y + h - bar_h
        self.root.geometry(f"{w}x{bar_h}+{x}+{top}")

    def keep_on_top(self) -> None:
        if not self.running:
            return
        try:
            self.root.attributes("-topmost", True)
            self.root.lift()
        except self.tk.TclError:
            pass
        self.root.after(5000, self.keep_on_top)

    def set_position(self, where: str) -> None:
        self.cfg["position"] = where
        self.cfg["y"] = None
        self.store.save()
        self.place_window()

    def set_option(self, key: str, value) -> None:
        self.cfg[key] = value
        self.store.save()
        self.render()

    def toggle_pause(self) -> None:
        self.paused = bool(self.var_paused.get())

    def quit(self) -> None:
        self.running = False
        self.wake.set()
        self.root.destroy()

    # -- data ----------------------------------------------------------------
    def worker(self) -> None:
        while self.running:
            with self.engine_lock:
                engine = self.engine
            try:
                snap = engine.poll()
            except Exception as e:  # never let the worker die
                log(f"poll failed: {e.__class__.__name__}: {e}")
                snap = Snapshot(self.snapshot.games if self.snapshot else [], [], time.time(),
                                error=f"{e.__class__.__name__}: {e}")
            if engine is self.engine:
                self.results.put(snap)
                delay = engine.next_delay()
            else:
                delay = 0  # config changed mid-poll; poll again with the new teams
            self.wake.wait(timeout=delay)
            self.wake.clear()

    def refresh_now(self) -> None:
        with self.engine_lock:
            self.engine.last_full = 0
        self.wake.set()

    def apply_teams(self, teams: List[dict]) -> None:
        self.cfg["teams"] = teams
        self.store.save()
        with self.engine_lock:
            self.engine = ScoreEngine(self.cfg, self.fetcher)
        self.snapshot = None
        self.render()
        self.wake.set()

    def drain_results(self) -> None:
        latest = None
        try:
            while True:
                latest = self.results.get_nowait()
        except queue.Empty:
            pass
        if latest is not None:
            self.on_snapshot(latest)
        if self.running:
            self.root.after(250, self.drain_results)

    def on_snapshot(self, snap: Snapshot) -> None:
        now = time.time()
        for g in snap.games:
            scores = (g.home.score, g.away.score)
            old = self.prev_scores.get(g.id)
            if old is not None and old != scores and g.state != "pre":
                self.flash_until[g.id] = now + 20
            self.prev_scores[g.id] = scores
        self.snapshot = snap
        self.render()
        if any(t > now for t in self.flash_until.values()):
            self.root.after(20500, self.render)  # drop the highlight when it expires

    # -- drawing -------------------------------------------------------------
    def visible_games(self) -> List[Game]:
        if not self.snapshot:
            return []
        games = self.snapshot.games
        if not self.cfg.get("show_finals", True):
            games = [g for g in games if g.state != "post"]
        return games

    def render(self) -> None:
        c = self.canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w <= 1:
            return
        c.delete("all")
        mid = h / 2
        x0 = self.BADGE_W + 14
        view_w = w - x0 - self.BUTTONS_W

        items: List[Tuple[str, object]] = [("game", g) for g in self.visible_games()]
        snap = self.snapshot
        if snap and self.cfg.get("show_upcoming", True):
            items += [("next", g) for g in snap.upcoming]
        if not items:
            if not self.cfg.get("teams"):
                msg = "No teams picked yet - click ⚙ to choose your teams  ·  right-click for options"
            elif snap is None:
                msg = "Loading today's games…"
            elif snap.error and not snap.games:
                msg = "Can't reach the score feed right now - retrying…"
            else:
                msg = "No games today for your teams"
            items = [("msg", msg)]

        # Lay out one copy, measure it, and add a second copy if it needs to scroll.
        width = self._draw_strip(items, x0, mid, "copy0")
        self.strip_w = width + self.GAP
        self.scrolling = width > view_w
        if self.scrolling:
            self.offset %= self.strip_w
            self._text(x0 + width + self.GAP / 2, mid, "│", DIM, self.font_reg, "copy0")
            self._draw_strip(items, x0 + self.strip_w, mid, "copy1")
            self._text(x0 + self.strip_w + width + self.GAP / 2, mid, "│", DIM, self.font_reg, "copy1")
            c.move("strip", -self.offset, 0)
        else:
            self.offset = 0.0
        self._draw_chrome(w, h)

    def _draw_strip(self, items, x: float, mid: float, copy: str) -> float:
        start = x
        for n, (kind, obj) in enumerate(items):
            if n:
                x += self.GAP / 2
                self._text(x, mid, "│", DIM, self.font_reg, copy)
                x += self.GAP / 2
            if kind == "msg":
                x = self._text(x, mid, obj, DIM, self.font_reg, copy)
            elif kind == "next":
                x = self._draw_game(obj, x, mid, copy, prefix="NEXT")
            else:
                x = self._draw_game(obj, x, mid, copy)
        return x - start

    def _text(self, x: float, y: float, text: str, color: str, font, copy: str, tags=()) -> float:
        item = self.canvas.create_text(x, y, text=text, fill=color, font=font, anchor="w",
                                       tags=("strip", copy) + tuple(tags))
        box = self.canvas.bbox(item)
        return box[2] if box else x

    def _draw_game(self, g: Game, x: float, mid: float, copy: str, prefix: str = "") -> float:
        tag = (f"game:{g.id}",)
        flash = self.flash_until.get(g.id, 0) > time.time()
        x = self._text(x, mid, (prefix + " · " if prefix else "") + g.label, DIM, self.font_small, copy, tag) + 10

        def team(s: Side, x: float) -> float:
            color = readable_color(s.color, s.alt_color) if s.tracked else FG
            return self._text(x, mid, s.abbr, color, self.font, copy, tag)

        def score(s: Side, other: Side, x: float) -> float:
            lead = _num(s.score) > _num(other.score) or s.winner
            color = FLASH if flash else (FG if (g.state == "in" or lead) else DIM)
            return self._text(x, mid, s.score, color, self.font if (lead or g.state == "in") else self.font_reg,
                              copy, tag)

        show_scores = g.state != "pre" and not (g.postponed and not g.home.score)
        if g.soccer:
            first, second = g.home, g.away
        else:
            first, second = g.away, g.home
        x = team(first, x) + 7
        if show_scores:
            x = score(first, second, x) + 12
        else:
            x = self._text(x, mid, "@" if not g.soccer else "vs", DIM, self.font_reg, copy, tag) + 7
        x = team(second, x) + 7
        if show_scores:
            x = score(second, first, x) + 12
        else:
            x += 5
        st = status_text(g)
        if g.state == "in" and not g.postponed:
            x = self._text(x, mid, "● " + st, LIVE, self.font_small, copy, tag)
        elif g.state == "pre" and not g.postponed:
            x = self._text(x, mid, st, TIME, self.font_small, copy, tag)
        else:
            x = self._text(x, mid, st, DIM, self.font_small, copy, tag)
        return x

    def _draw_chrome(self, w: int, h: int) -> None:
        c = self.canvas
        c.create_rectangle(0, 0, self.BADGE_W, h, fill=CHROME, outline="", tags=("chrome",))
        c.create_rectangle(w - self.BUTTONS_W, 0, w, h, fill=CHROME, outline="", tags=("chrome",))
        c.create_line(0, 0, w, 0, fill="#30363d", tags=("chrome",))
        snap = self.snapshot
        live = snap.live_count if snap else 0
        if live:
            c.create_text(self.BADGE_W / 2, h / 2, text=f"● {live} LIVE", fill=LIVE, font=self.font_small,
                          tags=("chrome",))
        else:
            c.create_text(self.BADGE_W / 2, h / 2, text="SCORES", fill=FG, font=self.font_small, tags=("chrome",))
        if snap and snap.error:
            c.create_oval(self.BADGE_W - 10, 5, self.BADGE_W - 5, 10, fill=FLASH, outline="", tags=("chrome",))
        c.create_text(w - self.BUTTONS_W + 17, h / 2, text="⚙", fill=DIM, font=self.font,
                      tags=("chrome", "btn:settings"))
        c.create_text(w - 17, h / 2, text="✕", fill=DIM, font=self.font, tags=("chrome", "btn:close"))
        c.tag_raise("chrome")

    # -- animation & input ----------------------------------------------------
    def tick(self) -> None:
        if not self.running:
            return
        if self.scrolling and not self.hovered and not self.paused:
            dx = float(self.cfg.get("speed", 1.5))
            self.offset += dx
            self.canvas.move("strip", -dx, 0)
            if self.offset >= self.strip_w:
                self.offset -= self.strip_w
                self.canvas.move("strip", self.strip_w, 0)
        self.root.after(16, self.tick)

    def _set_hover(self, value: bool) -> None:
        self.hovered = value

    def _tags_at(self, event) -> Tuple[str, ...]:
        hits = self.canvas.find_overlapping(event.x, event.y, event.x, event.y)
        for item in reversed(hits):
            tags = self.canvas.gettags(item)
            if any(t.startswith(("btn:", "game:")) for t in tags) or "chrome" in tags:
                return tags
        return ()

    def on_press(self, event) -> None:
        self.drag_start = (event.x_root, event.y_root, self.root.winfo_y())
        self.dragged = False

    def on_drag(self, event) -> None:
        if not self.drag_start:
            return
        x0, y0, wy = self.drag_start
        if abs(event.y_root - y0) > 4 or abs(event.x_root - x0) > 4:
            self.dragged = True
        if self.dragged:
            self.root.geometry(f"+{self.root.winfo_x()}+{wy + event.y_root - y0}")

    def on_release(self, event) -> None:
        if self.dragged:
            self.cfg["y"] = self.root.winfo_y()
            self.store.save()
            self.dragged = False
            return
        tags = self._tags_at(event)
        if "btn:close" in tags:
            self.quit()
        elif "btn:settings" in tags:
            self.open_picker()
        else:
            gid = next((t[5:] for t in tags if t.startswith("game:")), None)
            game = self._find_game(gid) if gid else None
            if game and game.link:
                webbrowser.open(game.link)

    def _find_game(self, gid: str) -> Optional[Game]:
        if not self.snapshot:
            return None
        for g in self.snapshot.games + self.snapshot.upcoming:
            if g.id == gid:
                return g
        return None

    def on_menu(self, event) -> None:
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    # -- team picker -------------------------------------------------------------
    def open_picker(self) -> None:
        if self.picker is not None and self.picker.alive():
            self.picker.focus()
            return
        self.picker = TeamPicker(self.root, list(self.cfg.get("teams") or []), self.apply_teams, self.fetcher)


def _num(s: str) -> float:
    try:
        return float(s)
    except (TypeError, ValueError):
        return -1.0


class TeamPicker:
    """League dropdown + searchable team list on the left, your teams on the right."""

    def __init__(self, root, teams: List[dict], on_save: Callable[[List[dict]], None],
                 fetcher: Callable[[str], dict] = fetch_json):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.on_save = on_save
        self.fetcher = fetcher
        self.teams = list(teams)
        self.cache: Dict[str, List[dict]] = {}
        self.loading: set = set()
        self.results: "queue.Queue[Tuple[str, object]]" = queue.Queue()

        self.win = win = tk.Toplevel(root)
        win.title(f"{APP_NAME} - pick your teams")
        win.geometry("760x520")
        win.minsize(620, 380)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        win.protocol("WM_DELETE_WINDOW", self.save_and_close)

        outer = ttk.Frame(win, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=3)
        outer.columnconfigure(2, weight=2)
        outer.rowconfigure(2, weight=1)

        top = ttk.Frame(outer)
        top.grid(row=0, column=0, rowspan=2, sticky="ew")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="League").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.league_names = [lg.name for lg in LEAGUES.values()]
        self.league_var = tk.StringVar(value=self.league_names[0])
        combo = ttk.Combobox(top, textvariable=self.league_var, values=self.league_names, state="readonly")
        combo.grid(row=0, column=1, sticky="ew")
        combo.bind("<<ComboboxSelected>>", lambda e: self.show_league())
        ttk.Label(top, text="Search").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(6, 0))
        self.search_var = tk.StringVar()
        entry = ttk.Entry(top, textvariable=self.search_var)
        entry.grid(row=1, column=1, sticky="ew", pady=(6, 0))
        entry.focus_set()
        self.search_var.trace_add("write", lambda *a: self.fill_available())

        self.avail = ttk.Treeview(outer, columns=("abbr",), show="tree headings", selectmode="extended")
        self.avail.heading("#0", text="Team")
        self.avail.heading("abbr", text="Abbr")
        self.avail.column("abbr", width=70, stretch=False)
        self.avail.grid(row=2, column=0, sticky="nsew", pady=(8, 0))
        self.avail.bind("<Double-1>", lambda e: self.add())
        self.avail.bind("<Return>", lambda e: self.add())

        mid = ttk.Frame(outer)
        mid.grid(row=2, column=1, padx=10)
        ttk.Button(mid, text="Add →", command=self.add).pack(fill="x", pady=4)
        ttk.Button(mid, text="← Remove", command=self.remove).pack(fill="x", pady=4)

        ttk.Label(outer, text="Your teams").grid(row=1, column=2, sticky="sw")
        self.mine = ttk.Treeview(outer, columns=("league",), show="tree headings", selectmode="extended")
        self.mine.heading("#0", text="Team")
        self.mine.heading("league", text="League")
        self.mine.column("league", width=90, stretch=False)
        self.mine.grid(row=2, column=2, sticky="nsew", pady=(8, 0))
        self.mine.bind("<Double-1>", lambda e: self.remove())
        self.mine.bind("<Delete>", lambda e: self.remove())

        bottom = ttk.Frame(outer)
        bottom.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(12, 0))
        self.status = ttk.Label(bottom, text="Double-click a team to add it.")
        self.status.pack(side="left")
        ttk.Button(bottom, text="Save & close", command=self.save_and_close).pack(side="right")

        self.fill_mine()
        self.show_league()
        win.after(100, self.drain)
        win.lift()
        win.focus_force()

    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except self.tk.TclError:
            return False

    def focus(self) -> None:
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def league_key(self) -> str:
        name = self.league_var.get()
        return next(lg.key for lg in LEAGUES.values() if lg.name == name)

    def show_league(self) -> None:
        key = self.league_key()
        if key not in self.cache and key not in self.loading:
            self.loading.add(key)
            threading.Thread(target=self._load, args=(key,), daemon=True).start()
        self.fill_available()

    def _load(self, key: str) -> None:
        try:
            self.results.put((key, fetch_teams(key, self.fetcher)))
        except Exception as e:
            self.results.put((key, e))

    def drain(self) -> None:
        if not self.alive():
            return
        try:
            while True:
                key, result = self.results.get_nowait()
                self.loading.discard(key)
                if isinstance(result, Exception):
                    self.status.config(text=f"Couldn't load {LEAGUES[key].name} teams ({result.__class__.__name__}). "
                                            "Pick the league again to retry.")
                else:
                    self.cache[key] = result
                if key == self.league_key():
                    self.fill_available()
        except queue.Empty:
            pass
        self.win.after(100, self.drain)

    def fill_available(self) -> None:
        self.avail.delete(*self.avail.get_children())
        key = self.league_key()
        if key not in self.cache:
            self.avail.insert("", "end", iid="__loading", text="Loading teams…")
            return
        q = self.search_var.get().strip().lower()
        chosen = {(t["league"], t["id"]) for t in self.teams}
        for t in self.cache[key]:
            if q and q not in t["name"].lower() and q not in t["abbr"].lower():
                continue
            label = ("✓ " if (key, t["id"]) in chosen else "") + t["name"]
            self.avail.insert("", "end", iid=f"{key}|{t['id']}", text=label, values=(t["abbr"],))

    def fill_mine(self) -> None:
        self.mine.delete(*self.mine.get_children())
        for t in self.teams:
            lg = LEAGUES.get(t["league"])
            self.mine.insert("", "end", iid=f"{t['league']}|{t['id']}", text=t.get("name", t["id"]),
                             values=(lg.label if lg else t["league"],))
        n = len(self.teams)
        self.status.config(text=f"{n} team{'s' if n != 1 else ''} picked. Double-click a team to add it.")

    def add(self) -> None:
        key = self.league_key()
        have = {(t["league"], t["id"]) for t in self.teams}
        for iid in self.avail.selection():
            if iid == "__loading":
                continue
            _, tid = iid.split("|", 1)
            if (key, tid) in have:
                continue
            info = next((t for t in self.cache.get(key, []) if t["id"] == tid), None)
            if info:
                self.teams.append({"league": key, "id": tid, "abbr": info["abbr"], "name": info["name"]})
        self.fill_mine()
        self.fill_available()

    def remove(self) -> None:
        drop = set(self.mine.selection())
        self.teams = [t for t in self.teams if f"{t['league']}|{t['id']}" not in drop]
        self.fill_mine()
        self.fill_available()

    def save_and_close(self) -> None:
        self.on_save(list(self.teams))
        self.win.destroy()


# --------------------------------------------------------------------------
# Console mode
# --------------------------------------------------------------------------
def print_once(store: ConfigStore, league: Optional[str], fetcher=fetch_json) -> int:
    if league:
        lg = LEAGUES.get(league.lower())
        if not lg:
            print(f"Unknown league '{league}'. Choose from: {', '.join(LEAGUES)}")
            return 2
        engine = ScoreEngine({}, fetcher)
        feed = Feed(lg.key, lg.sport, lg.slug, lg.groups)
        games: Dict[str, Game] = {}
        for url in feed.urls(engine.days()):
            for g in parse_scoreboard(fetcher(url), feed, None):
                games[g.id] = g
        rows = ordered(list(games.values()))
        print(f"{lg.name}: {len(rows)} game(s) today")
        for g in rows:
            print("  " + matchup_text(g))
        return 0

    if not store.data.get("teams"):
        print("No teams picked yet. Run without --once to choose teams, or use --once --league nba.")
        return 1
    snap = ScoreEngine(store.data, fetcher).poll()
    names = ", ".join(t.get("abbr") or t.get("name", "?") for t in store.data["teams"])
    print(f"Tracking: {names}")
    if snap.error:
        print(f"(some feeds failed: {snap.error})")
    if not snap.games:
        print("No games today for your teams.")
    for g in snap.games:
        print("  " + matchup_text(g))
    for g in snap.upcoming:
        print("  NEXT  " + matchup_text(g))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Always-on-top live score ticker for the teams you follow.")
    p.add_argument("--pick", action="store_true", help="open the team picker on launch")
    p.add_argument("--once", action="store_true", help="print today's games to the console and exit")
    p.add_argument("--league", help=f"with --once: show every game in a league ({', '.join(LEAGUES)})")
    p.add_argument("--config", help="path to the config file (default: per-user app data folder)")
    p.add_argument("--detach", action="store_true",
                   help="start the ticker in the background and report whether it came up (used by run_windows.bat)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = p.parse_args(argv)
    store = ConfigStore(args.config)
    init_log(store.path)
    if args.once:
        return print_once(store, args.league)
    if args.detach:
        return launch_detached(list(sys.argv[1:] if argv is None else argv))
    try:
        run_gui(store, open_picker=args.pick)
    except ImportError as e:
        log(f"tkinter missing: {e}")
        show_error(f"{APP_NAME} - Python is missing tkinter",
                   "This Python doesn't include tkinter, which the ticker needs for its window.\n\n"
                   "Windows/macOS: reinstall Python from python.org and keep \"tcl/tk and IDLE\" ticked.\n"
                   "Linux: install your distro's python3-tk package.")
        return 1
    except Exception as e:
        report_crash("startup", e)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenPipeError, KeyboardInterrupt):
        sys.exit(0)
