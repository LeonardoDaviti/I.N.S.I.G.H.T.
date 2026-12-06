"""Settings for the browser sessions (0293 slice 3): the routes through the app, a fake browser service (FakeBrowser),
the real store. The login window's proxy: files and the WebSocket only with an open window's token. Synthetic only.
"""
from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

import psycopg

from insight_core.db.repo_browser_sessions import BrowserSessionsRepository
from insight_core.routers import browser_sessions as route
from insight_core.services.browser_sessions import PACE_KEY, BrowserSessions
from insight_core.tests._db import db_url, requires_test_db
from insight_core.tests._kind_fakes import FakeBrowser
from insight_core.tests.test_markx_api import call


def raw_get(path: str, *, method: str = "GET", client: str = "127.0.0.1", headers: dict | None = None):
    """(status, body bytes) of a request through the app from `client` (a file, not JSON)."""
    import main

    async def go():
        sent = [(b"host", b"test")] + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
                 "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"",
                 "headers": sent, "client": (client, 1), "server": ("test", 80)}
        out = {"status": 0, "body": b""}
        done = asyncio.Event()

        async def receive():
            if out.get("asked"):
                await done.wait()
                return {"type": "http.disconnect"}
            out["asked"] = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                out["status"] = message["status"]
            elif message["type"] == "http.response.body":
                out["body"] += message.get("body", b"")
                if not message.get("more_body"):
                    done.set()

        await main.app(scope, receive, send)
        return out["status"], out["body"]

    return asyncio.run(go())


def _status(**fields) -> dict:
    return {"state": "ok", "logged_in": True, "as": "test_reader", "cookie_days_left": 180.5, **fields}


