"""A page's entity book (0186): identity.lazy_book reads only what it is asked and answers as the whole book; the
maker's names are found through migration 0127's indexes; the News page's reads don't grow with the book. Invented
names only; a _test database."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from insight_core.markx import built as B, identity as I, names as N, news, perspectives as P, repo
from insight_core.tests import test_markx_built as built_tests
from insight_core.tests.test_markx_built import D, H
from insight_core.tests.test_markx_folds import read3


class Ents:
    """Entities, aliases and merges written straight to the tables."""

    def ent(self, name, type_="org", maker=None, parent=None, status="provisional", key=None):
        self.cur.execute("""INSERT INTO mx_entities (type, name, key, level, parent, maker, status)
                            VALUES (%s, %s, %s, 'thing', %s, %s, %s) RETURNING id::text""",
                         (type_, name, key or N.key(name), parent, maker, status))
        eid = self.cur.fetchone()[0]
        self.alias(key or N.key(name), eid)
        return eid

    def alias(self, key, eid):
        self.cur.execute("INSERT INTO mx_entity_aliases (key, entity_id, source) VALUES (%s, %s, 'rule') "
                         "ON CONFLICT DO NOTHING", (key, eid))

    def merge(self, frm, to):
        self.cur.execute("INSERT INTO mx_entity_redirects (from_id, to_id, by, automatic) VALUES (%s, %s, 'test', true)",
                         (frm, to))

    def pad(self, n):
        """n more entities nobody names (the rest of a big book)."""
        self.cur.execute("""INSERT INTO mx_entities (type, name, key, level, status)
                            SELECT 'org', 'Filler ' || i, 'filler ' || i, 'thing', 'provisional'
                              FROM generate_series(1, %s) i""", (n,))
        self.cur.execute("""INSERT INTO mx_entity_aliases (key, entity_id, source)
                            SELECT key, id, 'rule' FROM mx_entities WHERE key LIKE 'filler %%' ON CONFLICT DO NOTHING""")


class APagesBook(Ents, built_tests.Stored):
    """identity.lazy_book answers what load_book answers, by id and by key, reading only what it is asked."""

    def setUp(self):
        super().setUp()
        self.acme = self.ent("Acme Labs")
        self.acme2 = self.ent("ACME")                         # merged into Acme Labs
        self.merge(self.acme2, self.acme)
        self.alias("acme-ai", self.acme2)                      # an alias of the merged one: Acme Labs' name too
        self.nimbus = self.ent("Nimbus 5", "model", maker="Acme")
        self.zeta = self.ent("Zeta Café", "person")
        self.orbit = self.ent("Orbit", "product", maker="Zeta Café")   # makes Zeta Café a maker
        self.lone = self.ent("Lone Widget", "product")
        v51 = self.ent("Nimbus 5.1", "model", parent=self.nimbus)
        self.cur.execute("UPDATE mx_entities SET level = 'version', version = '5.1' WHERE id = %s", (v51,))
        self.ent("Acme Labs Widget", "product", parent=self.acme2)
        self.pad(50)

    def test_it_answers_as_the_whole_book(self):
        whole, page = I.load_book(self.cur, counts=False), I.lazy_book(self.cur)
        ids = list(whole.ents) + ["00000000-0000-4000-8000-00000000dead"]
        for eid in ids:
            self.assertEqual((page.root(eid), page.label(eid), eid in page.ents), (whole.root(eid), whole.label(eid),
                                                                                eid in whole.ents), eid)
        for k in list(whole.alias) + ["nobody", ""]:
            self.assertEqual(page.by_key(k), whole.by_key(k), k)
        self.assertEqual(page.maker_roots(), whole.maker_roots())
        self.assertEqual(page.cluster(self.acme), whole.cluster(self.acme))
        keep = lambda r: r in (self.acme, self.zeta)           # noqa: E731
        fw, fp = whole.name_forms(keep), page.name_forms(keep)
        for r in ids:
            self.assertEqual(fp.of(r), fw.of(r), r)
        for f in {f for r in ids for f in fw.of(r)} | {"acmeai", "zetacafé", "nobody", ""}:
            self.assertEqual(fp.roots(f), fw.roots(f), f)
        self.assertEqual(fw.roots("acmeai"), {self.acme})     # an alias of a merged entity names the cluster
        # what the entity page, the queue, research and Discover's originals ask of it
        whole = I.load_book(self.cur)
        for r in ids:
            self.assertEqual((page.alias_keys(r), page.with_parent_in(r), page.etype(r), page.subject.get(r, 0),
                              r in page.version_parents(), page.kids().get(r, [])),
                             (whole.alias_keys(r), whole.with_parent_in(r), whole.etype(r), whole.subject.get(r, 0),
                              r in whole.version_parents(), whole.kids().get(r, [])), r)
        for k in ("acme labs", "acme", "nimbus 5", "zeta café", "zeta", "acme labs widget", "100% acme_", ""):
            self.assertEqual((page.first_with_key(k), page.keys_around(k), page.families().get(k, [])),
                             (whole.first_with_key(k), whole.keys_around(k), whole.families().get(k, [])), k)
        for forms in (["acmelabs"], ["acme", "zetacaf"], ["nobody"]):
            self.assertEqual(page.by_squashed_key(forms), whole.by_squashed_key(forms), forms)

    def test_the_maker_found_by_the_names_is_the_same(self):
        whole, page = P.Makers(I.load_book(self.cur, counts=False), {}), P.Makers(I.lazy_book(self.cur), {})
        for owner in ("acme", "@acme_ai", "acmelabs", "zetacafe", "zeta_café", "orbit", "nimbus5", "nobody", ""):
            self.assertEqual(page.of_owner(owner), whole.of_owner(owner), owner)
        self.assertEqual(whole.of_owner("@acme_ai"), self.acme)
        for o in ("acme", "acme-ai", "zetacafé"):
            for mk in (self.acme, self.zeta, self.lone):
                self.assertEqual(page.is_maker(o, mk), whole.is_maker(o, mk), (o, mk))
        self.assertEqual(page.ancestors(self.nimbus), whole.ancestors(self.nimbus))

    def named(self, post, *eids):
        """`post`'s current reading names `eids` (mentions 0, 1, ...)."""
        from insight_core.markx import tasks
        with self.conn.transaction():
            task_id, _ = tasks.entities_task(self.cur, post)
            cid = repo.add_call(self.cur, task_id=task_id, executor="claude-code", model="haiku", valid=True,
                                answer={"entities": []})
            repo.add_mentions(self.cur, post_id=post, guide="ent-v3", call_id=cid, mentions=[
                {"span": f"name {i}", "name": f"name {i}", "name_key": f"name {i}", "type": "product",
                 "role": "subject", "maker": None, "family": None, "version": None, "variant": None, "size": None,
                 "build": None} for i in range(len(eids))])
            for i, eid in enumerate(eids):
                self.cur.execute("UPDATE mx_mentions SET entity_id = %s WHERE post_id = %s AND n = %s", (eid, post, i))

    def test_the_roots_named_now_are_the_whole_books(self):
        """v10.48: a page's book asks which roots are named by each entity once (DISTINCT), not every mention row;
        a mention pinned to another entity names its pin, never its own."""
        from insight_core.markx import entity_views as EV
        a, b = self.post(title="Acme Labs ships"), self.post(title="Orbit ships")
        self.named(a, self.acme2, self.nimbus)          # a merged one names its root
        self.named(b, self.lone, self.orbit)
        self.cur.execute("INSERT INTO mx_entity_pins (post_id, guide, n, entity_id) VALUES (%s, 'ent-v3', 0, %s)",
                         (b, self.zeta))                # Lone Widget's only mention is Zeta Café's
        whole, page = I.load_book(self.cur, counts=False), I.lazy_book(self.cur)
        roots = sorted({whole.root(e) for e in whole.ents})
        want = {r for r in EV.named_now(self.cur, whole) if r in roots}
        got = EV.named_now(self.cur, page)
        got.want(roots)                                 # all at once, as Discover's worlds ask (rabbit_hole)
        page_named = {r for r in roots if r in got}
        self.assertEqual(page_named, want)
        self.assertEqual(want, {self.acme, self.nimbus, self.zeta, self.orbit})

    def test_published_edges_read_their_ends_at_once(self):
        """v10.55: an entity page's published-by / published ends are read in one go, whatever their number (one read
        an end was ~2,800 reads on a big page), answer as the whole book does, and are read once a page."""
        from insight_core.markx import entity_views as EV
        doc = self.ent("Acme Paper", "document")
        ends = [self.ent(f"Writer {i}", "person") for i in range(30)]
        for e in ends:
            self.cur.execute("""INSERT INTO mx_connections (a, a_kind, b, b_kind, relation, rule, evidence)
                                VALUES (%s, 'entity', %s, 'entity', 'published', 'test', '{}'::jsonb)""", (e, doc))
        post = self.post(title="Acme Paper by writers")
        self.named(post, doc, *ends[:20])                   # ten writers no current reading names: not shown
        whole = I.load_book(self.cur, counts=False)
        want = EV.published_edges(self.cur, whole, {doc})
        page = I.lazy_book(self.cur)
        with mock.patch.object(I, "read_ents", wraps=I.read_ents) as reads, \
                mock.patch.object(EV, "_names_now", wraps=EV._names_now) as names:
            got = EV.published_edges(self.cur, page, {doc})
            again = EV.published_edges(self.cur, page, {doc})
        self.assertEqual(got, want)
        self.assertEqual(sorted(got[0]), sorted(ends[:20]))
        self.assertEqual(again, got)
        self.assertLessEqual(reads.call_count, 2, "the ends' entities read at once")
        self.assertEqual(names.call_count, 1, "whether they are named, asked at once; the second ask reads nothing")

    def test_it_cannot_be_walked(self):
        page = I.lazy_book(self.cur)
        for walk in (lambda: list(page.ents), lambda: page.alias.items(), lambda: len(page.ents)):
            with self.assertRaises(TypeError):
                walk()

    def test_squash_is_the_same_in_postgres(self):
        """names.SQUASH_SQL (migration 0127's index expression) gives names.squash's answer."""
        keys = ["Acme Labs", "acme-ai", "zeta café", "deep_seek v3.1", "c++ / c#", "Ünïcødé ТЕСТ тест", "日本語 モデル",
                "한국어", "x y", ""]
        self.cur.execute(f"SELECT key, {N.SQUASH_SQL} FROM unnest(%s::text[]) AS t(key)", (keys,))
        self.assertEqual(dict(self.cur.fetchall()), {k: N.squash(k) for k in keys})
        for idx in ("mx_entity_aliases_squash_idx", "mx_entities_squash_idx"):
            self.cur.execute("SELECT pg_get_indexdef(%s::regclass)", (idx,))
            self.assertIn(N.SQUASH, self.cur.fetchone()[0])


