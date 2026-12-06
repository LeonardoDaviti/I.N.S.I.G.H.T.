"""0305 (Stealth v10.68): rows dated right, the right post called original, the right person credited.

Fixed clock times read as dates; midnight in a stated zone is a date; a re-fetch never moves an exact date later; Mark
X orders by the published time (a date alone never before a timed post of its day); the maker's own post is the
original; a sheet credits a repost's writer; Connected places linked posts by time. Invented names and sources; DB
tests on scratch sources of a _test database."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import psycopg

from insight_core.db.repo_post_refs import placed
from insight_core.db.repo_posts import PostDraft, PostsRepository, published_precision, with_fixed_clock
from insight_core.markx import built as B, pairing, perspective_views as V, perspectives as P
from insight_core.tests._db import db_url, delete_scratch_sources, insert_scratch_source, requires_test_db
from insight_core.utils.story_rules import fixed_clock

UTC = timezone.utc
D0 = datetime(2026, 11, 2, tzinfo=UTC)
H = timedelta(hours=1)
DAY = timedelta(days=1)
LONG = ("Acme released Nimbus 5 today, a model with 400 billion parameters, open weights under a permissive licence "
        "and a context of one million tokens, priced at two dollars per million input tokens for every developer.")


def at(day: int, h: int, m: int = 0, s: int = 0) -> datetime:
    return D0 + day * DAY + timedelta(hours=h, minutes=m, seconds=s)


class FixedClock(unittest.TestCase):
    def test_a_source_whose_dates_share_one_clock_time_gives_dates(self):
        self.assertEqual(fixed_clock([at(n, 8) for n in range(8)]), {(8, 0, 0, 0)})
        self.assertEqual(fixed_clock([at(n, 12) for n in range(4)]), {(12, 0, 0, 0)}, "four are enough")
        self.assertEqual(fixed_clock([at(n, 12) for n in range(3)]), set(), "three are not")

    def test_summer_time_moves_the_clock_by_an_hour_and_it_is_still_one_clock(self):
        got = fixed_clock([at(n, 5) for n in range(6)] + [at(n, 4) for n in range(6, 9)])
        self.assertEqual(got, {(4, 0, 0, 0), (5, 0, 0, 0)})

    def test_times_of_day_and_midnight_dates_give_no_clock(self):
        real = [at(0, 9, 14, 3), at(1, 13, 0), at(1, 17, 22, 41), at(2, 8, 0), at(3, 21, 5, 9), at(4, 11, 0)]
        self.assertEqual(fixed_clock(real), set(), "round hours now and then are times")
        self.assertEqual(fixed_clock([at(n, 0) for n in range(10)]), set(), "midnight UTC is a date already")
        mostly = [at(n, 14) for n in range(5)] + [at(5, 9, 51, 3), at(6, 17, 9, 51), at(7, 14, 1), at(8, 2, 7, 33)]
        self.assertEqual(fixed_clock(mostly), set(), "5 of 9 is under the share")
        self.assertEqual(fixed_clock(mostly[:8]), {(14, 0, 0, 0)}, "5 of 8 is over it")

    def test_midnight_in_the_stated_zone_is_a_date(self):
        pst = timezone(timedelta(hours=-8))
        self.assertEqual(published_precision({"date": datetime(2026, 11, 16, 0, 0, tzinfo=pst)}), "date")
        self.assertEqual(published_precision({"date": datetime(2026, 11, 16, 0, 0, 1, tzinfo=pst)}), "exact")
        self.assertEqual(published_precision({"date": datetime(2026, 11, 16, 8, 0, tzinfo=UTC)}), "exact")
        self.assertEqual(published_precision({"date": datetime(2026, 11, 16, 0, 0, tzinfo=pst),
                                              "date_precision": "exact"}), "exact", "a kind that says so")

    def test_a_draft_at_the_clock_is_a_date_others_stay(self):
        clocks = frozenset({(8, 0, 0, 0)})
        self.assertEqual(published_precision(with_fixed_clock({"date": at(9, 8)}, clocks)), "date")
        other = {"date": at(9, 8, 0, 1)}
        self.assertIs(with_fixed_clock(other, clocks), other)


@requires_test_db
class StoredDates(unittest.TestCase):
    def setUp(self):
        self.url = db_url()
        self.repo = PostsRepository(self.url)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            self.source = insert_scratch_source(cur)
            conn.commit()
        self.addCleanup(self._clean)

    def _clean(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            conn.commit()

    @staticmethod
    def post(n: int, date: datetime, **more) -> dict:
        return {"url": f"https://example.org/blog/post-{n}", "title": f"Post {n}", "content": f"Body {n}.",
                "date": date, "media_urls": [], "categories": [], "metadata": {}, **more}

    def save(self, *posts) -> None:
        with psycopg.connect(self.url) as conn:
            self.repo.save_batch(conn, [PostDraft(self.source, p) for p in posts])

    def stored(self, n: int):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT published_at, published_precision, metadata FROM posts WHERE url = %s",
                        (f"https://example.org/blog/post-{n}",))
            return cur.fetchone()

    def test_a_feed_at_one_clock_time_is_saved_as_dates_and_a_real_time_stays_exact(self):
        self.save(*[self.post(n, at(n, 8)) for n in range(6)], self.post(6, at(6, 15, 42, 7)))
        self.assertEqual([self.stored(n)[1] for n in range(7)], ["date"] * 6 + ["exact"])
        self.assertEqual(self.stored(0)[0], at(0, 8), "the time itself is kept")
        self.save(self.post(7, at(7, 8)))                 # one new item, the rest stored: the stored half decides
        self.assertEqual(self.stored(7)[1], "date")
        self.save(*[self.post(n, at(n, 8)) for n in range(6)])   # read again: nothing moves
        self.assertEqual([self.stored(n)[1] for n in range(6)], ["date"] * 6)

    def test_a_refetch_never_moves_an_exact_date_later_and_keeps_the_later_one_as_modified(self):
        self.save(self.post(1, at(0, 14, 11, 25)))
        self.save(self.post(1, at(0, 16, 8, 6)))          # the feed re-stamped it
        got = self.stored(1)
        self.assertEqual(got[:2], (at(0, 14, 11, 25), "exact"))
        self.assertEqual(datetime.fromisoformat(got[2]["modified"]), at(0, 16, 8, 6))
        self.save(self.post(1, at(0, 13, 2, 1)))          # an earlier exact date is taken
        self.assertEqual(self.stored(1)[:2], (at(0, 13, 2, 1), "exact"))
        self.save(self.post(1, at(0, 0)))                 # a date alone never replaces a time
        self.assertEqual(self.stored(1)[:2], (at(0, 13, 2, 1), "exact"))

    def test_a_better_date_replaces_a_date_alone(self):
        self.save(self.post(2, at(0, 0)))
        self.assertEqual(self.stored(2)[1], "date")
        self.save(self.post(2, at(0, 9, 30, 12)))
        self.assertEqual(self.stored(2)[:2], (at(0, 9, 30, 12), "exact"))

    def test_the_repair_marks_a_stored_fixed_clock_once(self):
        from insight_core.scripts import mark_fixed_clocks
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:   # stored before the rule: one by one, "exact"
            for n in range(5):
                self.repo.upsert_post(cur, self.post(n, at(n, 12), date_precision="exact"), self.source)
            conn.commit()
        with psycopg.connect(self.url) as conn:
            dry = mark_fixed_clocks.run(conn, dry_run=True)
        mine = [s for s in dry["sources"] if s["source"] == self.source]
        self.assertEqual((mine[0]["posts"], mine[0]["clocks"]), (5, ["12:00:00"]))
        self.assertEqual(self.stored(0)[1], "exact", "a preview writes nothing")
        with psycopg.connect(self.url) as conn:
            mark_fixed_clocks.run(conn, dry_run=False)
        self.assertEqual([self.stored(n)[1] for n in range(5)], ["date"] * 5)
        self.assertEqual(self.stored(0)[2]["precision_was"], "exact")
        with psycopg.connect(self.url) as conn:
            again = mark_fixed_clocks.run(conn, dry_run=False)
        self.assertEqual([s for s in again["sources"] if s["source"] == self.source], [], "once")


def member(pid, src, t, title="", text="", *, kind="telegram", published=None, precision=None, url=None, links=(),
           name=None, by=None):
    return P.Member(id=pid, src=src, src_name=name or f"Feed {src}", kind=kind, at=t, published=published,
                    title=title, text=text, url=url or f"https://example.org/{pid}", nurl=None, links=list(links),
                    precision=precision, by=by)


class PublishedOrder(unittest.TestCase):
    def test_the_published_time_never_the_time_it_was_surfaced(self):
        late = member("a", "s1", at(3, 9), "Nimbus 5", LONG, published=at(1, 10))    # surfaced two days late
        b = member("b", "s2", at(1, 12), "Nimbus 5 take", "Thoughts. " + LONG.replace("Acme", "the maker"),
                   published=at(1, 12))
        st = P.Story(["b", "a"], {"a": late, "b": b})
        self.assertEqual(st.ids, ["a", "b"])
        self.assertEqual(P.pub(late), at(1, 10))

    def test_a_date_alone_never_comes_before_a_timed_post_of_its_day(self):
        d = member("d", "s1", at(1, 8), "Nimbus 5", LONG, published=at(1, 8), precision="date")
        t = member("t", "s2", at(1, 17), "Nimbus 5 out", "News. " + LONG.replace("Acme", "they"), published=at(1, 17))
        y = member("y", "s3", at(0, 23), "Nimbus 5 soon", "Rumour. " + LONG.replace("Acme", "a lab"),
                   published=at(0, 23))
        st = P.Story(["d", "t", "y"], {"d": d, "t": t, "y": y})
        self.assertEqual(st.ids, ["y", "t", "d"])
        self.assertFalse(P.before(t, d))
        self.assertFalse(P.before(d, t))
        self.assertTrue(P.before(y, d))
        self.assertEqual(pairing.span(at(1, 8), "date"), (at(1, 0), at(2, 0) - timedelta(microseconds=1)))
        self.assertEqual(pairing.span(at(1, 8), "exact"), (at(1, 8), at(1, 8)))

    def test_the_release_is_its_timed_post_and_a_launch_day_leak_stays(self):
        posts = [B.Post(id="d", source="s1", at=at(1, 0), event_type="model_release", precision="date"),
                 B.Post(id="r", source="s2", at=at(1, 17), event_type="model_release"),
                 B.Post(id="l", source="s3", at=at(1, 9), event_type="leak_rumour")]
        self.assertEqual(B.release_at(posts), at(1, 17))
        self.assertEqual([x["post"] for x in B.leaks_inside(posts)], ["l"])
        only_date = [posts[0], posts[2]]
        self.assertEqual(B.release_at(only_date), at(1, 0))
        self.assertEqual(B.leaks_inside(only_date), [], "a leak the same day as a date alone: not surely before")


def makers():
    from insight_core.markx import identity as I, names as N
    b = I.Book()
    for eid, name, type_, maker in (("e1", "Acme", "org", None), ("e2", "Nimbus 5", "model", "Acme")):
        b.ents[eid] = I.Ent(eid, type_, name, N.key(name), "thing", None, maker)
        b.alias[N.key(name)] = eid
    return b


class TheOriginal(unittest.TestCase):
    def mk(self, ids):
        return P.Makers(makers(), {i: [{"role": "subject", "type": "model", "maker": "Acme", "entity_id": "e2",
                                        "name": "Nimbus 5"}] for i in ids})

    def test_the_makers_own_post_wins_over_an_earlier_aggregator_carrying_its_page(self):
        page = "https://acme.example/blog/nimbus-5"
        hn = member("h", "hn", at(1, 9), "Nimbus 5 (acme.example)", LONG, kind="hn", url=page, published=at(1, 9))
        own = member("o", "s1", at(1, 10), "We release Nimbus 5", "Today we ship it. " + LONG, kind="x",
                     url="https://x.com/acme/status/1", name="Acme", published=at(1, 10))
        take = member("t", "s3", at(1, 11), "Nimbus 5 benchmarks", "Scores. " + LONG.replace("Acme", "the lab"),
                      published=at(1, 11))
        st = P.Story(["h", "o", "t"], {"h": hn, "o": own, "t": take}, self.mk(["h", "o", "t"]))
        self.assertEqual(st.found()[0], ("o", "maker"))
        self.assertEqual(B.original(st), {"post": "o", "how": "maker"})
        self.assertEqual((st.ref, st.ref_is_original), ("o", True))
        self.assertTrue(st.is_before("h"), "the aggregator came before the original")
        self.assertIn("[the maker's own account or staff]", st.context())

    def test_the_sheet_takes_haikus_original_before_the_earliest_report(self):
        self.assertEqual(P.chosen_original("c", ["h"], "e"), ("c", True))
        self.assertEqual(P.chosen_original(None, ["h"], "e"), ("h", True))
        self.assertEqual(P.chosen_original(None, [], "e"), ("e", False))


class Credit(unittest.TestCase):
    def test_a_repost_is_credited_to_its_writer_in_the_sheet(self):
        a = member("a", "s1", at(1, 9), "Nimbus 5", LONG, published=at(1, 9))
        r = member("r", "s2", at(1, 10), "RT", "A sharp take on it: the price war starts here. " + LONG,
                   kind="x", name="Famous Scientist", by="@someone_else", published=at(1, 10))
        st = P.Story(["a", "r"], {"a": a, "r": r})
        fin = {st.mid("a"): {"label": "original", "by": "haiku", "facts": [], "claims": []},
               st.mid("r"): {"label": "opinion", "by": "haiku", "point": "the price war starts", "facts": [],
                             "claims": [{"claim": "prices fall", "span": "price war"}]}}
        sheet = P.build_sheet(st, fin, None)
        self.assertEqual(sheet["opinions"][0]["source"], "@someone_else")
        self.assertEqual(sheet["claims"][0]["source"], "@someone_else")
        self.assertEqual(sheet["original"]["source"], "Feed s1")

    def test_a_stored_sheet_is_read_with_bylines_its_code_original_and_published_time(self):
        posts = {"a": member("a", "s1", at(1, 19, 14, 57), "Nimbus 5", LONG, published=at(1, 17, 20, 53)),
                 "o": member("o", "s2", at(1, 18), "We release Nimbus 5", LONG, name="Acme", published=at(1, 16)),
                 "r": member("r", "s3", at(1, 20), "RT", "take", name="Famous Scientist", published=at(1, 20))}
        stored = {"original": {"post": "a", "is_original": False, "source": "Feed s1", "at": at(1, 19, 14, 57).isoformat(),
                               "title": "Nimbus 5", "text": "", "also": []},
                  "new_facts": [{"fact": "400B", "posts": ["a", "r"], "sources": ["Feed s1", "Famous Scientist"]}],
                  "opinions": [{"point": "p", "post": "r", "source": "Famous Scientist"}],
                  "claims": [], "related": [], "before": {"facts": [], "claims": []}}
        bys = {"r": {"author": "@someone_else", "via": "Famous Scientist"}, "a": {"author": None, "via": "Feed s1"}}
        got = V.read_sheet(stored, posts, bys, {}, "o")
        self.assertEqual((got["original"]["post"], got["original"]["is_original"], got["original"]["source"]),
                         ("o", True, "Acme"))
        self.assertEqual(got["original"]["at"], at(1, 16).isoformat())
        self.assertEqual(got["opinions"][0]["source"], "@someone_else")
        self.assertEqual(got["new_facts"][0]["sources"], ["Feed s1", "@someone_else"])
        same = V.read_sheet(stored, posts, bys, {}, None)
        self.assertEqual((same["original"]["post"], same["original"]["at"]), ("a", at(1, 17, 20, 53).isoformat()),
                         "no original found: the stored one, at its published time")
        haiku = V.read_sheet(stored, posts, bys, {"r": {"label": "original", "by": "haiku"}}, None)
        self.assertEqual(haiku["original"]["post"], "r")


class Connected(unittest.TestCase):
    @staticmethod
    def row(pid, t, precision=None):
        return {"post_id": pid, "_at": t, "_precision": precision}

    def test_each_linked_post_is_placed_by_time_and_once(self):
        me = at(2, 12)
        links = [self.row("old", at(1, 9)), self.row("update", at(3, 9)), self.row("both", at(1, 8))]
        linkers = [self.row("reply", at(2, 15)), self.row("both", at(1, 8)), self.row("ancestor", at(0, 9))]
        earlier, later = placed(links, linkers, me, "exact")
        self.assertEqual([r["post_id"] for r in earlier], ["old", "both", "ancestor"])
        self.assertEqual([r["post_id"] for r in later], ["reply", "update"])
        self.assertNotIn("_at", earlier[0])

    def test_a_date_alone_the_same_day_is_placed_by_the_links_direction(self):
        earlier, later = placed([self.row("a", at(2, 0), "date")], [self.row("b", at(2, 0), "date")], at(2, 12), "exact")
        self.assertEqual(([r["post_id"] for r in earlier], [r["post_id"] for r in later]), (["a"], ["b"]))


if __name__ == "__main__":
    unittest.main()