@requires_test_db
class SettingsRoutes(unittest.TestCase):
    def setUp(self):
        self.url = db_url()
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM browser_sessions")
            cur.execute("DELETE FROM system_settings WHERE key = %s", (PACE_KEY,))
            conn.commit()
        self.browser = FakeBrowser(statuses=[_status()])
        self.browser.scripted = {"stats": {"today": {"actions": 12, "requests": 140, "renders": 3, "limited": 0,
                                                     "challenges": 0, "logouts": 0, "refused": 0}}}
        route.use(BrowserSessions(self.url, browser=self.browser))
        self.addCleanup(route.use, None)

    def test_without_the_service_every_route_is_404(self):
        route.use(BrowserSessions(self.url, browser=None))
        self.assertEqual(call("GET", "/api/browser")[0], 404)
        self.assertEqual(call("POST", "/api/browser/reddit/login/start")[0], 404)
        self.assertEqual(call("GET", "/api/browser/vnc/anything/vnc.html")[0], 404)

    def test_the_page_says_who_and_how_long(self):
        status, body = call("POST", "/api/browser/reddit/check")
        self.assertEqual((status, body["logged_in"], body["account"], body["cookie_days_left"]),
                         (200, True, "test_reader", 180.5))
        status, page = call("GET", "/api/browser")
        self.assertEqual(status, 200)
        [row] = page["sites"]
        self.assertEqual((row["label"], row["account"], row["login"]["open"]), ("Reddit", "test_reader", False))
        self.assertEqual(page["today"]["requests"], 140)
        self.assertEqual(page["pace"], {"gap_min": 3.0, "gap_max": 5.0, "budget": 300})

    def test_the_hours_share_is_shown_and_a_spent_hour_is_no_pause(self):
        # 0303: the service's hour per site reaches the page; a check in a spent hour keeps no pause
        hour = {"allowance": 13, "actions": 9, "carry": 4, "left": 8, "next_at": 1796086800.0}
        self.browser.scripted["stats"] = {**self.browser.scripted["stats"], "sites": {"reddit": {"hour": hour}}}
        self.browser.statuses = [{"state": "limited", "until": 1796086800.0, "reason": "hour", "logged_in": None}]
        status, body = call("POST", "/api/browser/reddit/check")
        self.assertEqual((status, body["paused_until"], body["pause_reason"]), (200, None, None))
        [row] = call("GET", "/api/browser")[1]["sites"]
        self.assertEqual(row["hour"], hour)

    def test_logged_out_says_log_in_again_then_a_login_by_magic_link(self):
        self.browser.statuses = [{"state": "logged_out", "logged_in": False, "as": None}]
        self.assertFalse(call("POST", "/api/browser/reddit/check")[1]["logged_in"])
        status, row = call("POST", "/api/browser/reddit/login/start")
        self.assertEqual(status, 200)
        token = BrowserSessionsRepository(self.url).get("reddit").login_token
        self.assertTrue(row["login"]["open"])
        self.assertIn(f"/api/browser/vnc/{token}/vnc.html", row["login"]["vnc"])
        self.assertIn(f"path=api/browser/vnc/{token}/websockify", row["login"]["vnc"])
        self.assertEqual(call("POST", "/api/browser/reddit/login/open", body={"address": "not a link"})[0], 400)
        self.browser.logins = [{"state": "ok", "logged_in": True}]
        self.browser.statuses = [_status()]
        status, row = call("POST", "/api/browser/reddit/login/open",
                           body={"address": "https://www.reddit.com/account/login/magic?token=synthetic"})
        self.assertEqual((status, row["logged_in"], row["account"]), (200, True, "test_reader"))
        self.assertIn(("login_open", "reddit", "https://www.reddit.com/account/login/magic?token=synthetic"),
                      self.browser.calls)
        row = call("POST", "/api/browser/reddit/login/end")[1]
        self.assertFalse(row["login"]["open"])
        self.assertIsNone(BrowserSessionsRepository(self.url).get("reddit").login_token)

    def test_the_window_is_reachable_only_with_an_open_windows_token(self):
        self.assertEqual(call("GET", "/api/browser/vnc/guess/vnc.html")[0], 404)
        call("POST", "/api/browser/reddit/login/start")
        token = BrowserSessionsRepository(self.url).get("reddit").login_token
        status, body = raw_get(f"/api/browser/vnc/{token}/app/ui.js")
        self.assertEqual((status, body), (200, b"<html>noVNC app/ui.js</html>"))
        self.assertEqual(self.browser.calls[-1], ("vnc_get", "app/ui.js"))
        self.assertEqual(call("GET", f"/api/browser/vnc/{token}/../etc/passwd")[0], 404)
        BrowserSessionsRepository(self.url).record("reddit", login_until=datetime.now(timezone.utc) - timedelta(1))
        self.assertEqual(call("GET", f"/api/browser/vnc/{token}/vnc.html")[0], 404)   # past its time
        call("POST", "/api/browser/reddit/login/start")
        token = BrowserSessionsRepository(self.url).get("reddit").login_token
        call("POST", "/api/browser/reddit/login/end")
        self.assertEqual(call("GET", f"/api/browser/vnc/{token}/vnc.html")[0], 404)   # closed

    def test_log_out_clears_the_session(self):
        call("POST", "/api/browser/reddit/check")
        status, row = call("POST", "/api/browser/reddit/logout")
        self.assertEqual((status, row["logged_in"], row["account"]), (200, False, None))
        self.assertIn(("logout", "reddit"), self.browser.calls)

    def test_the_pace_is_bounded_kept_and_sent(self):
        status, pace = call("PUT", "/api/browser/pace", body={"gap_min": 1, "gap_max": 2, "budget": 99999})
        self.assertEqual(status, 200)
        self.assertEqual(self.browser.pace_set, {"gap_min": 3.0, "gap_max": 3.0, "budget": 2000})
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT value FROM system_settings WHERE key = %s", (PACE_KEY,))
            self.assertEqual(cur.fetchone()[0], {"gap_min": 3.0, "gap_max": 3.0, "budget": 2000})
        self.assertEqual(call("PUT", "/api/browser/pace", body={"budget": "lots"})[0], 400)
        self.assertEqual(call("GET", "/api/browser")[1]["pace"]["budget"], 2000)


