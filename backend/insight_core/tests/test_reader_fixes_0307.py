"""Stealth v10.68 (issue 0307): reader-visible backend fixes. The personal why matches the row's sign; personal reads
things through the merges (facts, learned weights, taps, kept facts: one chip a thing); a post names the story
holding most of its row's voices and the row's story is its main one; a hyphenated model name finds what its spaced
form finds; the post page's "In News" line is the Mark X row News shows; a post's links are public and absolute at
output. Synthetic data only; the DB tests run on a database whose name ends in _test."""
from __future__ import annotations

import json
import unittest
import uuid
from datetime import datetime, timedelta, timezone

import psycopg

from insight_core.markx import news as mx_news, personal as P, repo
from insight_core.tests._db import db_url, requires_test_db
from insight_core.tests.test_markx_api import _Api


def facts(*things, kind=None, sources=("s1",), n=1):
    return {"things": [dict(t) for t in things], "kind": kind, "sources": list(sources), "n": n}


# ---- 1. the why matches the sign ----------------------------------------------------------------------------

class TheWhyMatchesTheSign(unittest.TestCase):
    def test_a_lowered_row_never_says_what_raised_it(self):
        liked = {"id": "a", "name": "Widget", "type": "model", "role": "subject", "posts": 1, "core": 1}
        kind = {"key": "model_release/build", "words": "builds of an existing model"}
        ws = {("thing", "a"): P.Weight(0.3, "learned", name="Widget", why={"read": 2}),
              ("kind", kind["key"]): P.Weight(-0.7, "reader", answer="less")}
        got = P.score(ws, facts(liked, kind=kind))
        self.assertLess(got["p"], 0)
        self.assertEqual(got["why"], "you lowered 'builds of an existing model'")
        # the largest reason by size is a raise when the lowering is spread over two: the why is still a lowering
        ws = {("thing", "a"): P.Weight(0.35, "learned", name="Widget", why={"read": 2}),
              ("kind", kind["key"]): P.Weight(-0.3, "reader", answer="less"),
              ("source", "s1"): P.Weight(-0.3, "reader", answer="less")}
        got = P.score(ws, facts(liked, kind=kind), {"s1": "Example Site"})
        self.assertLess(got["p"], 0)
        self.assertEqual(got["reasons"][0]["amount"], 0.35)                   # the reasons as they were
        self.assertTrue(got["why"].startswith("you lowered"))

    def test_a_raised_row_names_its_raise(self):
        t = {"id": "a", "name": "Widget", "type": "model", "role": "subject", "posts": 1, "core": 1}
        got = P.score({("thing", "a"): P.Weight(1.0, "reader", answer="more")}, facts(t))
        self.assertEqual(got["why"], "you follow Widget")


# ---- 2. personal reads through the merges --------------------------------------------------------------------

class MergedThingsPure(unittest.TestCase):
    def test_two_things_of_one_root_are_one_chip_at_the_first_place(self):
        things = [{"id": "old", "name": "NSA", "type": "org", "role": "mention", "posts": 1, "core": 0},
                  {"id": "x", "name": "X", "type": "org", "role": "subject", "posts": 2, "core": 2},
                  {"id": "root", "name": "National Security Agency", "type": "org", "role": "subject", "posts": 3,
                   "core": 1, "lead_role": "actor"}]
        got = P.merged_things(things, {"old": "root"}.get,
                              {"root": {"name": "National Security Agency", "type": "org", "maker": None}})
        self.assertEqual([t["id"] for t in got], ["root", "x"])
        self.assertEqual({k: got[0][k] for k in ("name", "role", "posts", "core", "lead_role")},
                         {"name": "National Security Agency", "role": "subject", "posts": 3, "core": 1,
                          "lead_role": "actor"})


