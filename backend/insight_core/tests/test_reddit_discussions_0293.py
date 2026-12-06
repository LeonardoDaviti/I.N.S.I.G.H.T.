"""Reddit discussions through the owner's browser session (0293 slice 4): Reddit is a discussion host whose read is
the browser service's thread call (a fake: tests/_kind_fakes.FakeBrowser). A News post's thread is planned, read once
through the call, capped at 200 comments / 60 top-level, stored and asked; the post's points refresh (a sighting
"thread"); the News row's count says Reddit. Synthetic threads only; nothing reaches any real site.
"""
from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from insight_core.ingestion import discussions as D
from insight_core.ingestion.browser import BrowserLimited
from insight_core.ingestion.gates import HostLimiter
from insight_core.markx import discussions as MD, repo
from insight_core.tests._db import db_url, insert_scratch_source
from insight_core.tests._kind_fakes import FakeBrowser
from insight_core.tests.test_markx_api import _Api, call

POST_URL = "https://reddit.com/r/examplesub/comments/ex6/how_we_run_the_example_model_a/"
THREAD_URL = "https://www.reddit.com/r/examplesub/comments/ex6/"
ON = {"INSIGHT_BROWSER_URL": "http://browser:8790"}


def thread_answer(n_top=4, replies=2, *, score="97", comments="30") -> dict:
    """The service's thread answer: n_top top-level comments, each with `replies` replies, the first reply with one
    of its own; page order."""
    out = []
    for i in range(n_top):
        top = f"c{i}"
        out.append({"id": f"t1_{top}", "parent": "t3_ex6", "author": f"reader_{i}", "score": str(50 - i), "depth": 0,
                    "created": "2026-11-29T16:00:00.000000+0000", "text": f"Top comment {i} says the runtime is fast.",
                    "html": f"<p>Top comment {i} says the runtime is fast. <a href=\"https://docs.example.org/{i}\">"
                            "docs</a></p>", "links": [f"https://docs.example.org/{i}"]})
        for j in range(replies):
            out.append({"id": f"t1_{top}r{j}", "parent": f"t1_{top}", "author": f"replier_{i}_{j}", "score": "3",
                        "depth": 1, "created": "2026-11-29T16:10:00.000000+0000", "text": f"A reply {j} to {i}.",
                        "html": f"<p>A reply {j} to {i}.</p>", "links": []})
            if j == 0:
                out.append({"id": f"t1_{top}r{j}x", "parent": f"t1_{top}r{j}", "author": "deep", "score": "1",
                            "depth": 2, "created": "2026-11-29T16:20:00.000000+0000", "text": "Deeper.",
                            "html": "<p>Deeper.</p>", "links": []})
    return {"state": "ok", "post": {"id": "t3_ex6", "score": score, "comments": comments,
                                    "created": "2026-11-29T15:42:35.469000+0000"},
            "comments": out, "clicks": 3, "actions": 4, "requests": 12}


class Threads(unittest.TestCase):
    def test_a_reddit_post_is_a_thread_only_with_the_browser(self):
        with mock.patch.dict(os.environ, ON):
            t = D.post_thread(POST_URL, {})
            self.assertEqual((t.host, t.id, t.url, t.name), ("reddit", "ex6", THREAD_URL, "Reddit"))
            self.assertIsNone(D.thread_of("https://reddit.com/r/examplesub/new/"))
            self.assertEqual(D.comment_url(t, "c1"), THREAD_URL + "comment/c1/")
        with mock.patch.dict(os.environ, {"INSIGHT_BROWSER_URL": ""}):
            self.assertIsNone(D.post_thread(POST_URL, {}))

    def test_a_reads_clicks_are_sized_by_the_posts_comments(self):
        # 0303: the browser's hour reserves clicks + 1 actions; a small thread asks one click, not 20
        self.assertEqual([D.thread_clicks(n) for n in (0, 28, 60, 75, 100, 160, 388, 5000)],
                         [1, 1, 1, 2, 5, 13, 13, 13])
        self.assertEqual(D.thread_clicks(None), D.THREAD_CLICKS)

    def test_the_answer_parsed_and_capped_at_200_and_60_top_level(self):
        with mock.patch.dict(os.environ, ON):
            t = D.thread_of(POST_URL)
        parsed = D.parse(t, [thread_answer(n_top=4)])
        self.assertEqual((parsed.total, parsed.post), (30, {"points": 97, "comments": 30}))
        first = parsed.comments[0]
        self.assertEqual((first.id, first.parent, first.author, first.score, first.replies, first.links),
                         ("c0", None, "reader_0", 50, 3, ["https://docs.example.org/0"]))
        self.assertEqual(parsed.comments[1].parent, "c0")
        big = D.parse(t, [thread_answer(n_top=90, replies=3)])
        kept = D.cap(big.comments)
        self.assertEqual(len(kept), D.CAP)
        self.assertEqual(sum(1 for c in kept if c.parent is None), D.TOP_LEVEL)


