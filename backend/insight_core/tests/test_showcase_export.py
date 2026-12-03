"""The Showcase export (0284, showcase/CONTRACT.md): only allow-listed fields come out, each content rule holds, nothing
is ever deleted, the leak scan catches each forbidden thing planted alone and passes a clean export, the publish
handshake (READY, SCAN.json, deploy.json), the hourly job only while INSIGHT_SHOWCASE is on, and the export reads
only: no entity open counted, no page kept, no sample offered. Invented names and ids."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from insight_core.markx import jobs
from insight_core.showcase import export as X
from insight_core.showcase import leak_scan

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
PARENT, PRIVATE, NEWS_T, UNDER_PRIVATE = (f"00000000-0000-4000-8000-00000000000{n}" for n in (1, 2, 3, 4))
PRIVATE_NAME = "Fixture Private Corner"
LONG = "word " * 120                  # 600 characters
SECRET = {"read_at": NOW, "starred_at": NOW, "later_at": NOW, "saved_by_you": True, "source_id": "s-1",
          "personal": {"factor": 2}, "seen": True, "unread": 3, "token": "t", "stack": ["e"], "context": [{"t": "x"}],
          "quote": "q", "sources": [{"id": "s-1"}], "resume_block": 3}


def _line(n, url=None, **over):
    return {"id": f"p{n}", "title": f"Post {n}", "url": url or f"https://site.example/{n}", "source_display_name": "Site",
            "source": "Site", "platform": "rss", "sort_at": NOW, "published_at": NOW, "at": NOW.isoformat(),
            "role": "report", "repost": None, **SECRET, **over}


def _row(n, story, url=None, **over):
    """A News item as NewsService.news answers it, with every private field."""
    return {**_line(n, url), "excerpt": "An excerpt.", "media_thumb": f"https://img.example/{n}.png",
            "byline": {"author": None, "via": "Site"}, "reading_minutes": 3,
            "story": {"id": f"row-{n}", "voices": 3, "sources": [{"id": "s", "name": "Site", "with": []}],
                      "posts": [_line(f"{n}a"), _line(f"{n}b", "https://nitter.local/a/status/1"),
                                _line(f"{n}c", "https://watched.example/feed.xml?insight_item=9")]},
            "news": {"first_at": NOW - timedelta(hours=3), "score": 3.0, "reports": 2, "unread": 1,
                     "personal": {"factor": 1.5}, "rank": {"score": 1}, "markx": {"story": story, "tag": "NEW"}},
            **over}


def _news(*items):
    return {"success": True, "items": list(items), "order": "ranked", "rows": len(items), "unread_rows": 1,
            "sections": {"at": NOW, "pending": False,
                         "groups": [{"title": "Releases", "rows": [i["story"]["id"] for i in items]}], "new": []}}


def _story_view(sid, posts):
    """story_view's answer: members over `posts` ({id: url}), with the lab's header and the owner's labels."""
    return {"story": {"id": sid, "headline": f"Story {sid}", "first_at": NOW},
            "things": [{"id": "ent-1", "name": "Widget", "type": "product", "maker": "Acme", "maker_id": "ent-2",
                        "role": "subject", "posts": 2}],
            "built": {"code": "c", "event_type": "release", "original": {"post": "m1", "how": "links"}, "order": [],
                      "leaks": [], "came_true": [], "leaked_before": [], "disputes": []},
            "judged": True, "header": {"text": "lab", "source": "lab", "labels": 0},
            "sheet": {"original": {"post": "m1", "text": LONG, "title": "T", "source": "Site"},
                      "new_facts": [{"fact": "A fact", "sources": ["Site"], "posts": ["m1"]}],
                      "claims": [{"claim": "A claim", "post": "m1", "source": "Site"}],
                      "opinions": [{"point": "A point", "post": "m1", "source": "Site"}], "related": []},
            "members": [{"post": p, "member": True, "label": "original" if p == "m1" else "reaction", "mine": {"a": 1},
                         "facts": [], "claims": [], "by": "haiku"} for p in posts],
            "counts": {"members": len(posts)},
            "posts": {p: {"id": p, "title": LONG if p == "m1" else f"Title {p}", "source": "Saved" if p == "m4" else "Site",
                          "kind": "site", "at": NOW.isoformat(), "url": u, "byline": {"author": "@alice", "via": "Feed", "quoting": None}}
                      for p, u in posts.items()}}


