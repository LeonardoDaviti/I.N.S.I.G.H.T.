"""The browser service against a local test web site (0293, seam 2). Run from the repository root:

    python3 -m unittest browser.tests.test_service -v      (BROWSER_TEST_IMAGE: an image built already)

Everything runs in throwaway containers on a Docker network with no way out (`--internal`): the test site serves
synthetic pages only and no request reaches a real website. Removed at the end, volumes too.

Covered: pace (actions >= 3 s apart, the day's budget, the first 429 stops and the pause holds, through all three
restarts), challenges, the public-address rule, Lightpanda renders, the Reddit listing extractor on a page built from the shared records fixture
(the INSIGHT tests replay the same records), stop at the first known post, logged out, the login cookie through all
three restarts (new container, stop+start, kill+start), memory (idle, 100 renders x 3) and isolation.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "backend" / "insight_core" / "tests" / "fixtures" / "reddit" / "listing_records.json"
HOME = FIXTURE.with_name("home_records.json")
TESTWEB = Path(__file__).resolve().parent / "testweb"
TAG = f"bst{os.getpid()}"
NET = f"{TAG}-net"
WEB = f"{TAG}-web"
IMAGE = os.getenv("BROWSER_TEST_IMAGE", f"insight-browser:test-{TAG}")
SITE_ENV = ["-e", "BROWSER_ALLOW_HOSTS=testweb,limitweb,wallweb,budgetweb,memweb",
            "-e", "BROWSER_SITE_REDDIT_HOSTS=testweb",
            "-e", "BROWSER_SITE_REDDIT_WHOAMI=http://testweb:8000/api/me.json",
            "-e", "BROWSER_SITE_REDDIT_LOGIN=http://testweb:8000/login/",
            "-e", "BROWSER_SITE_REDDIT_SUBSCRIPTIONS=http://testweb:8000/subreddits/mine/"]
MB = 1024 * 1024


def sh(*args: str, check: bool = True, timeout: int = 900) -> str:
    done = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)
    if check and done.returncode != 0:
        raise AssertionError(f"{' '.join(args[:6])}: {done.stderr.strip()[:800]}")
    return done.stdout.strip()


def start_service(name: str, *env: str, fresh_volumes: bool = True) -> None:
    if fresh_volumes:
        sh("docker", "volume", "create", f"{name}-profiles")
        sh("docker", "volume", "create", f"{name}-state")
    sh("docker", "run", "-d", "--name", name, "--network", NET, "--memory", "1536m", "--shm-size", "256m",
       "-v", f"{name}-profiles:/profiles", "-v", f"{name}-state:/state", *SITE_ENV, *env, IMAGE)
    wait_up(name)


def wait_up(name: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if subprocess.run(["docker", "exec", WEB, "python3", "/web/client.py", name, "GET", "/health"],
                          capture_output=True).returncode == 0:
            return
        time.sleep(0.3)
    raise AssertionError(f"{name} did not start: {sh('docker', 'logs', name, check=False)}")


def call(service: str, method: str, path: str, body: dict | None = None) -> dict:
    args = ["docker", "exec", WEB, "python3", "/web/client.py", service, method, path]
    if body is not None:
        args.append(json.dumps(body))
    return json.loads(sh(*args))


def hits() -> dict:
    return json.loads(sh("docker", "exec", WEB, "python3", "-c",
                         "import urllib.request;print(urllib.request.urlopen('http://testweb:8000/hits').read().decode())"))


def cgroup(name: str, what: str) -> int:
    return int(sh("docker", "exec", name, "cat", f"/sys/fs/cgroup/{what}"))


def remove(*names: str) -> None:
    for name in names:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "volume", "rm", "-f", f"{name}-profiles", f"{name}-state"], capture_output=True)


SVC = f"{TAG}-svc"          # the main service (pace at 3-5 s; the window off: WINDOW tests it)
SVC_ENV = ("-e", "BROWSER_WINDOW_ACTIONS=100000", "-e", "BROWSER_SPREAD=0")   # the hour's share: test_pace_hours
FAST = f"{TAG}-fast"        # pace off, for the memory runs
BUDGET = f"{TAG}-budget"    # a budget of 3 actions a day; no login
WINDOW = f"{TAG}-window"    # a window of 2 actions in 10 minutes (the default is 24)


def setUpModule() -> None:
    if "BROWSER_TEST_IMAGE" not in os.environ:
        sh("docker", "build", "-q", "-t", IMAGE, str(ROOT / "browser"), timeout=1800)
    sh("docker", "network", "create", "--internal", NET)
    sh("docker", "run", "-d", "--name", WEB, "--network", NET,
       *[a for alias in ("testweb", "limitweb", "wallweb", "budgetweb", "memweb") for a in ("--network-alias", alias)],
       "-v", f"{TESTWEB}:/web:ro", "-v", f"{FIXTURE}:/fixtures/listing_records.json:ro", "-v", f"{HOME}:/fixtures/home_records.json:ro",
       "python:3.12-slim", "python3", "/web/server.py")
    start_service(SVC, *SVC_ENV)
    start_service(FAST, "-e", "BROWSER_GAP_MIN_S=0", "-e", "BROWSER_GAP_MAX_S=0", "-e", "BROWSER_DAILY_ACTIONS=100000",
                  "-e", "BROWSER_WINDOW_ACTIONS=100000")
    start_service(BUDGET, "-e", "BROWSER_DAILY_ACTIONS=3", "-e", "BROWSER_SPREAD=0")
    start_service(WINDOW, "-e", "BROWSER_WINDOW_ACTIONS=2")


def tearDownModule() -> None:
    remove(SVC, FAST, BUDGET, WINDOW, WEB)
    subprocess.run(["docker", "network", "rm", NET], capture_output=True)
    if "BROWSER_TEST_IMAGE" not in os.environ:
        subprocess.run(["docker", "rmi", IMAGE], capture_output=True)


class A_Resources(unittest.TestCase):
    def test_idle_service_is_small(self):
        current = cgroup(BUDGET, "memory.current")
        print(f"\n  idle memory: {current / MB:.1f} MB")
        self.assertLess(current, 60 * MB)
        procs = sh("docker", "exec", BUDGET, "ps", "-eo", "comm")
        self.assertNotIn("chrom", procs)
        self.assertNotIn("Xvfb", procs)

    def test_100_renders_three_times_under_400_mb_without_growth(self):
        peaks, after = [], []
        for run in range(3):
            out = sh("docker", "exec", WEB, "python3", "/web/client.py", FAST, "POST", "/render",
                     json.dumps({"url": f"http://memweb:8000/article/script"}), "100")
            states = [json.loads(line)["state"] for line in out.splitlines()]
            self.assertEqual(states.count("ok"), 100, states[:5])
            peaks.append(cgroup(FAST, "memory.peak"))
            after.append(cgroup(FAST, "memory.current"))
        print(f"\n  100 renders x3: peak {[round(p / MB) for p in peaks]} MB, after {[round(a / MB) for a in after]} MB")
        self.assertLess(max(peaks), 400 * MB)
        self.assertLess(after[2] - after[0], 20 * MB)   # no growth from run to run


class B_Pace(unittest.TestCase):
    def test_actions_are_three_seconds_apart(self):
        for _ in range(3):
            self.assertEqual(call(SVC, "POST", "/render", {"url": "http://testweb:8000/article/plain"})["state"], "ok")
        times = call(SVC, "GET", "/stats")["recent_actions"]["testweb"]
        gaps = [b - a for a, b in zip(times, times[1:])]
        print(f"\n  gaps between actions: {[round(g, 2) for g in gaps]}")
        self.assertTrue(gaps and min(gaps) >= 3.0, gaps)

    def test_a_429_stops_and_the_pause_holds(self):
        first = call(SVC, "POST", "/render", {"url": "http://limitweb:8000/limit"})
        self.assertEqual((first["state"], first["reason"]), ("limited", "429"))
        self.assertGreaterEqual(first["until"] - time.time(), 3500)
        before = hits().get("/article/plain", 0)
        again = call(SVC, "POST", "/render", {"url": "http://limitweb:8000/article/plain"})
        self.assertEqual((again["state"], again["actions"], again["requests"]), ("limited", 0, 0))
        self.assertEqual(hits().get("/article/plain", 0), before)   # the site was not asked

    def test_the_days_budget_is_never_exceeded(self):
        states = [call(BUDGET, "POST", "/render", {"url": "http://budgetweb:8000/article/plain"})["state"]
                  for _ in range(4)]
        self.assertEqual(states, ["ok", "ok", "ok", "limited"])
        last = call(BUDGET, "POST", "/render", {"url": "http://budgetweb:8000/article/plain"})
        self.assertEqual((last["reason"], last["actions"]), ("budget", 0))
        self.assertEqual(call(BUDGET, "GET", "/stats")["sites"]["budgetweb"]["actions_today"], 3)

    def test_a_full_window_waits_and_is_no_pause(self):
        states = [call(WINDOW, "POST", "/render", {"url": "http://budgetweb:8000/article/plain"})
                  for _ in range(3)]
        self.assertEqual([s["state"] for s in states], ["ok", "ok", "limited"])
        self.assertEqual((states[2]["reason"], states[2]["actions"]), ("window", 0))
        self.assertGreater(states[2]["until"] - time.time(), 500)          # the first action leaves in ~10 min
        site = call(WINDOW, "GET", "/stats")["sites"]["budgetweb"]
        self.assertEqual((site["actions_today"], site["paused_until"]), (2, None))
        self.assertEqual(call(WINDOW, "GET", "/stats")["today"]["limited"], 0)
        # 0303: a render counts in the hour's share and is never gated by it; 300 a day is 12 or 13 an hour
        self.assertEqual((site["hour"]["actions"], site["hour"]["allowance"]), (2, 12 + time.gmtime().tm_hour % 2))

    def test_a_challenge_is_told_and_pauses_the_site(self):
        got = call(SVC, "POST", "/render", {"url": "http://wallweb:8000/wall"})
        self.assertEqual((got["state"], got["challenged"], got["status"]), ("challenged", True, 403))
        self.assertEqual(call(SVC, "POST", "/render", {"url": "http://wallweb:8000/article/plain"})["state"], "limited")


class C_Render(unittest.TestCase):
    def test_a_script_built_article_is_rendered(self):
        got = call(SVC, "POST", "/render", {"url": "http://testweb:8000/article/script"})
        self.assertEqual((got["state"], got["status"], got["challenged"]), ("ok", 200, False))
        self.assertIn("Sentence 59 of a long article", got["html"])
        self.assertGreaterEqual(got["requests"], 1)
        self.assertEqual(got["actions"], 1)

    def test_a_normal_page_loading_the_challenge_script_is_no_challenge(self):
        got = call(SVC, "POST", "/render", {"url": "http://testweb:8000/article/cf"})
        self.assertEqual((got["state"], got["challenged"], got["marker"]), ("ok", False, None))
        self.assertEqual(call(SVC, "POST", "/render", {"url": "http://testweb:8000/article/plain"})["state"], "ok")

    def test_an_error_answer_names_the_exception_and_logs_its_traceback(self):
        out = sh("docker", "exec", WEB, "python3", "-c",
                 "import json, urllib.request, urllib.error\n"
                 f"r = urllib.request.Request('http://{SVC}:8790/session/listing', method='POST', "
                 "data=json.dumps({'site': 'reddit', 'url': 'http://testweb:8000/r/examplesub/new/', "
                 "'max_scrolls': 'many'}).encode(), headers={'Content-Type': 'application/json'})\n"
                 "try:\n    urllib.request.urlopen(r)\nexcept urllib.error.HTTPError as e:\n"
                 "    print(e.code, e.read().decode())")
        status, _, body = out.partition(" ")
        self.assertEqual(status, "500")
        self.assertTrue(json.loads(body)["error"].startswith("ValueError: invalid literal for int()"), body)
        self.assertIn("Traceback", subprocess.run(["docker", "logs", SVC], capture_output=True, text=True).stderr)

    def test_private_and_unlisted_addresses_are_refused_before_the_browser(self):
        for url in ("http://127.0.0.1:8000/", "http://169.254.169.254/latest/", f"http://{WEB}:8000/article/plain",
                    "file:///etc/passwd"):
            got = call(SVC, "POST", "/render", {"url": url})
            self.assertEqual((got["state"], got["actions"]), ("refused", 0), url)


class D_Restarts(unittest.TestCase):
    def test_a_pause_survives_every_kind_of_restart(self):
        self.assertEqual(call(SVC, "POST", "/render", {"url": "http://limitweb:8000/limit"})["state"], "limited")
        for how in ("new container", "stop+start", "kill+start"):
            if how == "new container":
                sh("docker", "rm", "-f", SVC)
                start_service(SVC, *SVC_ENV, fresh_volumes=False)
            else:
                sh("docker", "stop" if how == "stop+start" else "kill", SVC)
                sh("docker", "start", SVC)
                wait_up(SVC)
            got = call(SVC, "POST", "/render", {"url": "http://limitweb:8000/article/plain"})
            self.assertEqual((got["state"], got["reason"]), ("limited", "429"), how)
            self.assertEqual(call(SVC, "POST", "/render", {"url": "http://testweb:8000/article/plain"})["state"], "ok",
                             how)


class D_Session(unittest.TestCase):
    """The Reddit session on the test site: log in by a 'magic link', read a listing, survive restarts."""

    @classmethod
    def setUpClass(cls):
        got = call(SVC, "POST", "/session/login_open", {"site": "reddit", "address": "http://testweb:8000/set-login"})
        assert got["logged_in"], got

    def _records(self) -> list:
        return json.loads(FIXTURE.read_text(encoding="utf-8"))["records"]

    def test_1_status_says_who(self):
        got = call(SVC, "POST", "/session/status", {"site": "reddit"})
        self.assertEqual((got["state"], got["logged_in"], got["as"]), ("ok", True, "test_reader"))
        self.assertGreater(got["cookie_days_left"], 180)

    def test_2_listing_gives_the_fixture_records_and_scrolls_paced(self):
        # like Reddit: the next batch only every 3rd scroll, 2 s late
        got = call(SVC, "POST", "/session/listing", {"site": "reddit",
                                                     "url": "http://testweb:8000/r/examplesub/new/?every=3",
                                                     "known_ids": [], "max_scrolls": 8})
        self.assertEqual(got["state"], "ok", got.get("error"))
        self.assertEqual(got["scrolls"], 8)   # batches at scrolls 3 and 6; 7 and 8 empty: max_scrolls ends it
        expected = self._records()
        self.assertEqual([r["id"] for r in got["records"]], [r["id"] for r in expected])
        for mine, want in zip(got["records"], expected):
            for key in ("subreddit", "title", "author", "score", "comments", "created", "type", "domain", "link",
                        "permalink", "nsfw", "flair", "promoted", "media"):
                self.assertEqual(mine[key], want[key], (want["id"], key))
            self.assertEqual((mine["body_html"] or "").strip(), (want["body_html"] or "").strip(), want["id"])
            self.assertEqual(" ".join((mine["body_text"] or "").split()[:10]),
                             " ".join((want["body_text"] or "").split()[:10]), want["id"])
        self.assertFalse(got["stopped_at_known"])
        self.assertEqual(got["actions"], 1 + got["scrolls"])
        self.assertGreater(got["requests"], 0)
        times = call(SVC, "GET", "/stats")["recent_actions"]["reddit"]
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertTrue(min(gaps) >= 3.0, gaps)
        print(f"\n  listing: {len(got['records'])} records, {got['scrolls']} scrolls, {got['requests']} requests; "
              f"container peak so far {cgroup(SVC, 'memory.peak') / MB:.0f} MB")
        procs = sh("docker", "exec", SVC, "ps", "-eo", "comm")
        self.assertNotIn("chrom", procs)   # closed after the call
        self.assertNotIn("Xvfb", procs)

    def test_3_stops_at_the_first_known_post(self):
        got = call(SVC, "POST", "/session/listing", {"site": "reddit", "url": "http://testweb:8000/r/examplesub/new/",
                                                     "known_ids": ["t3_ex5"], "max_scrolls": 8})
        self.assertEqual((got["state"], got["stopped_at_known"], got["scrolls"]), ("ok", True, 0))
        self.assertEqual([r["id"] for r in got["records"]], ["t3_ex7", "t3_ex6", "t3_ex5"])

    def test_3b_a_known_post_in_a_late_batch_stops_the_scrolling(self):
        got = call(SVC, "POST", "/session/listing", {"site": "reddit",
                                                     "url": "http://testweb:8000/r/examplesub/new/?every=3",
                                                     "known_ids": ["t3_ex3"], "max_scrolls": 8})
        self.assertEqual((got["state"], got["stopped_at_known"], got["scrolls"]), ("ok", True, 3))
        self.assertEqual([r["id"] for r in got["records"]], ["t3_ex7", "t3_ex6", "t3_ex5", "t3_ex4", "t3_ex3"])

    def test_3c_the_end_of_a_listing_is_four_empty_scrolls_in_a_row(self):
        got = call(SVC, "POST", "/session/listing", {"site": "reddit", "url": "http://testweb:8000/r/examplesub/new/",
                                                     "known_ids": [], "max_scrolls": 12})
        self.assertEqual((got["state"], len(got["records"]), got["stopped_at_known"]), ("ok", 7, False))
        self.assertEqual(got["scrolls"], 2 + 4)   # two batches, then 4 empty scrolls; not 3 (the first empty one)
        self.assertEqual(got["actions"], 1 + got["scrolls"])

    def test_4_a_session_never_goes_to_another_host(self):
        got = call(SVC, "POST", "/session/listing", {"site": "reddit", "url": "http://limitweb:8000/r/examplesub/new/",
                                                     "known_ids": [], "max_scrolls": 1})
        self.assertEqual((got["state"], got["actions"]), ("refused", 0))

    def test_5_logged_out_stops_after_one_call(self):
        got = call(BUDGET, "POST", "/session/listing", {"site": "reddit", "url": "http://testweb:8000/r/examplesub/new/",
                                                        "known_ids": [], "max_scrolls": 3})
        self.assertEqual((got["state"], got["requests"], got["actions"], got["records"]), ("logged_out", 0, 0, []))

    def _logged_in(self) -> None:
        got = call(SVC, "POST", "/session/status", {"site": "reddit"})
        self.assertEqual((got["state"], got["logged_in"], got["as"]), ("ok", True, "test_reader"), got)

    def _mid_call(self) -> threading.Thread:
        """A listing in flight (Chromium and the display running) while the container is stopped or killed."""
        thread = threading.Thread(target=lambda: subprocess.run(
            ["docker", "exec", WEB, "python3", "/web/client.py", SVC, "POST", "/session/listing",
             json.dumps({"site": "reddit", "url": "http://testweb:8000/r/examplesub/new/", "max_scrolls": 8})],
            capture_output=True))
        thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and "Xvfb" not in sh("docker", "exec", SVC, "ps", "-eo", "comm", check=False):
            time.sleep(0.2)
        time.sleep(2)
        return thread

    def test_6_restarts_keep_the_login(self):
        # a new container on the same volumes
        thread = self._mid_call()
        sh("docker", "rm", "-f", SVC)
        thread.join()
        start_service(SVC, *SVC_ENV, fresh_volumes=False)
        self._logged_in()
        # the same container stopped and started (the display's lock stays in its filesystem)
        thread = self._mid_call()
        sh("docker", "stop", "-t", "2", SVC)
        thread.join()
        sh("docker", "start", SVC)
        wait_up(SVC)
        self._logged_in()
        # the same container killed and started (Chromium's profile lock stays on the volume)
        thread = self._mid_call()
        sh("docker", "kill", SVC)
        thread.join()
        left = sh("docker", "run", "--rm", "--network", "none", "-v", f"{SVC}-profiles:/p", "python:3.12-slim",
                  "ls", "-a", "/p/reddit")
        self.assertIn("SingletonLock", left)   # what broke the lab's restart: cleared at the start
        sh("docker", "start", SVC)
        wait_up(SVC)
        self._logged_in()
        print("\n  login kept: new container, stop+start, kill+start")


class D_SessionThread(unittest.TestCase):
    """A thread read (slice 4) on the logged-in session, before D_Settings logs it out."""
    URL = "http://testweb:8000/r/examplesub/comments/ex6/thread/"

    def test_1_every_loader_biggest_first_never_a_permalink(self):
        before = sum(v for k, v in hits().items() if k.startswith("/trap/"))
        got = call(SVC, "POST", "/session/thread", {"site": "reddit", "url": self.URL, "max_clicks": 20, "cap": 200,
                                                    "top_level": 60})
        self.assertEqual(got["state"], "ok", got.get("error"))
        ids = [c["id"] for c in got["comments"]]
        self.assertEqual(len(ids), 19)
        self.assertEqual(len(set(ids)), 19)
        self.assertEqual(sum(1 for c in got["comments"] if c["depth"] == 0), 8)
        self.assertEqual(got["clicks"], 4)
        self.assertEqual(got["actions"], 1 + got["clicks"])
        self.assertEqual((got["post"]["score"], got["post"]["comments"]), ("97", "30"))
        reply = next(c for c in got["comments"] if c["id"] == "t1_c2r1")
        self.assertEqual((reply["parent"], reply["author"], reply["depth"]), ("t1_c2", "reader_c2r1", 1))
        self.assertIn("A reply 1 under the second.", reply["text"])
        self.assertEqual(reply["links"], ["https://docs.example.org/c2r1"])
        self.assertEqual(sum(v for k, v in hits().items() if k.startswith("/trap/")), before)   # no permalink opened
        times = call(SVC, "GET", "/stats")["recent_actions"]["reddit"][-got["actions"]:]
        self.assertTrue(min(b - a for a, b in zip(times, times[1:])) >= 3.0)

    def test_2_the_cap_stops_the_clicks(self):
        got = call(SVC, "POST", "/session/thread", {"site": "reddit", "url": self.URL, "max_clicks": 20, "cap": 10,
                                                    "top_level": 60})
        self.assertEqual((got["state"], got["clicks"], len(got["comments"])), ("ok", 2, 14))   # bottom, then 5
        got = call(SVC, "POST", "/session/thread", {"site": "reddit", "url": self.URL, "max_clicks": 2, "cap": 200,
                                                    "top_level": 60})
        self.assertEqual((got["state"], got["clicks"]), ("ok", 2))

    def test_4_the_home_feed_in_its_rank_order(self):
        got = call(SVC, "POST", "/session/listing", {"site": "reddit", "url": "http://testweb:8000/", "known_ids": [],
                                                     "max_scrolls": 6})
        want = json.loads(HOME.read_text())["records"]
        self.assertEqual([r["id"] for r in got["records"]], [r["id"] for r in want])
        self.assertEqual([r["subreddit"] for r in got["records"]], [r["subreddit"] for r in want])

    def test_5_the_subscriptions_page_by_page(self):
        got = call(SVC, "POST", "/session/subscriptions", {"site": "reddit"})
        self.assertEqual((got["state"], got["names"], got["pages"], got["actions"]),
                         ("ok", ["examplesub", "othersub", "fourthsub"], 2, 2))

    def test_6_a_session_page_never_reaches_a_private_address(self):
        before = hits()
        got = call(SVC, "POST", "/session/login_open", {"site": "reddit", "address": f"http://testweb:8000/probe/?host={WEB}"})
        self.assertEqual((got["state"], got["title"], got["path"]), ("ok", "Probe", "/probe/"))   # what the site showed
        after = hits()
        self.assertGreater(after.get("/allowed-hit.png", 0), before.get("/allowed-hit.png", 0))   # its own site loads
        for path in ("/private-hit.png", "/private-fetch"):
            self.assertEqual(after.get(path, 0), before.get(path, 0), path)                     # never asked

    def test_2b_top_level_first_then_replies_until_the_cap(self):
        got = call(SVC, "POST", "/session/thread", {"site": "reddit",
                                                    "url": "http://testweb:8000/r/examplesub/comments/ex7/wide/",
                                                    "max_clicks": 20, "cap": 40, "top_level": 12})
        self.assertEqual(got["state"], "ok", got.get("error"))
        clicks = json.loads(sh("docker", "exec", WEB, "python3", "-c",
                               "import urllib.request;print(urllib.request.urlopen('http://testweb:8000/clicks').read().decode())"))
        self.assertEqual(clicks, ["bottom", "bottom", "replies", "replies", "replies"])   # 4 -> 8 -> 12 top-level first
        self.assertEqual(sum(1 for c in got["comments"] if c["depth"] == 0), 12)
        self.assertEqual((got["clicks"], len(got["comments"])), (5, 42))   # 12 + 10 + 10 + 10: the cap stops the clicks

    def test_3_a_thread_elsewhere_is_refused(self):
        got = call(SVC, "POST", "/session/thread", {"site": "reddit", "url": "http://limitweb:8000/r/x/comments/y/",
                                                    "max_clicks": 2})
        self.assertEqual((got["state"], got["actions"]), ("refused", 0))


class D_Settings(unittest.TestCase):
    """The settings page's calls (slice 3), after the session tests: pace, the login window, log out."""

    def _vnc_up(self) -> bool:
        return subprocess.run(["docker", "exec", WEB, "python3", "-c",
                               f"import urllib.request; urllib.request.urlopen('http://{SVC}:6080/vnc.html', timeout=3)"],
                              capture_output=True).returncode == 0

    def test_1_the_pace_is_bounded_and_kept_through_a_restart(self):
        got = call(SVC, "POST", "/pace", {"gap_min": 1, "gap_max": 4, "budget": 99999})
        self.assertEqual((got["gap_min"], got["gap_max"], got["budget"]), (3.0, 4.0, 2000))
        sh("docker", "restart", "-t", "2", SVC)
        wait_up(SVC)
        got = call(SVC, "GET", "/pace")
        self.assertEqual((got["gap_min"], got["gap_max"], got["budget"]), (3.0, 4.0, 2000))

    def test_2_the_login_window_is_open_only_while_logging_in(self):
        self.assertFalse(self._vnc_up())
        got = call(SVC, "POST", "/session/login_start", {"site": "reddit"})
        self.assertEqual((got["state"], got["vnc_port"]), ("ok", 6080))
        deadline = time.monotonic() + 10
        while not self._vnc_up() and time.monotonic() < deadline:
            time.sleep(0.3)
        self.assertTrue(self._vnc_up())
        self.assertTrue(call(SVC, "GET", "/stats")["login_open"])
        # while the owner logs in, the reading calls never touch the window: "busy", no action (INSIGHT skips them)
        listing = {"site": "reddit", "url": "http://testweb:8000/r/examplesub/new/", "known_ids": [], "max_scrolls": 1}
        for path, body in (("/session/listing", listing), ("/session/subscriptions", {"site": "reddit"}),
                           ("/session/thread", {"site": "reddit", "url": D_SessionThread.URL})):
            got = call(SVC, "POST", path, body)
            self.assertEqual((got["state"], got["reason"], got["actions"]), ("busy", "login open", 0), path)
        self.assertTrue(call(SVC, "POST", "/session/status", {"site": "reddit"})["logged_in"])   # harmless: allowed
        call(SVC, "POST", "/session/login_end", {"site": "reddit"})
        self.assertEqual(call(SVC, "POST", "/session/listing", listing)["state"], "ok")
        time.sleep(1)
        self.assertFalse(self._vnc_up())
        self.assertNotIn("chrom", sh("docker", "exec", SVC, "ps", "-eo", "comm"))

    def test_3_log_out_clears_the_login(self):
        self.assertTrue(call(SVC, "POST", "/session/status", {"site": "reddit"})["logged_in"])
        self.assertEqual(call(SVC, "POST", "/session/logout", {"site": "reddit"})["state"], "ok")
        got = call(SVC, "POST", "/session/status", {"site": "reddit"})
        self.assertEqual((got["state"], got["logged_in"]), ("logged_out", False))


