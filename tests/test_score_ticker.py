"""Tests for Score Ticker. Run from the project folder:

    python -m unittest discover -s tests -v

Fixtures in tests/fixtures are real ESPN responses saved on 2026-12-15
(nba_scoreboard_live.json is a real pre-game payload switched to an
in-progress status, since no NBA game was live when it was captured).
Set SCORE_TICKER_LIVE=1 to also hit the real ESPN endpoints.
The GUI tests are skipped automatically when no display is available.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import score_ticker as st  # noqa: E402


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as fh:
        return json.load(fh)


NBA_PRE = fixture("nba_scoreboard_pre.json")
NBA_LIVE = fixture("nba_scoreboard_live.json")
EFL_LIVE = fixture("efl_cup_live.json")
NFL_FINAL = fixture("nfl_scoreboard_final.json")
NBA_SCHEDULE = fixture("nba_team_schedule.json")
NBA_TEAMS = fixture("nba_teams.json")
EMPTY = {"events": []}

CAVS = {"league": "nba", "id": "5", "abbr": "CLE", "name": "Cleveland Cavaliers"}
PISTONS = {"league": "nba", "id": "8", "abbr": "DET", "name": "Detroit Pistons"}
MAN_CITY = {"league": "epl", "id": "382", "abbr": "MNC", "name": "Manchester City"}
STEELERS = {"league": "nfl", "id": "23", "abbr": "PIT", "name": "Pittsburgh Steelers"}

def _probe_tk():
    try:
        import tkinter as tk
        r = tk.Tk()
        r.destroy()
        return True
    except Exception:
        return False


_tk_root_ok = _probe_tk()

NBA_FEED = st.Feed("nba", "basketball", "nba")
EFL_FEED = st.Feed("epl", "soccer", "eng.league_cup")


class FakeESPN:
    """Routes URLs to canned payloads and records what was requested."""

    def __init__(self, routes):
        self.routes = routes  # list of (substring, payload or Exception)
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        for needle, payload in self.routes:
            if needle in url:
                if isinstance(payload, Exception):
                    raise payload
                return payload
        return EMPTY

    def hits(self, needle):
        return [u for u in self.calls if needle in u]


def start_of(payload, i=0):
    return st._parse_time(payload["events"][i]["date"])


class ParsingTests(unittest.TestCase):
    def test_all_games_when_not_filtering(self):
        games = st.parse_scoreboard(NBA_PRE, NBA_FEED, None)
        self.assertEqual(len(games), len(NBA_PRE["events"]))
        g = games[0]
        self.assertEqual(g.state, "pre")
        self.assertEqual(g.label, "NBA")
        self.assertTrue(g.id.startswith("basketball:"))
        self.assertTrue(g.link.startswith("https://www.espn.com/"))

    def test_only_tracked_teams_are_kept(self):
        tracked = {st.team_key("nba", "5")}
        games = st.parse_scoreboard(NBA_PRE, NBA_FEED, tracked)
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].home.abbr, "CLE")
        self.assertTrue(games[0].home.tracked)
        self.assertFalse(games[0].away.tracked)

    def test_live_game(self):
        g = st.parse_scoreboard(NBA_LIVE, NBA_FEED, None)[0]
        self.assertEqual(g.state, "in")
        self.assertEqual(st.status_text(g), "3:45 - 3rd")
        self.assertEqual({g.home.score, g.away.score}, {"71", "68"})

    def test_live_soccer_cup_game(self):
        tracked = {st.team_key("epl", "382")}
        games = st.parse_scoreboard(EFL_LIVE, EFL_FEED, tracked)
        self.assertEqual(len(games), 1)
        g = games[0]
        self.assertTrue(g.soccer)
        self.assertEqual(g.label, "EFL CUP")
        self.assertEqual(g.state, "in")
        self.assertTrue(g.detail.endswith("'"))  # match minute, e.g. 33'

    def test_final(self):
        g = st.parse_scoreboard(NFL_FINAL, st.Feed("nfl", "football", "nfl"), None)[0]
        self.assertEqual(g.state, "post")
        self.assertEqual(st.status_text(g), "FINAL")
        self.assertTrue(g.home.winner or g.away.winner)

    def test_teams_list(self):
        teams = st.parse_teams(NBA_TEAMS)
        self.assertEqual(len(teams), 30)
        self.assertIn({"id": "8", "abbr": "DET", "name": "Detroit Pistons"}, teams)
        self.assertEqual(teams, sorted(teams, key=lambda t: t["name"].lower()))

    def test_garbage_is_ignored(self):
        self.assertEqual(st.parse_scoreboard({}, NBA_FEED, None), [])
        self.assertEqual(st.parse_scoreboard({"events": [{"id": "1"}]}, NBA_FEED, None), [])

    def test_time_parsing(self):
        self.assertEqual(st._parse_time("2026-12-16T01:00Z"),
                         datetime.fromisoformat("2026-12-16T01:00:00+00:00").timestamp())
        self.assertIsNone(st._parse_time("not a date"))


class DisplayTests(unittest.TestCase):
    def game(self, **kw):
        g = st.parse_scoreboard(NBA_PRE, NBA_FEED, None)[0]
        for k, v in kw.items():
            setattr(g, k, v)
        return g

    def test_pre_shows_local_start_time(self):
        g = self.game()
        expected = datetime.fromtimestamp(g.start).strftime("%I:%M %p").lstrip("0")
        self.assertEqual(st.status_text(g, now=g.start - 3600), expected)

    def test_pre_on_another_day(self):
        g = self.game()
        self.assertTrue(st.status_text(g, now=g.start - 86400).startswith("Tomorrow "))

    def test_soccer_full_time_reads_final(self):
        g = self.game(state="post", detail="FT")
        self.assertEqual(st.status_text(g), "FINAL")
        g = self.game(state="post", detail="Final/OT")
        self.assertEqual(st.status_text(g), "FINAL/OT")

    def test_postponed(self):
        g = self.game(state="post", status_name="STATUS_POSTPONED", detail="Postponed")
        self.assertTrue(g.postponed)
        self.assertEqual(st.status_text(g), "Postponed")

    def test_order_live_then_upcoming_then_final(self):
        base = st.parse_scoreboard(NBA_PRE, NBA_FEED, None)
        a, b = base[0], base[1]
        live = st.parse_scoreboard(NBA_LIVE, NBA_FEED, None)[0]
        live.id = "live"
        final = st.parse_scoreboard(NFL_FINAL, st.Feed("nfl", "football", "nfl"), None)[0]
        ordered = st.ordered([final, b, a, live])
        self.assertEqual([g.state for g in ordered], ["in", "pre", "pre", "post"])
        self.assertLessEqual(ordered[1].start, ordered[2].start)

    def test_readable_colors(self):
        self.assertEqual(st.readable_color("000000", "c4ced4"), "#c4ced4")  # black -> alternate
        self.assertEqual(st.readable_color("", ""), st.FG)
        r, g, b = st._hex_to_rgb(st.readable_color("00539b", "ffffff"))  # dark blue gets lifted
        self.assertGreater(st._luma((r, g, b)), 0.4)


class FeedTests(unittest.TestCase):
    def test_soccer_club_also_polls_its_cups(self):
        slugs = [f.slug for f in st.feeds_for([MAN_CITY])]
        self.assertEqual(slugs[0], "eng.1")
        self.assertIn("eng.league_cup", slugs)
        self.assertIn("uefa.champions", slugs)

    def test_feeds_are_deduplicated(self):
        feeds = st.feeds_for([CAVS, PISTONS, MAN_CITY, {"league": "laliga", "id": "86"}])
        keys = [(f.sport, f.slug) for f in feeds]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(keys.count(("soccer", "uefa.champions")), 1)

    def test_unknown_league_is_skipped(self):
        self.assertEqual(st.feeds_for([{"league": "cricket", "id": "1"}]), [])

    def test_college_urls_use_groups(self):
        lg = st.LEAGUES["ncaaf"]
        urls = st.Feed(lg.key, lg.sport, lg.slug, lg.groups).urls(["20261215"])
        self.assertEqual(len(urls), 2)
        self.assertTrue(any("groups=80" in u for u in urls) and any("groups=81" in u for u in urls))
        self.assertTrue(all("dates=20261215" in u for u in urls))

    def test_cache_bust_only_when_asked(self):
        self.assertNotIn("_=", NBA_FEED.urls(["20261215"])[0])
        self.assertIn("_=", NBA_FEED.urls(["20261215"], bust=True)[0])

    def test_soccer_ids_shared_across_competitions(self):
        self.assertEqual(st.team_key("epl", "382"), ("soccer", "382"))
        self.assertEqual(st.team_key("nba", "8"), ("nba", "8"))
        self.assertNotEqual(st.team_key("ncaaf", "130"), st.team_key("ncaam", "130"))


class EngineTests(unittest.TestCase):
    def engine(self, teams, routes, now):
        fake = FakeESPN(routes)
        return st.ScoreEngine({"teams": teams}, fake, clock=lambda: now[0]), fake

    def test_no_teams(self):
        snap = st.ScoreEngine({"teams": []}, FakeESPN([])).poll()
        self.assertTrue(snap.no_teams)

    def test_full_poll_then_only_hot_feeds(self):
        now = [start_of(NBA_PRE) - 5 * 60]  # Cavs tip off in 5 minutes
        eng, fake = self.engine([CAVS, STEELERS], [
            ("/nba/scoreboard", NBA_PRE), ("/nfl/scoreboard", NFL_FINAL),
            ("/schedule", EMPTY)], now)
        snap = eng.poll()
        # Cavs (upcoming) first, then the Steelers' final at Jacksonville
        self.assertEqual([g.home.abbr for g in snap.games], ["CLE", "JAX"])
        self.assertEqual(len(fake.hits("/nba/scoreboard")), 1)
        self.assertEqual(len(fake.hits("/nfl/scoreboard")), 1)
        # Within the 10-minute lead window the NBA feed is hot: fast polling, NFL left alone.
        self.assertEqual(eng.next_delay(), 15.0)
        now[0] += 15
        eng.poll()
        self.assertEqual(len(fake.hits("/nba/scoreboard")), 2)
        self.assertEqual(len(fake.hits("/nfl/scoreboard")), 1)
        self.assertIn("_=", fake.hits("/nba/scoreboard")[-1])  # live polls skip CDN caches

    def test_idle_waits_until_shortly_before_tip(self):
        now = [start_of(NBA_PRE) - 3 * 3600]
        eng, _ = self.engine([CAVS], [("/nba/scoreboard", NBA_PRE), ("/schedule", EMPTY)], now)
        eng.poll()
        self.assertEqual(eng.next_delay(), 300.0)  # idle poll interval
        now[0] = start_of(NBA_PRE) - 12 * 60
        self.assertAlmostEqual(eng.next_delay(), 120.0, delta=1)  # wakes 10 minutes before

    def test_live_game_polls_fast_and_tracks_score_changes(self):
        now = [start_of(NBA_LIVE) + 3600]
        live = json.loads(json.dumps(NBA_LIVE))
        eng, fake = self.engine([CAVS], [("/nba/scoreboard", live), ("/schedule", EMPTY)], now)
        snap = eng.poll()
        self.assertEqual(snap.live_count, 1)
        self.assertEqual(eng.next_delay(), 15.0)
        live["events"][0]["competitions"][0]["competitors"][0]["score"] = "74"
        now[0] += 15
        snap = eng.poll()
        self.assertIn("74", (snap.games[0].home.score, snap.games[0].away.score))

    def test_final_game_is_not_hot(self):
        now = [start_of(NFL_FINAL) + 4 * 3600]
        eng, _ = self.engine([STEELERS], [("/nfl/scoreboard", NFL_FINAL), ("/schedule", EMPTY)], now)
        snap = eng.poll()
        self.assertEqual(snap.games[0].state, "post")
        self.assertEqual(eng.hot_feeds(now[0]), [])
        self.assertEqual(eng.next_delay(), 300.0)

    def test_soccer_club_found_in_cup_feed(self):
        now = [start_of(EFL_LIVE) + 1800]
        eng, _ = self.engine([MAN_CITY], [("/eng.league_cup/scoreboard", EFL_LIVE), ("/schedule", EMPTY)], now)
        snap = eng.poll()
        self.assertEqual(len(snap.games), 1)
        self.assertEqual(snap.games[0].label, "EFL CUP")
        self.assertEqual(snap.live_count, 1)

    def test_failed_feed_keeps_last_good_data(self):
        now = [start_of(NBA_LIVE) + 3600]
        routes = [("/nba/scoreboard", NBA_LIVE), ("/schedule", EMPTY)]
        eng, fake = self.engine([CAVS], routes, now)
        self.assertEqual(len(eng.poll().games), 1)
        routes[0] = ("/nba/scoreboard", OSError("network down"))
        now[0] += 15
        snap = eng.poll()
        self.assertEqual(len(snap.games), 1)
        self.assertIn("OSError", snap.error)

    def test_failed_feed_retried_without_waiting_for_full_refresh(self):
        now = [start_of(NFL_FINAL) + 4 * 3600]
        routes = [("/nfl/scoreboard", OSError("blip")), ("/schedule", EMPTY)]
        eng, fake = self.engine([STEELERS], routes, now)
        eng.poll()
        self.assertEqual(eng.next_delay(), 30.0)
        routes[0] = ("/nfl/scoreboard", NFL_FINAL)
        now[0] += 30
        snap = eng.poll()
        self.assertEqual(len(snap.games), 1)
        self.assertEqual(snap.error, "")
        self.assertEqual(eng.next_delay(), 300.0)

    def test_total_failure_retries_in_30s(self):
        now = [time.time()]
        eng, _ = self.engine([CAVS], [("/nba/scoreboard", OSError("offline")), ("/schedule", EMPTY)], now)
        snap = eng.poll()
        self.assertEqual(snap.games, [])
        self.assertTrue(snap.error)
        self.assertEqual(eng.next_delay(), 30.0)

    def test_new_day_drops_yesterdays_games(self):
        now = [start_of(NFL_FINAL) + 3600]
        routes = [("/nfl/scoreboard", NFL_FINAL), ("/schedule", EMPTY)]
        eng, _ = self.engine([STEELERS], routes, now)
        self.assertEqual(len(eng.poll().games), 1)
        routes[0] = ("/nfl/scoreboard", EMPTY)
        now[0] += 2 * 86400
        self.assertEqual(eng.poll().games, [])

    def test_days_include_yesterday_after_midnight(self):
        late = datetime(2026, 12, 16, 1, 30).timestamp()
        eng = st.ScoreEngine({"teams": [CAVS]}, FakeESPN([]), clock=lambda: late)
        self.assertEqual(eng.days(), ["20261215", "20261216"])
        noon = datetime(2026, 12, 16, 12, 0).timestamp()
        eng = st.ScoreEngine({"teams": [CAVS]}, FakeESPN([]), clock=lambda: noon)
        self.assertEqual(eng.days(), ["20261216"])

    def test_next_game_for_team_off_today(self):
        now = [st._parse_time(NBA_SCHEDULE["events"][1]["date"]) + 6 * 3600]
        eng, fake = self.engine([PISTONS], [("/nba/scoreboard", NBA_PRE),
                                            ("/teams/8/schedule", NBA_SCHEDULE)], now)
        snap = eng.poll()
        self.assertEqual(snap.games, [])
        self.assertEqual(len(snap.upcoming), 1)
        nxt = snap.upcoming[0]
        self.assertEqual(nxt.state, "pre")
        self.assertGreater(nxt.start, now[0])
        self.assertEqual(nxt.start, st._parse_time(NBA_SCHEDULE["events"][2]["date"]))
        # cached: no second schedule request on the next poll
        eng.poll()
        self.assertEqual(len(fake.hits("/schedule")), 1)

    def test_next_game_skipped_when_team_plays_today(self):
        now = [start_of(NBA_PRE) - 3600]
        eng, fake = self.engine([CAVS], [("/nba/scoreboard", NBA_PRE), ("/schedule", NBA_SCHEDULE)], now)
        snap = eng.poll()
        self.assertEqual(snap.upcoming, [])
        self.assertEqual(fake.hits("/schedule"), [])


class ConfigTests(unittest.TestCase):
    def test_roundtrip_and_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "config.json")
            store = st.ConfigStore(path)
            self.assertFalse(store.exists)
            self.assertEqual(store.data["live_poll_seconds"], 15)
            store.data["teams"] = [CAVS]
            store.save()
            again = st.ConfigStore(path)
            self.assertTrue(again.exists)
            self.assertEqual(again.data["teams"], [CAVS])

    def test_corrupt_config_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as fh:
                fh.write("{not json")
            with mock.patch("sys.stderr"):
                store = st.ConfigStore(path)
            self.assertEqual(store.data["teams"], [])


class ConsoleTests(unittest.TestCase):
    def test_once_league(self):
        fake = FakeESPN([("/nba/scoreboard", NBA_PRE)])
        with mock.patch("builtins.print") as p:
            self.assertEqual(st.print_once(st.ConfigStore(os.devnull + "x"), "nba", fake), 0)
        out = "\n".join(str(c.args[0]) for c in p.call_args_list)
        self.assertIn("SA @ CLE", out)

    def test_once_unknown_league(self):
        with mock.patch("builtins.print"):
            self.assertEqual(st.print_once(st.ConfigStore(os.devnull + "x"), "xfl", FakeESPN([])), 2)


class LogAndLaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = os.path.join(self.tmp.name, "config.json")
        self.old_log = st.LOG_PATH
        st.init_log(self.cfg)

    def tearDown(self):
        child = st.LAST_DETACHED
        if child is not None and child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        st.LAST_DETACHED = None
        st.LOG_PATH = self.old_log
        self.tmp.cleanup()

    def read_log(self):
        with open(st.LOG_PATH, encoding="utf-8") as fh:
            return fh.read()

    def test_log_lives_next_to_config(self):
        self.assertEqual(os.path.dirname(st.LOG_PATH), self.tmp.name)
        with mock.patch("sys.stderr"):
            st.log("hello")
        self.assertIn("hello", self.read_log())

    def test_crash_is_logged_and_shown(self):
        try:
            raise ValueError("boom")
        except ValueError as e:
            with mock.patch.object(st, "show_error") as shown, mock.patch("sys.stderr"):
                st.report_crash("startup", e)
        text = self.read_log()
        self.assertIn("CRASH in startup", text)
        self.assertIn("ValueError: boom", text)
        self.assertIn('raise ValueError("boom")', text)  # full traceback, not just the message
        title, body = shown.call_args[0]
        self.assertIn("boom", body)
        self.assertIn(st.LOG_PATH, body)

    def test_detach_reports_a_process_that_dies_at_once(self):
        with mock.patch("builtins.print") as out:
            code = st.launch_detached(["--config", self.cfg, "--no-such-flag"], wait=10)
        self.assertEqual(code, 1)
        self.assertIn("closed right after starting", str(out.call_args_list[0]))

    @unittest.skipIf(_tk_root_ok is False, "no display / tkinter")
    def test_detach_starts_the_real_app_and_its_window_shows(self):
        with open(self.cfg, "w") as fh:
            json.dump({"teams": [CAVS]}, fh)
        with mock.patch("builtins.print") as out:
            code = st.launch_detached(["--config", self.cfg], wait=6)
        printed = " ".join(str(c) for c in out.call_args_list)
        self.assertEqual(code, 0, printed)
        self.assertIsNone(st.LAST_DETACHED.poll())       # still running in the background
        self.assertIn("is running", printed)
        text = self.read_log()
        self.assertIn("starting: Score Ticker", text)
        self.assertIn("visible=True", text)


def _tk_root():
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        return root
    except Exception:
        return None


@unittest.skipIf(_tk_root() is None, "no display / tkinter")
class GuiTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.tmp = tempfile.TemporaryDirectory()
        self.store = st.ConfigStore(os.path.join(self.tmp.name, "config.json"))
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass
        self.tmp.cleanup()

    def pump(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            time.sleep(0.01)

    def make_app(self, teams, routes):
        self.store.data["teams"] = teams
        fake = FakeESPN(routes)
        app = st.TickerApp(self.root, self.store, fake)
        self.pump(1.0)
        return app, fake

    def test_empty_state_message(self):
        app, _ = self.make_app([], [])
        texts = [app.canvas.itemcget(i, "text") for i in app.canvas.find_withtag("strip")]
        self.assertTrue(any("No teams picked yet" in t for t in texts))
        app.quit()

    def test_live_game_drawn_and_clickable(self):
        app, _ = self.make_app([CAVS], [("/nba/scoreboard", NBA_LIVE), ("/schedule", EMPTY)])
        self.assertIsNotNone(app.snapshot)
        texts = [app.canvas.itemcget(i, "text") for i in app.canvas.find_withtag("strip")]
        self.assertIn("CLE", texts)
        self.assertIn("● 3:45 - 3rd", texts)
        badge = [app.canvas.itemcget(i, "text") for i in app.canvas.find_withtag("chrome")
                 if app.canvas.type(i) == "text"]
        self.assertIn("● 1 LIVE", badge)
        # click the team abbreviation -> opens the ESPN game page
        item = next(i for i in app.canvas.find_withtag("strip") if app.canvas.itemcget(i, "text") == "CLE")
        x1, y1, x2, y2 = app.canvas.bbox(item)
        with mock.patch("webbrowser.open") as wb:
            ev = mock.Mock(x=(x1 + x2) // 2, y=(y1 + y2) // 2, x_root=0, y_root=0)
            app.on_press(ev)
            app.on_release(ev)
        wb.assert_called_once()
        self.assertIn("espn.com", wb.call_args[0][0])
        app.quit()

    def test_many_games_scroll_and_loop(self):
        many = json.loads(json.dumps(NBA_PRE))
        many["events"] = many["events"] * 12
        for n, ev in enumerate(many["events"]):
            ev = json.loads(json.dumps(ev))
            ev["id"] = str(1000 + n)
            many["events"][n] = ev
        app, _ = self.make_app([CAVS], [("/nba/scoreboard", many), ("/schedule", EMPTY)])
        app.cfg["show_upcoming"] = False
        app.render()
        self.assertTrue(app.scrolling)
        app.cfg["speed"] = 40.0
        start = app.offset
        self.pump(0.5)
        self.assertNotEqual(app.offset, start)
        self.assertLess(app.offset, app.strip_w)  # wraps instead of running off forever
        app.hovered = True                         # hovering pauses
        held = app.offset
        self.pump(0.3)
        self.assertEqual(app.offset, held)
        app.quit()

    def test_score_change_flashes(self):
        app, _ = self.make_app([CAVS], [("/nba/scoreboard", NBA_LIVE), ("/schedule", EMPTY)])
        snap = app.snapshot
        g = snap.games[0]
        g.home.score = str(int(g.home.score) + 3)
        app.on_snapshot(snap)
        self.assertGreater(app.flash_until.get(g.id, 0), time.time())
        app.quit()

    def test_picker_add_remove_save(self):
        saved = []
        fake = FakeESPN([("/basketball/nba/teams", NBA_TEAMS)])
        picker = st.TeamPicker(self.root, [], saved.append, fake)
        picker.league_var.set("NBA")
        picker.show_league()
        self.pump(0.8)
        self.assertIn("nba|8", picker.avail.get_children())
        picker.search_var.set("detroit")
        self.pump(0.1)
        self.assertEqual(list(picker.avail.get_children()), ["nba|8"])
        picker.avail.selection_set("nba|8")
        picker.add()
        self.assertEqual(picker.teams, [{"league": "nba", "id": "8", "abbr": "DET", "name": "Detroit Pistons"}])
        picker.mine.selection_set("nba|8")
        picker.remove()
        self.assertEqual(picker.teams, [])
        picker.avail.selection_set("nba|8")
        picker.add()
        picker.save_and_close()
        self.assertEqual(saved, [[PISTONS]])


@unittest.skipUnless(os.environ.get("SCORE_TICKER_LIVE"), "set SCORE_TICKER_LIVE=1 to hit ESPN")
class LiveTests(unittest.TestCase):
    def test_every_league_and_cup_endpoint_answers(self):
        today = datetime.now().strftime("%Y%m%d")
        for lg in st.LEAGUES.values():
            teams = st.fetch_teams(lg.key)
            self.assertGreater(len(teams), 10, lg.key)
            for feed in st.feeds_for([{"league": lg.key, "id": teams[0]["id"]}]):
                for url in feed.urls([today]):
                    payload = st.fetch_json(url)
                    self.assertIsInstance(payload.get("events"), list, url)
                    st.parse_scoreboard(payload, feed, None)


if __name__ == "__main__":
    unittest.main()
