"""One subreddit, one Reddit source (0293, v10.62). On 2026-12-01 the add dialog kept https://www.reddit.com/r/x/ as an
RSS feed (no points, no threads), and the same subreddit added as r/x a minute later was a second source. Now every
address naming a subreddit is the Reddit source r/<name>, a second one is refused, the repair turns the RSS ones into
Reddit sources and merges the twins (no post lost), and the threads a Reddit pause stopped are read again.
Synthetic names only; nothing reaches any real site.
"""
from __future__ import annotations

import json
import unittest
import uuid
from unittest import mock

import psycopg

from insight_core.ingestion.kinds.reddit import subreddit_of
from insight_core.markx.discussions import FAIL_STOP
from insight_core.scripts import reddit_one_source, restart_limited_threads
from insight_core.services import data_repairs
from insight_core.tests._db import db_url, requires_test_db
from insight_core.tests._kind_fakes import FakeHttp


class Addresses(unittest.TestCase):
    def test_every_form_of_a_subreddit_and_nothing_else(self):
        for address in ("r/exsub", "/r/exsub/", "r/exsub/", "https://www.reddit.com/r/exsub/", "reddit.com/r/exsub",
                        "https://old.reddit.com/r/exsub/new/", "https://www.reddit.com/r/exsub/.rss",
                        "https://www.reddit.com/r/exsub.rss", "https://www.reddit.com/r/exsub/top/?t=week",
                        "HTTPS://WWW.REDDIT.COM/r/exsub"):
            self.assertEqual(subreddit_of(address), "exsub", address)
        for address in ("https://www.reddit.com/", "https://www.reddit.com/r/exsub/comments/ab1/a_title/",
                        "https://www.reddit.com/user/someone", "https://example.org/r/exsub", "r/x", "",
                        "https://www.reddit.com/r/exsub/wiki/index"):
            self.assertIsNone(subreddit_of(address), address)


def _name() -> str:
    return "ex" + uuid.uuid4().hex[:10]


@requires_test_db
class _Db(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(db_url())
        self.addCleanup(self.conn.close)
        self.made = []
        self.addCleanup(self._clean)

    def _clean(self):
        with psycopg.connect(db_url()) as conn, conn.cursor() as cur:
            for name in self.made:
                cur.execute("DELETE FROM sources WHERE handle_or_url ILIKE %s", (f"%r/{name}%",))
                cur.execute("DELETE FROM removed_sources WHERE handle_or_url ILIKE %s", (f"%r/{name}%",))

    def source(self, platform, handle, posts=0, enabled=True):
        with self.conn.cursor() as cur:
            cur.execute("""INSERT INTO sources (platform, handle_or_url, enabled, in_main_digest, settings)
                           VALUES (%s, %s, %s, false, '{}'::jsonb) RETURNING id::text""", (platform, handle, enabled))
            sid = cur.fetchone()[0]
            for i in range(posts):
                cur.execute("""INSERT INTO posts (source_id, url, title, content, published_at, fetched_at)
                               VALUES (%s, %s, %s, '', now(), now())""",
                            (sid, f"https://www.reddit.com/{handle.strip('/')}/comments/{sid[:6]}{i}/t/",
                             f"Post {i}"))
        self.conn.commit()
        return sid

    def rows(self, name):
        with self.conn.cursor() as cur:
            cur.execute("""SELECT s.id::text, s.platform, s.handle_or_url,
                                  (SELECT count(*) FROM posts p WHERE p.source_id = s.id)
                             FROM sources s WHERE s.handle_or_url ILIKE %s ORDER BY 1""", (f"%r/{name}%",))
            return cur.fetchall()


class AddPath(_Db):
    def setUp(self):
        super().setUp()
        import main
        from insight_core.services import registry
        self.main = main
        previous = registry.use(registry.build_services(db_url()))
        self.addCleanup(registry.use, previous)

    def add(self, body):
        from insight_core.tests._asgi import call
        with mock.patch.object(self.main, "_export_sources_json"), \
                mock.patch.object(self.main, "FEED_FINDER_HTTP", FakeHttp({})), \
                mock.patch.object(self.main.feed_finder, "test_read", mock.AsyncMock(return_value=None)), \
                mock.patch.object(self.main.follow_archive, "queue_on_follow", return_value=None):
            status, _, answer = call(self.main.app, "POST", "/api/sources", json_body=body)
        return status, answer

    def test_a_pasted_subreddit_address_is_a_reddit_source_and_a_second_form_is_refused(self):
        name = _name()
        self.made.append(name)
        status, answer = self.add({"platform": "rss", "handle_or_url": f"https://www.reddit.com/r/{name}/"})
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["platform"], answer["handle_or_url"]), ("reddit", f"r/{name}"))
        for again in ({"platform": "reddit", "handle_or_url": f"r/{name.upper()}"},
                      {"platform": "rss", "handle_or_url": f"https://www.reddit.com/r/{name}/.rss"}):
            status, answer = self.add(again)
            self.assertEqual(status, 400, answer)
            self.assertIn("already a source", json.dumps(answer))
        self.assertEqual([r[1:3] for r in self.rows(name)], [("reddit", f"r/{name}")])

    def test_the_home_feed_and_other_sites_are_left_as_they_came(self):
        from insight_core.services.sources_service import subreddit_source
        self.assertEqual(subreddit_source("reddit", "https://www.reddit.com/"), ("reddit", "https://www.reddit.com/"))
        self.assertEqual(subreddit_source("rss", "https://blog.example.org/feed"),
                         ("rss", "https://blog.example.org/feed"))