class TheNewsPageReadsWhatItShows(Ents, built_tests.Stored):
    """The News page reads the entities its rows name, never the whole book: its reads don't grow with the book."""

    def page_reads(self, now):
        """news.page with the whole-book read forbidden; -> (the page, the entity rows read)."""
        got = {"rows": 0}
        read = I.read_ents

        def counted(cur, b, ids=None):
            before = len(dict(b.ents)) if not isinstance(b.ents, I._Reads) else 0
            read(cur, b, ids)
            got["rows"] += len(dict.keys(b.ents)) - before

        with mock.patch.object(I, "load_book", side_effect=AssertionError("the whole book")), \
                mock.patch.object(I, "read_ents", counted):
            page = news.page(self.cur, now=now)
        return page, got["rows"]

    def test_its_reads_dont_grow_with_the_book(self):
        now = datetime.now(timezone.utc)
        acme = self.ent("Acme")
        a = self.post(title="Acme releases Widget 5", at=now - 2 * H, links=[("https://acme.example/w5", "post")])
        b = self.post(title="Widget 5 is out", at=now - H, source=self.other, links=[("https://acme.example/w5", "post")])
        sid = self.story(a, b, at=now - 2 * H)
        for p in (a, b):
            self.read(p, read3(origin="maker"))
            self.subject(p, "Widget 5")
        self.cur.execute("""INSERT INTO mx_entity_surges (entity_id, day, voices, posts, rule, evidence)
                            VALUES (%s, %s, 2, 2, 'test', jsonb_build_object('posts', jsonb_build_array(%s::text)))""",
                         (acme, now.date(), a))
        repo.add_news_rows(self.cur, self.run, [{"id": a, "first_at": now - 2 * H, "voices": 2, "reports": 2,
                                                  "shares": 0, "mentions": 0, "score": 5, "tag": "NEW",
                                                  "posts": [{"post_id": p, "role": "report", "story": sid}
                                                            for p in (a, b)]}])
        repo.finish_run(self.cur, self.run, counts={})
        self.pad(20)
        small, small_reads = self.page_reads(now)
        self.pad(2000)
        big, big_reads = self.page_reads(now)
        self.assertEqual(big, small)
        self.assertEqual(big_reads, small_reads)
        self.assertLess(big_reads, 20)
        self.assertEqual([s["name"] for s in small["items"][0]["surging"]], ["Acme"])