@requires_test_db
class OnlyFromYourDevices(unittest.TestCase):
    """The login routes and the window: the server itself or Tailscale; the LAN and the internet 403, before a token."""

    def setUp(self):
        self.url = db_url()
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM browser_sessions")
            conn.commit()
        route.use(BrowserSessions(self.url, browser=FakeBrowser(statuses=[_status()])))
        self.addCleanup(route.use, None)

    def test_who_may_open_the_window(self):
        for client, status in (("127.0.0.1", 200), ("100.101.102.103", 200), ("fd7a:115c:a1e0::5", 200),
                               ("192.168.1.20", 403), ("8.8.8.8", 403), ("172.20.0.9", 403)):
            self.assertEqual(raw_get("/api/browser/reddit/login/start", method="POST", client=client)[0], status, client)
        token = BrowserSessionsRepository(self.url).get("reddit").login_token
        self.assertEqual(raw_get(f"/api/browser/vnc/{token}/vnc.html", client="100.64.0.7")[0], 200)
        self.assertEqual(raw_get(f"/api/browser/vnc/{token}/vnc.html", client="192.168.1.20")[0], 403)
        self.assertEqual(raw_get("/api/browser", client="192.168.1.20")[0], 200)   # the state is not the window

    def test_log_out_the_pace_and_the_feed_only_from_your_devices(self):
        browser = route.sessions().browser
        for client in ("192.168.1.20", "172.20.0.9"):
            self.assertEqual(raw_get("/api/browser/reddit/logout", method="POST", client=client)[0], 403, client)
            self.assertEqual(raw_get("/api/browser/pace", method="PUT", client=client)[0], 403, client)
            self.assertEqual(raw_get("/api/browser/reddit/feed", method="PUT", client=client)[0], 403, client)
        self.assertNotIn(("logout", "reddit"), browser.calls)                  # the service was never asked
        self.assertEqual(raw_get("/api/browser/reddit/logout", method="POST", client="127.0.0.1")[0], 200)
        self.assertIn(("logout", "reddit"), browser.calls)

    def test_a_forwarded_address_counts_only_from_the_frontend(self):
        from insight_core.utils import client_address
        spoofed = {"X-Real-IP": "127.0.0.1", "X-Forwarded-For": "100.64.0.2"}
        self.assertEqual(raw_get("/api/browser/reddit/login/start", method="POST", client="192.168.1.20",
                                 headers=spoofed)[0], 403)                          # anyone's header is ignored
        with unittest.mock.patch.object(client_address, "proxy_addresses", lambda *a, **k: {"172.20.0.5"}):
            self.assertEqual(raw_get("/api/browser/reddit/login/start", method="POST", client="172.20.0.5",
                                     headers={"X-Real-IP": "100.80.1.2"})[0], 200)   # the frontend: its client
            self.assertEqual(raw_get("/api/browser/reddit/login/start", method="POST", client="172.20.0.5",
                                     headers={"X-Real-IP": "192.168.1.20"})[0], 403)
            self.assertEqual(raw_get("/api/browser/reddit/login/start", method="POST", client="172.20.0.5")[0], 403)

    def test_the_ranges_are_a_setting(self):
        from insight_core.utils.client_address import from_own_device
        self.assertTrue(from_own_device("192.168.1.20", {}, proxies=(), env={"INSIGHT_LOGIN_ALLOWED_NETS": "192.168.1.0/24"}))
        self.assertFalse(from_own_device("100.64.0.1", {}, proxies=(), env={"INSIGHT_LOGIN_ALLOWED_NETS": "192.168.1.0/24"}))
        self.assertTrue(from_own_device("::ffff:127.0.0.1", {}, proxies=(), env={}))