class ThroughTheMerges(_Api):
    def setUp(self):
        super().setUp()
        self.cur.execute("SELECT id FROM mx_guides ORDER BY id LIMIT 1")
        self.guide = self.cur.fetchone()[0]

    def entity(self, name, type_="org"):
        from insight_core.markx import names
        self.cur.execute("INSERT INTO mx_entities (type, name, key, status) VALUES (%s, %s, %s, 'provisional') "
                         "RETURNING id::text", (type_, name, names.key(name)))
        return self.cur.fetchone()[0]

    def merge(self, frm, to):
        self.cur.execute("INSERT INTO mx_entity_redirects (from_id, to_id, by, automatic) VALUES (%s, %s, 'owner', false)",
                         (frm, to))

    def mention(self, post, eid, name, role="subject", type_="org"):
        task, _ = repo.add_task(self.cur, kind="entities", guide=self.guide, subject_kind="post",
                                input=uuid.uuid4().hex, a=post)
        self.cur.execute("INSERT INTO mx_calls (task_id, executor, model, valid) VALUES (%s, 'api', 'test', true) "
                         "RETURNING id", (task,))
        call = self.cur.fetchone()[0]
        self.cur.execute("INSERT INTO mx_mention_sets (post_id, guide, call_id) VALUES (%s, %s, %s) "
                         "ON CONFLICT (post_id) DO NOTHING", (post, self.guide, call))
        self.cur.execute("SELECT call_id FROM mx_mention_sets WHERE post_id = %s", (post,))
        call = self.cur.fetchone()[0]
        self.cur.execute("SELECT count(*) FROM mx_mentions WHERE post_id = %s", (post,))
        n = self.cur.fetchone()[0]
        self.cur.execute("""INSERT INTO mx_mentions (post_id, guide, n, call_id, span, name, name_key, type, role, entity_id)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                         (post, self.guide, n, call, name, name, name.casefold(), type_, role, eid))

    def world(self):
        root, old = self.entity("National Security Agency"), self.entity("NSA")
        a, b = self.post(title="The agency's new rule"), self.post(title="NSA rule, a reaction")
        self.mention(a, root, "National Security Agency")
        self.mention(b, old, "NSA")
        self.merge(old, root)
        return root, old, a, b

    def test_a_rows_facts_name_each_thing_once_as_its_root(self):
        root, old, a, b = self.world()
        got = P.row_facts(self.cur, [{"id": "r", "posts": [{"post_id": a}, {"post_id": b}]}], {})["r"]
        self.assertEqual([(t["id"], t["name"], t["posts"]) for t in got["things"]],
                         [(root, "National Security Agency", 2)])

    def test_kept_facts_from_before_the_merge_show_one_chip(self):
        root, old, a, b = self.world()
        kept = facts({"id": root, "name": "National Security Agency", "type": "org", "role": "subject", "posts": 1,
                      "core": 1},
                     {"id": old, "name": "NSA", "type": "org", "role": "subject", "posts": 1, "core": 1}, n=2)
        P.teach(self.cur, dim="thing", key=old, answer="more", name="NSA")          # a tap on the merged-away id
        got = P.for_items(self.cur, {"r": (kept, None)})["r"]
        self.assertEqual([t["id"] for t in got["teach"]["things"]], [root])         # one chip
        self.assertEqual(got["teach"]["things"][0]["answer"], "more")               # the tap counts for the root
        self.assertEqual(got["why"], "you follow National Security Agency")

    def test_a_tap_is_kept_on_the_root_and_the_newest_of_any_id_counts(self):
        root, old, _a, _b = self.world()
        self.assertEqual(P.teach(self.cur, dim="thing", key=old, answer="less")["key"], root)
        self.cur.execute("INSERT INTO mx_interests (dim, key, answer, origin, created_at) "
                         "VALUES ('thing', %s, 'more', 'reader', clock_timestamp() + interval '1 hour')", (old,))
        self.assertEqual(P.weights(self.cur, [("thing", root)])[("thing", root)].answer, "more")
        P.teach(self.cur, dim="thing", key=root, answer="undo")
        self.cur.execute("UPDATE mx_interests SET created_at = clock_timestamp() + interval '2 hours' WHERE answer = 'undo'")
        self.assertNotIn(("thing", root), P.weights(self.cur, [("thing", root)]))   # undone: back to nothing learned

    def test_a_learned_weight_kept_on_a_merged_id_is_the_roots(self):
        root, old, _a, _b = self.world()
        self.cur.execute("INSERT INTO mx_interest_weights (dim, key, weight, name) VALUES ('thing', %s, 0.3, 'NSA')",
                         (old,))
        self.assertAlmostEqual(P.weights(self.cur, [("thing", root)])[("thing", root)].value, 0.3, places=5)
        self.cur.execute("INSERT INTO mx_interest_weights (dim, key, weight, name) VALUES ('thing', %s, 0.1, 'N')",
                         (root,))
        self.assertAlmostEqual(P.weights(self.cur, [("thing", root)])[("thing", root)].value, 0.1, places=5)

    def test_reads_learn_one_weight_for_the_whole_thing(self):
        root, old, a, b = self.world()
        for p in (a, b):
            self.cur.execute("INSERT INTO post_interactions (post_id, interaction_type, interaction_value) "
                             "VALUES (%s, 'opened', '{}'::jsonb)", (p,))
        self.addCleanup(self.cur.execute, "DELETE FROM post_interactions WHERE post_id = ANY(%s::uuid[])", ([a, b],))
        stats, _rate, _tracks, names = P.gather(self.cur, datetime.now(timezone.utc) + timedelta(minutes=1))
        things = {k: v for k, v in stats.items() if k[0] == "thing"}
        self.assertEqual(set(things), {("thing", root)})
        self.assertEqual(things[("thing", root)][1], 2)                              # both posts exposed
        self.assertAlmostEqual(things[("thing", root)][0], 2.0, places=3)            # both opens
        self.assertEqual(names[("thing", root)], "National Security Agency")


# ---- 3. a post names its row's main story ---------------------------------------------------------------------

class PostStories(unittest.TestCase):
    def test_a_post_in_two_stories_names_the_one_holding_most_of_the_rows_voices(self):
        posts = [("p1", "v1"), ("p2", "v2"), ("p3", "v3"), ("p4", "v1")]
        stories_of = {"p1": ["a-side", "b-main"], "p2": ["b-main"], "p3": ["b-main"], "p4": ["a-side"]}
        got = mx_news.post_stories(posts, stories_of)
        self.assertEqual(got, {"p1": "b-main", "p2": "b-main", "p3": "b-main", "p4": "a-side"})   # not the lowest id
        row = {"posts": [{"post_id": p, "voice": v, "story": got[p]} for p, v in posts]}
        self.assertEqual(mx_news.main_story(row), "b-main")

    def test_ties_go_to_more_posts_then_the_lowest_id(self):
        self.assertEqual(mx_news.post_stories([("p1", "v"), ("p2", "v")], {"p1": ["b", "a"], "p2": ["b"]}),
                         {"p1": "b", "p2": "b"})
        self.assertEqual(mx_news.post_stories([("p1", "v")], {"p1": ["b", "a"]}), {"p1": "a"})


# ---- 5. a hyphenated model name -------------------------------------------------------------------------------

@requires_test_db
class HyphenatedNames(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(db_url(), autocommit=True)
        self.addCleanup(self.conn.close)
        self.cur = self.conn.cursor()

    def matches(self, text, q, fn="search_query"):
        self.cur.execute(f"SELECT post_search_vector(%s, '', '') @@ {fn}(%s)", (text, q))
        return self.cur.fetchone()[0]

    def test_the_hyphenated_name_finds_what_its_spaced_form_finds(self):
        for text in ("Zorb4-35B-A3B is out", "Zorb 4 35B A3B is out", "Zorb4 35B-A3B released", "Zorb4 35B A3B",
                     "Zorb 4 35B-A3B"):
            with self.subTest(text=text):
                self.assertTrue(self.matches(text, "Zorb4-35B-A3B"))
                self.assertEqual(self.matches(text, "Zorb4-35B-A3B"), self.matches(text, "Zorb 4 35B A3B"))
        self.assertFalse(self.matches("Zorb4-35B released", "Zorb4-35B-A3B"))
        self.assertTrue(self.matches("Zorb4-35B-A3B is out", "Zorb4-35B-A3B", "search_query_words"))

    def test_words_without_a_digit_quotes_exclusions_and_or_read_as_before(self):
        for q in ("state-of-the-art", '"Zorb4-35B-A3B"', "-Zorb4-35B fable", "Zorb4-35B or GLM-5", "GPT-6.1",
                  "Zorb3.8-27B"):
            with self.subTest(q=q):
                self.cur.execute("SELECT search_query(%s)::text = search_query_plain(%s)::text", (q, q))
                self.assertTrue(self.cur.fetchone()[0])
        self.assertFalse(self.matches("state of the art", "state-of-the-art"))


# ---- 6. the post page's "In News" line --------------------------------------------------------------------------

class InNews(_Api):
    def test_the_line_is_the_mark_x_row_news_shows(self):
        from insight_core.services.post_detail_service import PostDetailService
        self.cur.execute("UPDATE sources SET in_main_digest = true WHERE id = %s", (self.source,))
        lead, other = self.post(title="Neon launches"), self.post(title="Neon, a reaction", source=self.other)
        side = self.post(title="A side thread")
        run = repo.start_run(self.cur, code_version="test", config={})
        row, main, other_story = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        posts = [{"post_id": lead, "role": "origin", "voice": "v1", "story": main, "position": 0},
                 {"post_id": other, "role": "report", "voice": "v2", "story": main, "position": 1},
                 {"post_id": side, "role": "report", "voice": "v3", "story": other_story, "position": 2}]
        self.cur.execute("""INSERT INTO mx_news (run_id, id, first_at, voices, reports, shares, mentions, score, posts)
                            VALUES (%s, %s, now(), 3, 3, 0, 0, 3, %s::jsonb)""", (run, row, json.dumps(posts)))
        from insight_core.services.news_service import NewsService
        news = NewsService(db_url()).news("all")
        self.assertEqual(news["mark"], "x")
        item = next(i for i in news["items"] if i["story"]["id"] == row)              # the row as News shows it
        got = PostDetailService(db_url()).get_post_by_id(other)["news"]
        self.assertEqual({k: got[k] for k in ("id", "row", "mark", "story", "voices", "lead_id", "scope", "title")},
                         {"id": row, "row": row, "mark": "x", "story": main, "voices": 3, "lead_id": item["id"],
                          "scope": "all", "title": item["title"]})
        self.assertIn(item["id"], (lead, side))
        self.assertIsNone(PostDetailService(db_url()).get_post_by_id(self.post(title="Not in News"))["news"])


# ---- 7. a post's links at output ----------------------------------------------------------------------------------

class PublicLinks(unittest.TestCase):
    def test_relative_scheme_less_and_bridge_links(self):
        from insight_core.utils.post_links import public_html
        html = ('<p><a href="/doc/x">a</a> <img src="img/a.png"> <a href="Sand.ai">s</a> <a href="t.me/foo/1">t</a> '
                '<a href="habr.com/ru/x">h</a> <a href="https://nitter.local/foo/status/123#m">n</a> '
                '<a href="https://telegram.local/media/chan_one/11850/preview/thumb.jpeg">m</a> <a href="#fn1">1</a> '
                '<a href="index.html">i</a> <a href="//cdn.example.org/a">c</a> '
                '<img src="https://telegram.local/media/chan_one/1/x.jpg"> <a href="?a=1&amp;b=2">q</a> '
                '<a href="mailto:a@example.org">m</a></p>')
        got = public_html(html, "https://essays.example.org/essay/foo")
        for want in ('href="https://essays.example.org/doc/x"', 'src="https://essays.example.org/essay/img/a.png"',
                     'href="https://Sand.ai"', 'href="https://t.me/foo/1"', 'href="https://habr.com/ru/x"',
                     'href="https://x.com/foo/status/123"', 'href="https://t.me/chan_one/11850"', 'href="#fn1"',
                     'href="https://essays.example.org/essay/index.html"', 'href="https://cdn.example.org/a"',
                     'src="https://telegram.local/media/chan_one/1/x.jpg"',            # read through /api/media
                     'href="https://essays.example.org/essay/foo?a=1&amp;b=2"', 'href="mailto:a@example.org"'):
            with self.subTest(want=want):
                self.assertIn(want, got)

    def test_a_bridge_posts_relative_link_resolves_on_its_public_address(self):
        from insight_core.utils.post_links import public_address, public_html
        self.assertEqual(public_html('<a href="/x">x</a><img src="/pic/media%2Fa.jpg">',
                                     "https://nitter.local/foo/status/1#m"),
                         '<a href="https://x.com/x">x</a><img src="https://nitter.local/pic/media%2Fa.jpg">')
        self.assertEqual(public_address("https://nitter.local/pic/media%2FHXQ.jpg"), "https://pbs.twimg.com/media/HXQ.jpg")
        self.assertEqual(public_address("https://telegram.local/rss/chan_one?limit=50"), "https://t.me/chan_one")
        self.assertEqual(public_address("https://example.org/a#m"), "https://example.org/a#m")   # not a bridge
        self.assertIsNone(public_html(None, "https://example.org"))


class PostPageLinks(_Api):
    def test_the_post_page_gets_absolute_links_its_internal_links_keyed_by_them(self):
        from insight_core.services.post_detail_service import PostDetailService
        target = self.post(title="The target")
        self.cur.execute("SELECT url FROM posts WHERE id = %s", (target,))
        url = self.cur.fetchone()[0]
        path = url.split("test.invalid", 1)[1]
        pid = self.post(title="A post linking by a relative address")
        self.cur.execute("UPDATE posts SET content_html = %s WHERE id = %s",
                         (f'<p>See <a href="{path}">this</a> and <a href="Sand.ai">Sand.ai</a>.</p>', pid))
        got = PostDetailService(db_url()).get_post_by_id(pid)
        self.assertIn(f'href="{url}"', got["content_html"])
        self.assertIn('href="https://Sand.ai"', got["content_html"])
        self.assertEqual(got["internal_links"], {url: target})
        self.cur.execute("SELECT content_html FROM posts WHERE id = %s", (pid,))
        self.assertIn(f'href="{path}"', self.cur.fetchone()[0])                     # stored as it came


if __name__ == "__main__":
    unittest.main()