class _Counting:
    """A cursor that counts its queries."""

    def __init__(self, cur):
        self._cur, self.n = cur, 0

    def execute(self, *a, **k):
        self.n += 1
        return self._cur.execute(*a, **k)

    def __getattr__(self, name):
        return getattr(self._cur, name)


class TheNewsPageQueriesDontGrowWithItsRows(Ents, built_tests.Stored):
    """The News page asks the same number of queries for 2 rows as for 6, in both views: names, owners and makers are
    read ahead (Makers.prepare), the rows' headline answers in two."""

    def rows(self, n, now):
        run = repo.start_run(self.cur, code_version="test", config={})
        rows = []
        for i in range(n):
            a = self.post(title=f"Gadget {i} launched", at=now - (i + 2) * H,
                          links=[(f"https://maker{i}.example/gadget-{i}", "post")])
            b = self.post(title=f"Gadget {i} is out", at=now - (i + 1) * H, source=self.other,
                          links=[(f"https://maker{i}.example/gadget-{i}", "post"), (f"https://x.com/maker{i}/status/1", "x")])
            sid = self.story(a, b, at=now - (i + 2) * H)
            for p in (a, b):
                self.subject(p, f"Gadget {i}")
            rows.append({"id": a, "first_at": now - (i + 2) * H, "voices": 2, "reports": 2, "shares": 0, "mentions": 0,
                         "score": 5 + i, "tag": ("NEW", "SAME")[i % 2],
                         "posts": [{"post_id": p, "role": "report", "story": sid} for p in (a, b)]})
        repo.add_news_rows(self.cur, run, rows)
        repo.finish_run(self.cur, run, counts={})

    def queries(self, now, only_differences):
        c = _Counting(self.cur)
        got = news.page(c, now=now, only_differences=only_differences)
        return c.n, got

    def test_two_rows_or_six(self):
        now = datetime.now(timezone.utc)
        self.ent("Maker 1")
        self.rows(2, now)
        few = [self.queries(now, view) for view in (True, False)]
        self.rows(6, now + timedelta(seconds=1))
        many = [self.queries(now, view) for view in (True, False)]
        self.assertEqual([len(p["items"]) for _n, p in few + many], [1, 2, 3, 6])
        self.assertEqual([n for n, _p in few], [n for n, _p in many])