def _entity_page(eid):
    """kept_full's page, with what the contract leaves out (sources, context, queue, sample, relations, ...)."""
    post = lambda n, url=None: {"id": f"e{n}", "title": f"Entity post {n}", "source": "Site", "kind": "site",   # noqa
                                "at": NOW.isoformat(), "url": url or f"https://site.example/e{n}", "read": False,
                                "context": [{"t": "around"}], "roles": ["subject"], "byline": {"via": "Site"}}
    return {"entity": {"id": eid, "name": f"Entity {eid}", "type": "product", "status": "provisional"},
            "aliases": ["Widget"], "maker": {"id": "ent-2", "name": "Acme"},
            "original": {"url": "https://acme.example/widget"}, "addresses": [{"url": "https://acme.local/x"}],
            "brief": {"what": [{"text": "It does things", "note": "n", "cites": [{"quote": "q"}]}], "how": [],
                      "results": []},
            "stories": [{"story": f"s{n}", "headline": f"Story {n}", "first_at": NOW.isoformat(), "voices": 2,
                         "posts": [post(f"{n}{k}") for k in range(5)] + [post("x", "https://nitter.local/z")]}
                        for n in range(25)],
            "loose": [post(f"l{n}") for n in range(15)],
            "timeline": {"items": [{"kind": "birth", "at": NOW.isoformat(), "name": "Widget", "top": True},
                                   {"kind": "story", "at": NOW.isoformat(), "headline": "H", "top": False}]},
            "sources": [{"id": "s-1", "name": "Site"}], "queue": {"x": 1}, "sample": [{"story": "s"}],
            "relations": [], "handles": {}, "by": {}}


def _thing(n, url=None):
    return {"id": f"t{n}", "kind": "project",
            "fields": {"name": {"value": f"Thing {n}", "shown": f"Thing {n}", "quote": "q", "post": "p"},
                       "context": {"value": "a field named context", "shown": "a field named context"},
                       "title": {"value": LONG, "shown": LONG}},
            "posts": [{"id": "tp", "title": "Row post", "url": url or "https://site.example/r", "at": NOW.isoformat(),
                       "why": "w", "source_id": "s-1"}, {"id": "tq", "title": "Bridge", "url": "https://telegram.local/c/1"}],
            "image": {"post": "tp", "url": "https://img.example/t.png"}, "sources": 1,
            "first_at": NOW.isoformat(), "last_at": NOW.isoformat(), "found_at": NOW.isoformat()}


def _track(tid, name, parent=None):
    return {"folder_id": tid, "name": name, "description": f"About {name}", "parent_id": parent, "stack": ["e"]}


TRACKS = [_track(PARENT, "Fixture Parent"), _track(PRIVATE, PRIVATE_NAME, PARENT), _track(NEWS_T, "Fixture News", PARENT),
          _track(UNDER_PRIVATE, "Fixture Under", PRIVATE)]


def _track_page(tid):
    t = next(x for x in TRACKS if x["folder_id"] == tid)
    parent = next((x for x in TRACKS if x["folder_id"] == t["parent_id"]), None)
    return json.dumps({"track": {"id": tid, "name": t["name"], "description": t["description"], "excludes": "x",
                                 "sources": [{"id": "s-1"}], "stack": [{"id": "e"}],
                                 "parent": {"id": parent["folder_id"], "name": parent["name"]} if parent else None},
                       "subtracks": [{"id": x["folder_id"], "name": x["name"], "description": x["description"],
                                      "stack": []} for x in TRACKS if x["parent_id"] == tid]}).encode()