class Pass(_Api):
    def setUp(self):
        super().setUp()
        self.browser_env = mock.patch.dict(os.environ, ON)
        self.browser_env.start()
        self.addCleanup(self.browser_env.stop)
        self.sub = insert_scratch_source(self.cur, platform="reddit", enabled=True,
                                         settings_json=json.dumps({"display_name": "r/examplesub"}))
        self.addCleanup(self.cur.execute, "DELETE FROM sources WHERE id = %s", (self.sub,))

    def reddit_post(self, at=None, thread="ex6"):
        pid = self.post(title="How we run the example model at home", source=self.sub, at=at)
        meta = {"reddit": {"points": 95, "comments": 28, "flair": "Question | Help"},
                "sightings": [{"points": 95, "comments": 28, "seen_at": "x", "seen_on": "r/examplesub/new"}]}
        self.cur.execute("UPDATE posts SET url = %s, metadata = %s::jsonb WHERE id = %s",
                         (POST_URL.replace("ex6", thread), json.dumps(meta), pid))
        return pid

    def run_pass(self, now, browser):
        return MD.run(db_url(), now=now, http=None, limiter=HostLimiter(D.FLOORS), browser=browser)

    def test_a_news_post_is_planned_read_through_the_browser_stored_asked_and_its_points_refresh(self):
        now = datetime.now(timezone.utc)
        pid = self.reddit_post(at=now - timedelta(hours=1))
        run = repo.start_run(self.cur, code_version="test", config={})
        self.cur.execute("""INSERT INTO mx_news (run_id, id, first_at, voices, reports, shares, mentions, score, posts)
                            VALUES (%s, %s, now(), 1, 1, 0, 0, 1, %s::jsonb)""",
                         (run, pid, json.dumps([{"post_id": pid, "role": "report"}])))
        browser = FakeBrowser()
        browser.threads = [thread_answer()]
        out = self.run_pass(now, browser)
        self.assertEqual((out["planned"]["news"], out["fetched"], out["asked"]), (1, 1, 1))
        self.assertEqual([c[0] for c in browser.calls], ["thread"])
        # the post's 28 comments: one click (0303)
        self.assertEqual(browser.calls[0], ("thread", "reddit", THREAD_URL, 1, D.CAP, D.TOP_LEVEL))
        self.cur.execute("SELECT kept, total, task_id FROM discussion_threads WHERE post_id = %s", (pid,))
        kept, total, task_id = self.cur.fetchone()
        self.assertEqual((kept, total), (16, 30))
        task = repo.get_task(self.cur, task_id)
        self.assertIn("THREAD: Reddit, 30 comments", task["input"])
        self.cur.execute("SELECT metadata FROM posts WHERE id = %s", (pid,))
        meta = self.cur.fetchone()[0]
        self.assertEqual((meta["reddit"]["points"], meta["reddit"]["comments"], meta["reddit"]["flair"]),
                         (97, 30, "Question | Help"))
        self.assertEqual([s["seen_on"] for s in meta["sightings"]], ["r/examplesub/new", "thread"])
        # the worker answers; the News row's count names Reddit
        self.cur.execute("SELECT comment_id FROM discussion_comments WHERE post_id = %s AND author = 'reader_0'", (pid,))
        c0 = "c" + self.cur.fetchone()[0]
        self.lease("discussion")
        answer = {"stance": "Agrees.", "points": [{"kind": "experience", "text": "It is fast for them.",
                                                   "comments": [c0], "quote": "says the runtime is fast"}], "tools": []}
        self.assertEqual(self.answer((task_id, answer))[1]["valid"], 1)
        status, counts = call("GET", "/api/markx/discussions", query={"posts": pid})
        self.assertEqual((status, counts), (200, {pid: {"points": 1, "total": 30, "name": "Reddit"}}))
        v = call("GET", f"/api/markx/posts/{pid}/discussion")[1]
        self.assertEqual(v["comments"][c0]["url"], THREAD_URL + "comment/c0/")

    def test_a_login_window_open_leaves_the_thread_due(self):
        now = datetime.now(timezone.utc)
        pid = self.reddit_post()
        with self.conn.transaction():
            MD.want(self.cur, pid)
        browser = FakeBrowser()
        browser.threads = [{"state": "busy", "reason": "login open"}]
        out = self.run_pass(now + timedelta(minutes=1), browser)
        self.assertEqual((out["fetched"], out["failed"], out.get("busy")), (0, 0, 1))
        self.cur.execute("SELECT failures, next_at IS NOT NULL FROM discussion_threads WHERE post_id = %s", (pid,))
        self.assertEqual(self.cur.fetchone(), (0, True))

    def test_a_limited_browser_leaves_the_thread_due_when_reddit_opens_never_a_failure(self):
        # 2026-12-01: three 429 pauses in a row used to end a thread for good (FAIL_STOP); a limit is Reddit's, not
        # the thread's. Every reason (429, budget, the pace's window or hour) defers it to `until`.
        now = datetime.now(timezone.utc)
        pid = self.reddit_post()
        for reason in ("429", "budget", "window", "hour"):
            self.cur.execute("DELETE FROM discussion_threads WHERE post_id = %s", (pid,))
            with self.conn.transaction():
                MD.want(self.cur, pid)
            until = now + timedelta(hours=2)
            browser = FakeBrowser(clock=lambda: now.timestamp())
            browser.threads = [{"state": "limited", "until": until.timestamp(), "reason": reason}]
            out = self.run_pass(now + timedelta(minutes=1), browser)
            self.assertEqual((out["fetched"], out["failed"], out.get("deferred")), (0, 0, 1), reason)
            self.cur.execute("SELECT failures, next_at, last_error FROM discussion_threads WHERE post_id = %s",
                             (pid,))
            failures, nxt, error = self.cur.fetchone()
            self.assertEqual((failures, error), (0, None), reason)
            self.assertAlmostEqual(nxt.timestamp(), until.timestamp(), delta=1)
            again = FakeBrowser(clock=lambda: now.timestamp())
            self.run_pass(now + timedelta(minutes=30), again)                  # still closed: Reddit not asked
            self.assertEqual(again.calls, [], reason)
        self.assertTrue(issubclass(BrowserLimited, Exception))
    def test_the_12h_and_48h_rereads_only_for_news_and_readers_posts(self):
        # 0303: Reddit's reads share the browser's day with the listings; a thread is read when wanted and at 2 h, then
        # again at 12 h and 48 h only while its post is in News or a reader wanted it
        now = datetime.now(timezone.utc)
        created = now - timedelta(hours=1)
        news_post, track_post, readers = (self.reddit_post(at=created, thread=t) for t in ("ex7", "ex8", "ex9"))
        run = repo.start_run(self.cur, code_version="test", config={})
        self.cur.execute("""INSERT INTO mx_news (run_id, id, first_at, voices, reports, shares, mentions, score, posts)
                            VALUES (%s, %s, now(), 1, 1, 0, 0, 1, %s::jsonb)""",
                         (run, news_post, json.dumps([{"post_id": news_post, "role": "report"}])))
        with self.conn.transaction():
            MD._insert(self.cur, [(track_post, MD.thread_for(self.cur, track_post))], "track", now)
            MD.want(self.cur, readers)
        answer = thread_answer()
        answer["post"]["created"] = created.strftime("%Y-%m-%dT%H:%M:%S.000000+0000")

        def fetches():
            self.cur.execute("SELECT post_id::text, fetches, next_at FROM discussion_threads WHERE post_id = ANY(%s)",
                             ([news_post, track_post, readers],))
            return {pid: (n, nxt) for pid, n, nxt in self.cur.fetchall()}

        for at, read in ((now + timedelta(minutes=1), 3), (created + timedelta(hours=2, minutes=1), 3),   # wanted, 2 h
                         (created + timedelta(hours=12, minutes=1), 2),              # 12 h: News and the reader's
                         (created + timedelta(hours=48, minutes=1), 2)):             # 48 h: the same two
            browser = FakeBrowser()
            browser.threads = [answer]
            out = self.run_pass(at, browser)
            self.assertEqual((out["fetched"], len(browser.calls)), (read, read), at - created)
            self.assertEqual(out["rereads_skipped"], 3 - read, at - created)
        got = fetches()
        self.assertEqual((got[news_post][0], got[readers][0], got[track_post][0]), (4, 4, 2))
        self.assertEqual([got[p][1] for p in (news_post, readers, track_post)], [None, None, None])


if __name__ == "__main__":
    unittest.main()