@requires_test_db
class AFreshStartAfterALogin(unittest.TestCase):
    """0293 follow-up: failures from before the session (Reddit's refused API) must not hold its sources back."""

    def setUp(self):
        self.url = db_url()
        self.now = datetime.now(timezone.utc)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM browser_sessions")
            cur.execute("DELETE FROM sources WHERE platform = 'reddit' OR handle_or_url LIKE 'https://feeds.example.org/%%'")
            ids = []
            for platform, handle, enabled in (("reddit", "r/examplesub", True), ("rss", "https://feeds.example.org/a", True),
                                              ("reddit", "r/offsub", False)):
                cur.execute("INSERT INTO sources (platform, handle_or_url, enabled) VALUES (%s, %s, %s) RETURNING id",
                            (platform, handle, enabled))
                ids.append(str(cur.fetchone()[0]))
                cur.execute("""INSERT INTO source_fetch_state (source_id, consecutive_failures, next_retry_at,
                                      last_outcome, last_error, last_success_at)
                               VALUES (%s, 11, %s, 'error', 'HTTP 403 while fetching oauth', %s)""",
                            (ids[-1], self.now + timedelta(days=4), self.now - timedelta(days=14)))
            conn.commit()
        self.sub, self.rss, self.off = ids
        self.addCleanup(self._clean)

    def _clean(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sources WHERE id = ANY(%s::uuid[])", ([self.sub, self.rss, self.off],))
            cur.execute("DELETE FROM browser_sessions")
            conn.commit()

    def _state(self, source_id):
        from insight_core.db.repo_fetch_state import FetchStateRepository
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            return FetchStateRepository().load(cur, [source_id])[source_id]

    def test_a_login_clears_the_sessions_sources_backoff_only(self):
        from insight_core.ingestion.kinds.reddit import REDDIT_PROFILE
        from insight_core.ingestion.schedule import Availability, cadence_stats, decide_fetch
        sessions = BrowserSessions(self.url, browser=FakeBrowser(statuses=[{"state": "logged_out", "logged_in": False}]))
        asyncio.run(sessions.check("reddit"))
        self.assertEqual(self._state(self.sub).consecutive_failures, 11)       # still logged out: nothing changes
        sessions = BrowserSessions(self.url, browser=FakeBrowser(statuses=[_status()]))
        asyncio.run(sessions.check("reddit"))
        state = self._state(self.sub)
        self.assertEqual((state.consecutive_failures, state.next_retry_at), (0, None))
        decision = decide_fetch(cadence_stats({"post_count": 40, "settings": {}}, state), REDDIT_PROFILE, self.now,
                                force=False, availability=Availability(ytdlp_enabled=True, telegram_credentials=True))
        self.assertTrue(decision.fetch, decision.detail)                        # due at the next tick
        self.assertEqual(self._state(self.rss).consecutive_failures, 11)        # another kind: untouched
        self.assertEqual(self._state(self.off).consecutive_failures, 11)        # switched off: untouched
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:            # a second check: no second clearing
            cur.execute("UPDATE source_fetch_state SET consecutive_failures = 1 WHERE source_id = %s", (self.sub,))
            conn.commit()
        asyncio.run(BrowserSessions(self.url, browser=FakeBrowser(statuses=[_status()])).check("reddit"))
        self.assertEqual(self._state(self.sub).consecutive_failures, 1)

    def test_a_pasted_link_says_what_the_site_showed(self):
        browser = FakeBrowser(statuses=[{"state": "logged_out", "logged_in": False}],
                              logins=[{"state": "ok", "logged_in": False, "title": "Reddit - link expired",
                                       "path": "/account/magic", "now_at": "www.reddit.com/account/magic"}])
        route.use(BrowserSessions(self.url, browser=browser))
        self.addCleanup(route.use, None)
        status, row = call("POST", "/api/browser/reddit/login/open",
                           body={"address": "https://www.reddit.com/account/magic?t=synthetic"})
        self.assertEqual(status, 200)
        self.assertEqual(row["opened"], {"title": "Reddit - link expired", "path": "/account/magic", "logged_in": False})
        self.assertFalse(row["logged_in"])


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@requires_test_db
class LoginWindowStream(unittest.TestCase):
    """The WebSocket proxy through a real server (uvicorn) to a stand-in websockify (a local echo)."""

    def setUp(self):
        import uvicorn
        import websockets

        import main
        self.url = db_url()
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM browser_sessions")
            conn.commit()
        self.upstream_port, self.app_port = _free_port(), _free_port()
        self.loop = asyncio.new_event_loop()
        self.seen_protocols = []

        async def echo(ws):
            self.seen_protocols.append(ws.subprotocol)
            async for message in ws:
                await ws.send(message)

        async def serve():
            self.upstream = await websockets.serve(echo, "127.0.0.1", self.upstream_port, subprotocols=["binary"])

        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        asyncio.run_coroutine_threadsafe(serve(), self.loop).result(5)
        browser = FakeBrowser()
        browser.vnc_url = lambda path: f"http://127.0.0.1:{self.upstream_port}/{path}"
        route.use(BrowserSessions(self.url, browser=browser))
        self.addCleanup(route.use, None)
        self.server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=self.app_port, lifespan="off",
                                                    log_level="warning", ws="websockets"))
        threading.Thread(target=self.server.run, daemon=True).start()
        deadline = time.monotonic() + 10
        while not self.server.started and time.monotonic() < deadline:
            time.sleep(0.05)

    def tearDown(self):
        self.server.should_exit = True
        self.loop.call_soon_threadsafe(self.upstream.close)
        time.sleep(0.3)
        self.loop.call_soon_threadsafe(self.loop.stop)

    def _connect(self, token: str):
        import websockets
        return websockets.connect(f"ws://127.0.0.1:{self.app_port}/api/browser/vnc/{token}/websockify",
                                  subprotocols=["binary"], open_timeout=5)

    def test_frames_pass_both_ways_only_with_the_token(self):
        import websockets

        call("POST", "/api/browser/reddit/login/start")
        token = BrowserSessionsRepository(self.url).get("reddit").login_token

        async def go():
            with self.assertRaises(Exception):
                async with self._connect("guess") as ws:
                    await ws.send(b"x")
                    await asyncio.wait_for(ws.recv(), 3)
            async with self._connect(token) as ws:
                self.assertEqual(ws.subprotocol, "binary")
                await ws.send(b"\x00RFB 003.008\n")
                self.assertEqual(await asyncio.wait_for(ws.recv(), 5), b"\x00RFB 003.008\n")
            return websockets

        asyncio.run(go())
        self.assertEqual(self.seen_protocols, ["binary"])

    def test_a_window_that_closes_ends_the_stream_quietly(self):
        import websockets
        call("POST", "/api/browser/reddit/login/start")
        token = BrowserSessionsRepository(self.url).get("reddit").login_token

        async def go():
            async with self._connect(token) as ws:
                await ws.send(b"hello")
                self.assertEqual(await asyncio.wait_for(ws.recv(), 5), b"hello")
                self.loop.call_soon_threadsafe(self.upstream.close)        # the service closes its window
                with self.assertRaises(websockets.ConnectionClosed):
                    await asyncio.wait_for(ws.recv(), 5)

        with self.assertNoLogs(level="ERROR"):
            asyncio.run(go())
            time.sleep(0.5)

    def test_the_stream_refuses_a_device_outside_the_ranges(self):
        call("POST", "/api/browser/reddit/login/start")
        token = BrowserSessionsRepository(self.url).get("reddit").login_token

        async def go():
            with unittest.mock.patch.dict(os.environ, {"INSIGHT_LOGIN_ALLOWED_NETS": "100.64.0.0/10"}):
                with self.assertRaises(Exception):
                    async with self._connect(token) as ws:
                        await ws.send(b"x")
                        await asyncio.wait_for(ws.recv(), 3)

        asyncio.run(go())
        self.assertEqual(self.seen_protocols, [])   # the stand-in websockify was never dialled


if __name__ == "__main__":
    unittest.main()