class _Fixtures(unittest.TestCase):
    """The export over fixture answers of the functions it reads (each patched), into a temporary folder."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = self.dir / "data"
        self.items = [_row(1, "story-1"),
                      _row(2, "story-2", url="https://nitter.local/u/status/2"),           # a bridge lead: no row
                      _row(3, "story-3", title=LONG, excerpt=LONG, platform="saved",
                           source_display_name="@alice"),
                      _row(4, None, url="https://w.example/feed.xml?insight_item=4"),     # a watched page: no row
                      _row(5, "story-gone")]                                              # no story page
        self.views = {"story-1": _story_view("story-1", {"m1": "https://site.example/m1",
                                                         "m2": "https://telegram.local/c/2",
                                                         "m3": "https://w.example/f.xml?insight_item=3",
                                                         "m4": "https://www.saved.example/page"}),
                      "story-3": _story_view("story-3", {"m1": "https://nitter.local/x/status/3"})}
        self.kept_full = mock.Mock(side_effect=lambda cur, eid, **kw: json.dumps(_entity_page(eid)).encode())
        patches = [
            mock.patch("insight_core.services.news_service.NewsService.news",
                       lambda svc, scope=None, **kw: self._news(scope, **kw)),
            mock.patch("insight_core.markx.perspective_views.story_view", lambda cur, sid: self.views.get(sid)),
            mock.patch("insight_core.markx.graph.chain_config", lambda: {"on": True}),
            mock.patch("insight_core.markx.graph.chain",
                       lambda cur, sid: {"before": [{"story": "story-0", "headline": "Before", "first_at": NOW,
                                                     "via": "v", "reason": "r"}], "after": []}),
            mock.patch("insight_core.markx.entity_views.kept_full", self.kept_full),
            mock.patch("insight_core.markx.entity_views.kept_entity_page",
                       mock.Mock(side_effect=AssertionError("the export counted an open"))),
            mock.patch("insight_core.markx.tracks.described", lambda cur: [dict(t) for t in TRACKS]),
            mock.patch("insight_core.markx.tracks.kept_page", lambda cur, tid, **kw: _track_page(tid)),
            mock.patch("insight_core.markx.track_brief.issues",
                       lambda cur, tid, **kw: [f"2026-11-{d:02d}" for d in (30, 23, 16, 9, 2)]),
            mock.patch("insight_core.markx.track_brief.kept_issue", lambda cur, tid, w, **kw: json.dumps(
                {"track": {"id": tid}, "week": {"start": w.isoformat(), "end": w.isoformat(), "closed": True},
                 "points": [{"text": "A point", "cites": [{"thing": "t1"}]}], "built_at": NOW.isoformat(),
                 "sections": [{"kind": "project", "header": "Project (2)", "about": "One project", "count": 2,
                               "fields": [], "things": [_thing(1), _thing(2)]}], "also": []}).encode()),
            mock.patch("insight_core.markx.track_things.on", lambda: True),
            mock.patch("insight_core.markx.track_things._kinds", lambda cur, tid: {"project": {}}),
            mock.patch("insight_core.markx.track_brief.table", lambda cur, tid, kind, f, limit=100, **kw: {
                "on": True, "kind": kind, "kinds": [kind], "count": 900, "chips": {"entities": []},
                "fields": [{"name": "name", "type": "text"}], "things": [_thing(n) for n in range(limit + 5)]}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.asked = []

    def _news(self, scope, **kw):
        self.asked.append((scope, kw))
        return _news(*self.items)

    def export(self, **kw):
        return X.export(None, "postgresql://fixture", self.out, private=[PRIVATE], now=NOW, **kw)

    def read(self, rel):
        return json.loads((self.out / rel).read_text("utf-8"))

    def walk_keys(self, value, at=""):
        if isinstance(value, dict):
            for k, v in value.items():
                yield f"{at}.{k}"
                yield from self.walk_keys(v, f"{at}.{k}")
        elif isinstance(value, list):
            for v in value:
                yield from self.walk_keys(v, f"{at}[]")


# the contract's allow-lists, as paths ([] a list's items; fields' keys are the track's own)
ALLOWED = {
    "news.json": {".built_at", ".sections", ".sections[].title", ".sections[].rows", ".rows", ".rows[].id",
                  ".rows[].story", ".rows[].title", ".rows[].excerpt", ".rows[].url", ".rows[].source",
                  ".rows[].platform", ".rows[].published_at", ".rows[].thumb", ".rows[].voices", ".rows[].first_at",
                  ".rows[].posts", ".rows[].posts[].title", ".rows[].posts[].source", ".rows[].posts[].at",
                  ".rows[].posts[].url"},
    "story": {".id", ".headline", ".first_at", ".event_type", ".things", ".things[].id", ".things[].name",
              ".things[].type", ".things[].role", ".posts", ".posts[].id", ".posts[].title", ".posts[].source",
              ".posts[].at", ".posts[].url", ".posts[].byline", ".posts[].label", ".original", ".original.title",
              ".original.source", ".original.at", ".original.url", ".original.excerpt", ".facts", ".claims",
              ".opinions", ".before", ".before[].story", ".before[].headline", ".before[].at", ".after",
              ".after[].story", ".after[].headline", ".after[].at"},
    "entity": {".id", ".name", ".type", ".maker", ".maker.id", ".maker.name", ".aliases", ".addresses", ".brief",
               ".brief[].text", ".brief[].note", ".stories", ".stories[].story", ".stories[].headline",
               ".stories[].first_at", ".stories[].voices", ".stories[].posts_total", ".stories[].posts",
               ".stories[].posts[].title", ".stories[].posts[].source", ".stories[].posts[].at",
               ".stories[].posts[].url", ".mentions", ".mentions[].title", ".mentions[].source", ".mentions[].at",
               ".mentions[].url", ".timeline", ".timeline[].at", ".timeline[].name", ".timeline[].kind"},
    "tracks.json": {".tracks", ".tracks[].id", ".tracks[].name", ".tracks[].description", ".tracks[].parent",
                    ".tracks[].weeks", ".tracks[].tables", ".tracks[].tables[].kind", ".tracks[].tables[].label",
                    ".tracks[].tables[].count"},
    "issue": {".track", ".week", ".week.start", ".week.end", ".points", ".points[].text", ".sections",
              ".sections[].kind", ".sections[].header", ".sections[].about", ".sections[].things",
              ".sections[].things[].name", ".sections[].things[].fields", ".sections[].things[].posts",
              ".sections[].things[].posts[].title", ".sections[].things[].posts[].url",
              ".sections[].things[].posts[].at"},
    "table": {".track", ".kind", ".count", ".fields", ".fields[].name", ".fields[].label", ".rows", ".rows[].name",
              ".rows[].fields", ".rows[].image", ".rows[].first_at", ".rows[].last_at", ".rows[].posts",
              ".rows[].posts[].title", ".rows[].posts[].url", ".rows[].posts[].at"},
    "manifest.json": {".format", ".built_at", ".counts", ".counts.news", ".counts.stories", ".counts.entities",
                      ".counts.tracks"},
}


def _kind(rel):
    if rel.startswith("stories/"):
        return "story"
    if rel.startswith("entities/"):
        return "entity"
    if "/issues/" in rel:
        return "issue"
    if "/tables/" in rel:
        return "table"
    return rel


class OnlyAllowListedFields(_Fixtures):
    def test_every_file_holds_only_its_allowed_fields(self):
        self.export()
        files = sorted(p.relative_to(self.out).as_posix() for p in self.out.rglob("*.json"))
        self.assertEqual({_kind(f) for f in files}, set(ALLOWED))
        for rel in files:
            got = self.read(rel)
            paths = {p for p in self.walk_keys(got) if ".fields." not in p}   # a row's fields: the track's names
            self.assertLessEqual(paths, ALLOWED[_kind(rel)], rel)
        self.assertEqual(self.read("manifest.json")["format"], 1)

    def test_fields_are_shown_text_only(self):
        self.export()
        row = self.read(f"tracks/{NEWS_T}/tables/project.json")["rows"][0]
        self.assertEqual(row["name"], "Thing 0")
        self.assertEqual(row["fields"]["context"], "a field named context")   # a track's own field name is kept
        self.assertTrue(all(isinstance(v, str) for v in row["fields"].values()))
        self.assertLessEqual(len(row["fields"]["title"]), X.TITLE_MAX)          # a "title" field is cut as a title
        self.assertEqual(row["image"], "https://img.example/t.png")

    def test_news_is_asked_in_the_global_order(self):
        self.export()
        self.assertEqual(self.asked, [("all", {"order": "ranked"})])

    def test_the_limits(self):
        (self.out / "stories").mkdir(parents=True, exist_ok=True)
        for n in range(30):                                  # the entity's stories are published (kept files)
            (self.out / "stories" / f"s{n}.json").write_text("{}")
        self.export()
        e = self.read("entities/ent-1.json")
        self.assertEqual(len(e["stories"]), X.ENTITY_STORIES)
        self.assertTrue(all(len(s["posts"]) <= X.ENTITY_STORY_POSTS and s["posts_total"] == 5 for s in e["stories"]))
        self.assertEqual(len(e["mentions"]), X.ENTITY_MENTIONS)
        self.assertEqual(e["timeline"], [{"at": "2026-12-03T12:00:00Z", "name": "Widget", "kind": "birth"}])
        self.assertNotIn("maker", e)                       # Acme has no page of its own here
        self.assertEqual(len(self.read(f"tracks/{NEWS_T}/tables/project.json")["rows"]), X.TABLE_ROWS)
        weeks = self.read("tracks.json")["tracks"][0]["weeks"]
        self.assertEqual(weeks, ["2026-11-30", "2026-11-23", "2026-11-16", "2026-11-09"])
        self.assertEqual(sorted(p.name for p in (self.out / "tracks" / NEWS_T / "issues").iterdir()),
                         [f"{w}.json" for w in sorted(weeks)])
        row = self.read("news.json")["rows"][0]
        self.assertEqual([p["title"] for p in row["posts"]], ["Post 1a"])


class TheContentRules(_Fixtures):
    def setUp(self):
        super().setUp()
        self.export()
        self.news = self.read("news.json")
        self.blob = "\n".join(p.read_text("utf-8") for p in self.out.rglob("*.json"))

    def test_a_bridge_post_is_left_out(self):
        self.assertNotIn(".local", self.blob)
        self.assertNotIn("row-2", [r["id"] for r in self.news["rows"]])        # its lead on nitter.local
        self.assertEqual([p["id"] for p in self.read("stories/story-1.json")["posts"]], ["m1", "m4"])   # m4: a saved page, public
        self.assertEqual(self.read("stories/story-3.json")["posts"], [])      # no post left: headline and names
        self.assertNotIn("original", self.read("stories/story-3.json"))

    def test_a_watched_page_item_is_left_out(self):
        self.assertNotIn("insight_item=", self.blob)
        self.assertNotIn("row-4", [r["id"] for r in self.news["rows"]])

    def test_titles_and_excerpts_are_cut(self):
        row = next(r for r in self.news["rows"] if r["id"] == "row-3")
        self.assertLessEqual(len(row["title"]), X.TITLE_MAX)
        self.assertTrue(row["title"].endswith("word…"))
        self.assertLessEqual(len(row["excerpt"]), X.EXCERPT_MAX)
        story = self.read("stories/story-1.json")
        self.assertLessEqual(len(story["posts"][0]["title"]), X.TITLE_MAX)
        self.assertLessEqual(len(story["original"]["excerpt"]), X.EXCERPT_MAX)
        self.assertEqual(X.cut("a short title", 200), "a short title")

    def test_a_saved_page_is_a_web_post(self):
        row = next(r for r in self.news["rows"] if r["id"] == "row-3")
        self.assertEqual(row["platform"], "web")
        self.assertEqual(row["source"], "@alice")
        self.assertNotIn("saved", json.dumps(self.news))
        for p in (self.out / "stories").glob("*.json"):   # a saved story post is named by its site, never "Saved"
            self.assertNotIn('"source":"Saved"', p.read_text())
        posts = self.read("stories/story-1.json")["posts"]
        self.assertIn("saved.example", [x.get("source") for x in posts])   # the saved post, named by its site

    def test_the_private_track_and_its_own_are_absent(self):
        tracks = self.read("tracks.json")["tracks"]
        self.assertEqual([t["id"] for t in tracks], [PARENT, NEWS_T])
        self.assertEqual(tracks[1]["parent"], PARENT)
        self.assertFalse((self.out / "tracks" / PRIVATE).exists())
        self.assertFalse((self.out / "tracks" / UNDER_PRIVATE).exists())
        self.assertNotIn(PRIVATE, self.blob)                                  # nor in the parent's sub-tracks
        self.assertNotIn(PRIVATE_NAME, self.blob)
        self.assertNotIn("Fixture Under", self.blob)

    def test_a_row_without_a_story_page_has_no_story(self):
        rows = {r["id"]: r for r in self.news["rows"]}
        self.assertEqual(rows["row-1"]["story"], "story-1")
        self.assertNotIn("story", rows["row-5"])
        self.assertEqual(self.news["sections"], [{"title": "Releases", "rows": ["row-1", "row-3", "row-5"]}])

    def test_the_clean_export_passes_the_leak_scan(self):
        self.assertEqual(leak_scan.scan(self.out, [PRIVATE], [PRIVATE_NAME]), [])


class NeverDeletes(_Fixtures):
    def test_a_story_that_left_news_keeps_its_file(self):
        (self.out / "stories").mkdir(parents=True)
        (self.out / "stories" / "old.json").write_text('{"id":"old"}')
        self.export()
        self.items = [i for i in self.items if i["story"]["id"] != "row-1"]   # story-1 left News
        self.export()
        self.assertTrue((self.out / "stories" / "story-1.json").exists())
        self.assertEqual(self.read("stories/old.json"), {"id": "old"})
        self.assertEqual(self.read("manifest.json")["counts"]["stories"], 3)

    def test_the_rest_waits_for_the_next_run(self):
        ticks = iter(range(0, 10 ** 6, 100))
        got = self.export(seconds=150, clock=lambda: next(ticks))
        self.assertGreater(got["left"]["stories"] + got["left"]["entities"], 0)
        self.assertTrue((self.out / "news.json").exists() and (self.out / "tracks.json").exists())


class TheBudget(unittest.TestCase):
    def test_the_budget_comes_from_the_environment_within_bounds(self):
        from insight_core.showcase import export as X
        for value, want in ((None, X.SECONDS), ("700", 700.0), ("5000", X.MAX_SECONDS), ("1", 30.0), ("x", X.SECONDS)):
            with self.subTest(value=value), mock.patch.dict(os.environ, {} if value is None else
                                                            {"INSIGHT_SHOWCASE_SECONDS": value}, clear=False):
                if value is None:
                    os.environ.pop("INSIGHT_SHOWCASE_SECONDS", None)
                self.assertEqual(X.budget(), want)
        self.assertLess(X.MAX_SECONDS + 120, 900)   # with News and the tracks, under the jobs' kill


class RefreshesByAge(_Fixtures):
    """A file younger than its refresh age is not rebuilt; an older one is, oldest first (export.STORY_AGE)."""

    def test_young_files_are_kept_and_old_ones_rebuilt(self):
        import os
        from insight_core.showcase import export as X
        where = self.out / "stories"
        where.mkdir(parents=True)
        now = 10_000_000.0
        for name, age in (("young", 60), ("old", X.STORY_AGE + 60), ("older", X.STORY_AGE + 600)):
            (where / f"{name}.json").write_text("{}")
            os.utime(where / f"{name}.json", (now - age, now - age))
        got = X._queue(["young", "old", "new", "older"], where, X.STORY_AGE, now)
        self.assertEqual(got, ["new", "older", "old"])

    def test_a_second_run_rebuilds_no_story_or_entity(self):
        self.export()
        again = self.export()
        self.assertEqual((again["written"]["stories"], again["written"]["entities"]), (0, 0))
        self.assertEqual(again["written"]["news"], 1)


class NoLinkLeadsNowhere(unittest.TestCase):
    """A story the Showcase has no file of is left out of an entity's stories and a story's before/after (on the copy
    1,949 of 2,897 entity story links and all 22 chain links led to stories outside News)."""

    def test_an_entity_lists_only_published_stories(self):
        from insight_core.showcase import export as X
        page = {"entity": {"name": "E"}, "stories": [{"story": "in", "headline": "In"}, {"story": "out", "headline": "Out"}]}
        got = X.entity_file(page, "e", set(), {"in"})
        self.assertEqual([s["story"] for s in got["stories"]], ["in"])

    def test_a_story_chain_lists_only_published_stories(self):
        from insight_core.showcase import export as X
        view = {"story": {"id": "s", "headline": "S"}}
        chain = {"before": [{"story": "in", "headline": "In"}, {"story": "out", "headline": "Out"}], "after": []}
        got = X.story_file(view, chain, {"in", "s"})
        self.assertEqual([x["story"] for x in got["before"]], ["in"])


class ReadsOnly(_Fixtures):
    def test_it_never_counts_an_open_nor_keeps_a_page(self):
        self.export()   # kept_entity_page raises if called
        self.assertTrue(self.kept_full.called)
        for call in self.kept_full.call_args_list:
            self.assertIs(call.kwargs.get("keep"), False)
            self.assertFalse(call.kwargs.get("behind"))


class TheLeakScan(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "news.json").write_text(json.dumps({"rows": [
            {"id": "r", "title": "A token of personal stack", "url": "https://image.example.com/api/v1/x.png",
             "fields": {"context": "kept", "quote": "kept"}}]}))

    def scan(self):
        return leak_scan.scan(self.dir, [PRIVATE], [PRIVATE_NAME])

    def plant(self, value, name="planted.json"):
        """The hits with `value` planted alone in the clean folder."""
        (self.dir / name).write_text(json.dumps(value))
        try:
            return self.scan()
        finally:
            (self.dir / name).unlink()

    def test_a_clean_folder_passes(self):
        self.assertEqual(self.scan(), [])     # words in content, a public /api/ address, a track's own field names

    def test_an_address_with_a_token_like_parameter(self):
        """A real case from the copy: a subscriber's share link (`?view_token=<a signed JWT>`)."""
        self.assertEqual(len(self.plant({"rows": [{"url": "https://news.example.com/a?view_token=eyJhbGci"}]})), 1)
        self.assertEqual(len(self.plant({"rows": [{"url": "https://s3.example.com/f?X-Amz-Signature=abc"}]})), 1)
        for fine in ("https://example.com/a?id=1&utm_source=x", "https://example.com/?monkeys=1",
                     "https://example.com/keynote?keyword=x"):
            with self.subTest(url=fine):
                self.assertEqual(self.plant({"rows": [{"url": fine}]}), [])

    def test_the_export_leaves_out_a_post_with_a_token_like_parameter(self):
        from insight_core.showcase import export as X
        self.assertTrue(X.hidden("https://news.example.com/a?view_token=eyJhbGci"))
        self.assertTrue(X.hidden("https://example.com/a#access_token=abc"))
        self.assertFalse(X.hidden("https://example.com/a?page=2"))

    def test_each_forbidden_key_alone(self):
        for key in sorted(leak_scan.FORBIDDEN_KEYS):
            with self.subTest(key=key):
                self.assertEqual(len(self.plant({"rows": [{"id": "x", key: 1}]})), 1)

    def test_each_forbidden_string_alone(self):
        for value in ("https://nitter.local/a/status/1", "https://w.example/f.xml?insight_item=1", "/api/media?u=1",
                      "http://localhost:8000/api/news"):
            with self.subTest(value=value):
                self.assertGreaterEqual(len(self.plant({"rows": [{"url": value}]})), 1)   # a private host trips 2 rules
        self.assertEqual(len(self.plant({"rows": [{"fields": {"name": "x.local/y"}}]})), 1)   # a field's value

    def test_an_address_on_a_private_host(self):
        for value in ("http://192.168.1.5/x", "https://box.tail1a2b.ts.net/a", "http://insight-backend:8000/",
                      "https://nas.lan/share"):
            with self.subTest(value=value):
                self.assertGreaterEqual(len(self.plant({"rows": [{"url": value}]})), 1)

    def test_the_export_hides_private_hosts_and_names_saved_pages_by_site(self):
        from insight_core.showcase import export as X
        for u in ("http://localhost:8000/x", "http://10.0.0.2/", "https://box.tail1a2b.ts.net/a", "javascript:alert(1)",
                  "https://youtu.be/abc?si=share"):
            with self.subTest(url=u):
                self.assertTrue(X.hidden(u))
        self.assertFalse(X.hidden("https://example.com/a?simple=1"))
        self.assertEqual(X.source_of("Saved", "https://www.example.com/p"), "example.com")
        self.assertEqual(X.source_of("The Verge", "https://theverge.com/x"), "The Verge")
        got = X._thing({"fields": {"name": {"shown": "N"}, "link": {"shown": "http://162.244.32.61/"},
                                   "home": {"shown": "https://example.com"}}})
        self.assertEqual(got["fields"], {"home": "https://example.com"})   # a link field it would hide: left out

    def test_the_private_track(self):
        self.assertEqual(len(self.plant({"tracks": [{"parent": PRIVATE}]})), 1)
        self.assertEqual(len(self.plant({"x": 1}, name=f"{PRIVATE}.json")), 1)   # its path
        for key in ("name", "description", "header"):
            with self.subTest(key=key):
                self.assertEqual(len(self.plant({"tracks": [{key: f"All of {PRIVATE_NAME.upper()}"}]})), 1)
        self.assertEqual(self.plant({"rows": [{"title": f"{PRIVATE_NAME} in a title"}]}), [])   # words in content

    def test_over_long_titles_and_excerpts(self):
        self.assertEqual(len(self.plant({"rows": [{"title": "t" * 201}]})), 1)
        self.assertEqual(len(self.plant({"rows": [{"excerpt": "e" * 281}]})), 1)
        self.assertEqual(self.plant({"rows": [{"title": "t" * 200, "excerpt": "e" * 280, "url": "u" * 900}]}), [])

    def test_the_command_refuses_on_a_hit(self):
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(os.environ,
                                                                         {"INSIGHT_SHOWCASE_PRIVATE_TRACKS": PRIVATE}):
            self.assertEqual(leak_scan.main([str(self.dir)]), 0)
            (self.dir / "bad.json").write_text(json.dumps({"read_at": 1}))
            self.assertEqual(leak_scan.main([str(self.dir)]), 1)
            (self.dir / "bad.json").write_text(json.dumps({"tracks": [{"name": PRIVATE_NAME}]}))
            self.assertEqual(leak_scan.main([str(self.dir), "--name", PRIVATE_NAME]), 1)