class E_Isolation(unittest.TestCase):
    def test_the_running_container(self):
        info = json.loads(sh("docker", "inspect", BUDGET))[0]
        self.assertNotEqual(sh("docker", "exec", BUDGET, "id", "-u"), "0")
        self.assertFalse(info["HostConfig"].get("PortBindings"))
        self.assertFalse(any("docker.sock" in (m.get("Source") or "") for m in info["Mounts"]))
        env = " ".join(info["Config"]["Env"]).lower()
        for word in ("database_url", "postgres", "db_password"):
            self.assertNotIn(word, env)

    def test_the_compose_service(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, ".env").write_text("")
            config = json.loads(sh("docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "--project-directory",
                                   folder, "--profile", "browser", "config", "--format", "json"))
            plain = json.loads(sh("docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "--project-directory",
                                  folder, "config", "--format", "json"))
        browser = config["services"]["browser"]
        self.assertNotIn("browser", plain["services"])   # off unless the profile is asked for
        self.assertFalse(browser.get("ports"))
        self.assertFalse(any("docker.sock" in str(v.get("source")) for v in browser.get("volumes", [])))
        self.assertEqual(browser["user"], "pwuser")
        self.assertEqual(list(browser["networks"]), ["insight-browser"])
        self.assertNotIn("insight-browser", config["services"]["postgres"]["networks"])
        self.assertLessEqual(int(browser["mem_limit"]), 1536 * MB)
        self.assertFalse(any(k.startswith(("DATABASE", "DB_", "POSTGRES")) for k in browser.get("environment", {})))
        self.assertFalse(browser.get("env_file"))


if __name__ == "__main__":
    unittest.main()
