"""Settings for the browser sessions (0293 slice 3): the routes through the app, a fake browser service (FakeBrowser),
the real store. The login window's proxy: files and the WebSocket only with an open window's token. Synthetic only.
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone

import psycopg

from insight_core.db.repo_browser_sessions import BrowserSessionsRepository
from insight_core.routers import browser_sessions as route
from insight_core.services.browser_sessions import PACE_KEY, BrowserSessions
from insight_core.tests._db import db_url, requires_test_db
from insight_core.tests._kind_fakes import FakeBrowser
from insight_core.tests.test_markx_api import call


def raw_get(path: str):
    """(status, body bytes) of a GET through the app (a file, not JSON)."""
    import main

    async def go():
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"",
                 "headers": [(b"host", b"test")], "client": ("127.0.0.1", 1), "server": ("test", 80)}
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


if __name__ == "__main__":
    unittest.main()
