"""The browser service against a local test web site (0293, seam 2). Run from the repository root:

    python3 -m unittest browser.tests.test_service -v      (BROWSER_TEST_IMAGE: an image built already)

Everything runs in throwaway containers on a Docker network with no way out (`--internal`): the test site serves
synthetic pages only and no request reaches a real website. Removed at the end, volumes too.

Covered: pace (actions >= 3 s apart, the day's budget, the first 429 stops and the pause holds, across all three
restarts: new container, stop+start, kill+start), challenges, the public-address rule, Lightpanda renders, memory
(idle, 100 renders x 3) and isolation.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTWEB = Path(__file__).resolve().parent / "testweb"
TAG = f"bst{os.getpid()}"
NET = f"{TAG}-net"
WEB = f"{TAG}-web"
IMAGE = os.getenv("BROWSER_TEST_IMAGE", f"insight-browser:test-{TAG}")
SITE_ENV = ["-e", "BROWSER_ALLOW_HOSTS=testweb,limitweb,wallweb,budgetweb,memweb"]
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


SVC = f"{TAG}-svc"          # the main service (pace at 3-5 s)
FAST = f"{TAG}-fast"        # pace off, for the memory runs
BUDGET = f"{TAG}-budget"    # a budget of 3 actions a day


def setUpModule() -> None:
    if "BROWSER_TEST_IMAGE" not in os.environ:
        sh("docker", "build", "-q", "-t", IMAGE, str(ROOT / "browser"), timeout=1800)
    sh("docker", "network", "create", "--internal", NET)
    sh("docker", "run", "-d", "--name", WEB, "--network", NET,
       *[a for alias in ("testweb", "limitweb", "wallweb", "budgetweb", "memweb") for a in ("--network-alias", alias)],
       "-v", f"{TESTWEB}:/web:ro",
       "python:3.12-slim", "python3", "/web/server.py")
    start_service(SVC)
    start_service(FAST, "-e", "BROWSER_GAP_MIN_S=0", "-e", "BROWSER_GAP_MAX_S=0", "-e", "BROWSER_DAILY_ACTIONS=100000")
    start_service(BUDGET, "-e", "BROWSER_DAILY_ACTIONS=3")


def tearDownModule() -> None:
    remove(SVC, FAST, BUDGET, WEB)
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
                start_service(SVC, fresh_volumes=False)
            else:
                sh("docker", "stop" if how == "stop+start" else "kill", SVC)
                sh("docker", "start", SVC)
                wait_up(SVC)
            got = call(SVC, "POST", "/render", {"url": "http://limitweb:8000/article/plain"})
            self.assertEqual((got["state"], got["reason"]), ("limited", "429"), how)
            self.assertEqual(call(SVC, "POST", "/render", {"url": "http://testweb:8000/article/plain"})["state"], "ok",
                             how)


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