class OneSourceRepair(_Db):
    def test_an_rss_subreddit_becomes_the_reddit_source_in_place(self):
        name = _name()
        self.made.append(name)
        sid = self.source("rss", f"https://www.reddit.com/r/{name}/", posts=3)
        preview = reddit_one_source.run(self.conn, dry_run=True)
        self.assertGreaterEqual(preview["converted"], 1)
        self.assertEqual(self.rows(name), [(sid, "rss", f"https://www.reddit.com/r/{name}/", 3)])   # rolled back
        reddit_one_source.run(self.conn, dry_run=False)
        self.assertEqual(self.rows(name), [(sid, "reddit", f"r/{name}", 3)])   # same id, posts kept
        with self.conn.cursor() as cur:
            cur.execute("SELECT platform FROM removed_sources WHERE handle_or_url = %s",
                        (f"https://www.reddit.com/r/{name}/",))
            self.assertEqual(cur.fetchall(), [("rss",)])   # an import never adds the feed back

    def test_twins_merge_into_the_reddit_source_with_every_post_and_folder(self):
        name = _name()
        self.made.append(name)
        keep = self.source("reddit", f"r/{name}", posts=2)
        rss = self.source("rss", f"https://www.reddit.com/r/{name}/", posts=4, enabled=False)
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO folders (name) VALUES (%s) RETURNING id::text", (f"Folder {name}",))
            folder = cur.fetchone()[0]
            cur.execute("INSERT INTO source_folders (source_id, folder_id) VALUES (%s, %s)", (rss, folder))
        self.conn.commit()
        self.addCleanup(self._drop_folder, folder)
        out = reddit_one_source.run(self.conn, dry_run=False)
        self.assertGreaterEqual((out["merged"], out["posts_moved"]), (1, 4))
        self.assertEqual(self.rows(name), [(keep, "reddit", f"r/{name}", 6)])
        with self.conn.cursor() as cur:
            cur.execute("SELECT source_id::text FROM source_folders WHERE folder_id = %s", (folder,))
            self.assertEqual(cur.fetchall(), [(keep,)])
        self.assertEqual(reddit_one_source.run(self.conn, dry_run=True)["merged"], 0)   # once is enough

    def _drop_folder(self, folder):
        with psycopg.connect(db_url()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM folders WHERE id = %s", (folder,))

    def test_both_repairs_are_registered_for_the_deploy(self):
        names = {r.name: r.version for r in data_repairs.REPAIRS}
        self.assertEqual((names["reddit_one_source"], names["restart_limited_threads"]), ("v10.62", "v10.62"))


class StoppedThreads(_Db):
    def thread(self, sid, i, *, failures, error, next_at=None):
        with self.conn.cursor() as cur:
            cur.execute("""INSERT INTO posts (source_id, url, title, content, published_at, fetched_at)
                           VALUES (%s, %s, 'A post', '', now(), now()) RETURNING id::text""",
                        (sid, f"https://www.reddit.com/r/x/comments/{sid[:6]}t{i}/a/"))
            pid = cur.fetchone()[0]
            cur.execute("""INSERT INTO discussion_threads (post_id, host, thread_id, url, wanted_by, failures,
                                                           last_error, next_at)
                           VALUES (%s, 'reddit', %s, %s, 'reader', %s, %s, %s)""",
                        (pid, f"t{i}", f"https://www.reddit.com/r/x/comments/{sid[:6]}t{i}/", failures, error,
                         next_at))
        self.conn.commit()
        return pid

    def state(self, pid):
        with self.conn.cursor() as cur:
            cur.execute("SELECT failures, next_at IS NOT NULL FROM discussion_threads WHERE post_id = %s", (pid,))
            return cur.fetchone()

    def test_only_threads_a_browser_limit_stopped_are_read_again(self):
        name = _name()
        self.made.append(name)
        sid = self.source("reddit", f"r/{name}")
        limited = self.thread(sid, 1, failures=FAIL_STOP, error="Browser limited on https://www.reddit.com/x (429)")
        broken = self.thread(sid, 2, failures=FAIL_STOP, error="Reddit's browser session: error (Timeout)")
        restart_limited_threads.run(self.conn, dry_run=True)
        self.assertEqual(self.state(limited), (FAIL_STOP, False))
        out = restart_limited_threads.run(self.conn, dry_run=False)
        self.assertGreaterEqual(out["restarted"], 1)
        self.assertEqual(self.state(limited), (0, True))
        self.assertEqual(self.state(broken), (FAIL_STOP, False))   # a real failure stays stopped


if __name__ == "__main__":
    unittest.main()