class TheEntityPageReadsWhatItShows(Ents, built_tests.Stored):
    """The entity page asks the book for its cluster, versions, components, maker candidates and names: no whole-book
    read, and its entity reads don't grow with the book."""

    def test_its_reads_dont_grow_with_the_book(self):
        from insight_core.markx import entity_views as EV
        now = datetime.now(timezone.utc)
        acme = self.ent("Acme")
        posts = [self.post(title=f"Widget 5 news {i}", at=now - i * H, source=(self.source, self.other)[i % 2])
                 for i in range(1, 4)]
        for p in posts:
            self.subject(p, "Widget 5")
        self.cur.execute("SELECT id::text FROM mx_entities WHERE key = 'widget 5'")
        widget = self.cur.fetchone()[0]
        self.cur.execute("UPDATE mx_entities SET maker = 'Acme' WHERE id = %s", (widget,))
        v51 = self.ent("Widget 5.1", "model", parent=widget)
        self.cur.execute("UPDATE mx_entities SET level = 'version', version = '5.1' WHERE id = %s", (v51,))
        dup = self.ent("Widget Five", "model")
        self.merge(dup, widget)

        def page():
            got = {"rows": 0}
            read = I.read_ents

            def counted(cur, b, ids=None):
                before = len(b.ents)
                read(cur, b, ids)
                got["rows"] += len(b.ents) - before

            with mock.patch.object(I, "load_book", side_effect=AssertionError("the whole book")), \
                    mock.patch.object(I, "read_ents", counted):
                out = [EV.entity_page(self.cur, e, now=now) for e in (widget, dup, acme)]
            return out, got["rows"]

        self.pad(20)
        small, small_reads = page()
        self.pad(2000)
        big, big_reads = page()
        self.assertEqual(big, small)
        self.assertEqual(big_reads, small_reads)
        self.assertLess(big_reads, 40)
        self.assertTrue(small[1]["redirected"])
        self.assertEqual(small[0]["entity"]["id"], widget)