class TheHandshake(unittest.TestCase):
    """run(): READY removed at the start, written after a clean scan; SCAN.json on a hit; deploy.json in the record."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = self.dir / "data"
        self.plant = None

        def fake_export(cur, db_url, out, **kw):
            out.mkdir(parents=True, exist_ok=True)
            (out / "news.json").write_text(json.dumps({"rows": [self.plant or {"title": "fine"}]}))
            if self.fail:
                raise RuntimeError("the database went away")
            return {"built_at": "2026-12-03T12:00:00Z", "counts": {}, "written": {}, "left": dict(self.left), "bytes": 1,
                    "private_names": [PRIVATE_NAME]}
        self.fail = False
        self.left = {}

        @contextlib.contextmanager
        def tx(url):
            yield mock.Mock()
        for p in (mock.patch.object(X, "export", fake_export), mock.patch("insight_core.db.database.transaction", tx)):
            p.start()
            self.addCleanup(p.stop)

    def run_once(self):
        return X.run("postgresql://fixture", out=self.out, private=[PRIVATE])

    def test_clean_writes_ready_and_clears_an_old_scan(self):
        (self.dir / "SCAN.json").write_text("{}")
        got = self.run_once()
        self.assertTrue(got["ok"], got)
        self.assertEqual(json.loads((self.dir / "READY").read_text()), {"built_at": "2026-12-03T12:00:00Z", "files": 1})
        self.assertFalse((self.dir / "SCAN.json").exists())

    def test_nothing_is_published_before_the_first_complete_export(self):
        self.left = {"stories": 3, "entities": 40}       # the first catch-up
        got = self.run_once()
        self.assertTrue(got["ok"], got)
        self.assertIn("waiting", got)
        self.assertFalse((self.dir / "READY").exists())
        self.left = {}                                   # caught up: published, and from then on every clean run
        self.assertTrue(self.run_once()["ok"])
        self.assertTrue((self.dir / "READY").exists() and (self.dir / "COMPLETE").exists())
        self.left = {"stories": 0, "entities": 5}        # a later run with new entities left still publishes
        self.run_once()
        self.assertTrue((self.dir / "READY").exists())

    def test_a_hit_writes_the_scan_and_no_ready(self):
        (self.dir / "READY").write_text("{}")   # an earlier run's
        self.plant = {"title": "x", "read_at": "now", "name": PRIVATE_NAME}
        got = self.run_once()
        self.assertFalse(got["ok"])
        self.assertEqual(got["error"], "leak scan: 2 hits, deploy refused")
        self.assertFalse((self.dir / "READY").exists())
        scan = json.loads((self.dir / "SCAN.json").read_text())
        self.assertEqual((scan["total"], len(scan["hits"])), (2, 2))

    def test_the_scan_keeps_at_most_fifty_hits(self):
        self.plant = {"rows": [{"read_at": n} for n in range(80)]}
        self.run_once()
        scan = json.loads((self.dir / "SCAN.json").read_text())
        self.assertEqual((scan["total"], len(scan["hits"])), (80, X.SCAN_KEPT))

    def test_a_failed_export_leaves_no_ready(self):
        (self.dir / "READY").write_text("{}")
        self.fail = True
        got = self.run_once()
        self.assertFalse(got["ok"])
        self.assertIn("the database went away", got["error"])
        self.assertFalse((self.dir / "READY").exists())

    def test_the_last_deploy_goes_into_the_record(self):
        self.dir.mkdir(exist_ok=True)
        ok = {"ok": True, "at": "2026-12-03T11:05:00Z", "error": None, "built_at": "2026-12-03T11:00:00Z"}
        (self.dir / "deploy.json").write_text(json.dumps(ok))
        got = self.run_once()
        self.assertEqual((got["ok"], got["deploy"]), (True, ok))
        failed = {**ok, "ok": False, "error": "Authentication error [code: 10000]"}
        (self.dir / "deploy.json").write_text(json.dumps(failed))
        got = self.run_once()
        self.assertFalse(got["ok"])
        self.assertEqual(got["error"], "publish failed: Authentication error [code: 10000]")
        self.assertEqual(got["deploy"], failed)
        self.assertTrue((self.dir / "READY").exists())   # the export itself was clean: the next deploy may go


class TheJobIsDue(unittest.TestCase):
    def states(self, **over):
        out = {j: {"job": j, "wanted_at": None, "started_at": NOW, "stage": None, "stage_at": None, "finished_at": NOW,
                   "last": None, "failures": 0} for j in jobs.JOBS}
        for job, fields in over.items():
            out[job].update(fields)
        return out

    def test_off_by_default_and_never_due_while_off(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("INSIGHT_SHOWCASE", None)
            self.assertFalse(X.on())
            self.assertIsNone(jobs.Runner("postgresql://fixture").showcase_every())
            os.environ["INSIGHT_SHOWCASE"] = "off"
            self.assertIsNone(jobs.Runner("postgresql://fixture").showcase_every())
        never = self.states(showcase={"started_at": None, "finished_at": None})
        self.assertIsNone(jobs.due(never, NOW + timedelta(minutes=1), showcase_every=None))

    def test_hourly_while_on(self):
        with mock.patch.dict(os.environ, {"INSIGHT_SHOWCASE": "on"}):
            self.assertEqual(jobs.Runner("postgresql://fixture").showcase_every(), jobs.SHOWCASE_EVERY)
        later = NOW + timedelta(minutes=30)
        self.assertEqual(jobs.due(self.states(showcase={"started_at": None}), later,
                                  showcase_every=jobs.SHOWCASE_EVERY), "showcase")
        self.assertIsNone(jobs.due(self.states(), later, showcase_every=jobs.SHOWCASE_EVERY))
        hour = NOW + timedelta(seconds=jobs.SHOWCASE_EVERY + 1)
        self.assertEqual(jobs.due(self.states(decide={"started_at": hour}), hour,
                                  showcase_every=jobs.SHOWCASE_EVERY), "showcase")

    def test_the_configuration(self):
        with mock.patch.dict(os.environ, {"INSIGHT_SHOWCASE_DIR": "", "INSIGHT_SHOWCASE_PRIVATE_TRACKS": " A , b,"}):
            self.assertEqual(X.folder(), Path("/showcase/data"))
            self.assertEqual(X.private_tracks(), ["a", "b"])


# ---- on the test database: the job runs the real functions, reads only and records its run -----------------------

from insight_core.tests.test_markx_kept_pages import _World  # noqa: E402


class TheJobOnADatabase(_World):
    def setUp(self):
        super().setUp()
        # the reader's News lists the Main feed's sources (scratch sources are outside it)
        self.cur.execute("UPDATE sources SET in_main_digest = true WHERE id = ANY(%s::uuid[])", ([self.source, self.other],))
        self.keep()   # the News view kept, as the jobs keep it (News reads Mark X's story ids from it)
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def counts(self):
        self.cur.execute("""SELECT (SELECT count(*) FROM mx_page_opens), (SELECT count(*) FROM mx_kept_pages),
                                   (SELECT max(built_at) FROM mx_kept_pages), (SELECT count(*) FROM mx_story_samples)""")
        return self.cur.fetchone()

    def test_the_export_reads_only_and_records_its_run(self):
        from insight_core.markx import entity_views
        from insight_core.tests._db import db_url
        before = self.counts()
        env = {"INSIGHT_SHOWCASE_DIR": str(self.dir / "data"), "INSIGHT_SHOWCASE_PRIVATE_TRACKS": ""}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(entity_views, "kept_entity_page", side_effect=AssertionError("an open counted")):
            got = jobs.Jobs(db_url(), clock=lambda: self.now).showcase()
        self.assertTrue(got["ok"], got)
        self.assertEqual(self.counts(), before)          # no open counted, no page kept, no sample offered
        data = self.dir / "data"
        news = json.loads((data / "news.json").read_text())
        self.assertEqual(len(news["rows"]), 2)
        stories = {r["story"] for r in news["rows"]}
        self.assertEqual(stories, {self.s1, self.s2})
        self.assertTrue(all((data / "stories" / f"{s}.json").exists() for s in stories))
        self.assertTrue((data / "entities" / f"{self.widget}.json").exists())
        self.assertTrue((self.dir / "READY").exists())
        last = jobs.state(self.cur)["showcase"]
        self.assertIsNone(last["stage"])
        self.assertTrue(last["last"]["ok"])
        self.assertEqual(last["last"]["hits"], 0)
        self.assertIn("seconds", last["last"])


if __name__ == "__main__":
    unittest.main()