class CameTrueReadsTheConnectedStories(built_tests.Stored):
    """Only a judged connection links a leak story to its release: built.build reads the stories connected to the
    viewed ones, not every typed story of the window."""

    def test_an_unconnected_story_of_the_window_is_not_read(self):
        now = datetime.now(timezone.utc)
        l1 = self.post(title="Widget 5 leaked", at=now - 5 * D)
        l2 = self.post(title="Rumour: Widget 5", at=now - 5 * D + H, source=self.other)
        r1 = self.post(title="Acme releases Widget 5", at=now - D, source=self.other)
        r2 = self.post(title="Widget 5 is out", at=now - D + H)
        o1 = self.post(title="Gizmo 2 leaked", at=now - 3 * D)
        o2 = self.post(title="Gizmo 2 rumour", at=now - 3 * D + H, source=self.other)
        leak, rel, other = self.story(l1, l2, at=now - 5 * D), self.story(r1, r2, at=now - D), self.story(o1, o2, at=now - 3 * D)
        for p in (l1, l2, o1, o2):
            self.read(p, read3(event_type="leak_rumour"))
        for p in (r1, r2):
            self.read(p, read3())
        repo.open_connection(self.cur, a_kind="story", a=leak, b_kind="story", b=rel, relation="development",
                             run_id=self.run, p=0.8, rule="test")
        loaded = []
        load = B._load

        def recorded(cur, ids):
            loaded.extend(ids)
            return load(cur, ids)

        with mock.patch.object(B, "_load", recorded):
            got = B.build(self.cur, [rel])
        self.assertEqual([x["story"] for x in got[rel]["leaked_before"]], [leak])
        self.assertIn(leak, loaded)
        self.assertNotIn(other, loaded)                  # typed, in the window, but connected to nothing viewed


for _cls in (APagesBook, TheNewsPageReadsWhatItShows, TheNewsPageQueriesDontGrowWithItsRows, TheEntityPageReadsWhatItShows, CameTrueReadsTheConnectedStories):
    for _name in [n for n in dir(built_tests.Stored) if n.startswith("test")]:   # the seeding base's tests: its module
        setattr(_cls, _name, None)
del _cls, _name


if __name__ == "__main__":
    unittest.main()
