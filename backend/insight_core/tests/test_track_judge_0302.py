"""The track judge, one track a call (0302): a lease's track questions carry their track (`group`), the worker never
asks two tracks in one call (scripts/tests/test_markx_worker.py reproduces the bleed); track-v4 / track-check-v3
answers name the track they judged, and another track's name is refused; the repair reask_track_outs asks the outs
since 2026-11-23 again under them, the old verdict kept until the new answer. Invented tracks and posts; DB tests on a
_test database."""
from __future__ import annotations

import unittest
import uuid
from datetime import datetime, timedelta, timezone

from insight_core.markx import api, schemas, tracks, validate
from insight_core.services import data_repairs
from insight_core.tests.test_markx_tracks import ITS_TRACK, _Tracks, unit, verdict

NOW = datetime.now(timezone.utc)


def question(name="Security news", belongs="breaches, vulnerabilities and attacks on companies and their users"):
    """A track question as tracks.track_input writes it."""
    return (f"TRACK: {name}\nBelongs: {belongs}" + validate.POST_MARK
            + "Platform: rss | Source: Example Blog\nTitle: Acme Widgets confirms a breach\n"
              "Text: Acme Widgets said attackers copied customer records from its support portal last week.")


def answer(track="Security news", inside=False, **kw):
    a = {"id": "x", "track": track, "subject": "Acme Widgets breach of customer records", "fits": inside,
         "matches": "breaches, vulnerabilities and attacks" if inside else None, "excluded": None, "in": inside,
         "confidence": 0.8, "subtopic": None, "why": "Acme Widgets breach of its support portal."}
    return {**a, **kw}


class Echo(unittest.TestCase):
    """The echo guard: the answer names its own question's track."""

    def test_the_guides_and_their_schema(self):
        self.assertEqual(schemas.KINDS["track"].guide, "track-v4")
        self.assertEqual(tracks.CHECK_GUIDE, "track-check-v3")
        for g in ("track-v4", "track-check-v3"):
            self.assertEqual(schemas.schema_for("track", g)["required"][0], "track")
            self.assertIn("`track`", schemas.guide_body(g))
        for g in ("track-v3", "track-check-v2", "track-v2", "track-v1", "track-check-v1"):   # still answered
            self.assertNotIn("track", schemas.schema_for("track", g)["required"], g)
            self.assertEqual(schemas.guide_ids()[g], "track")

    def test_another_tracks_name_is_refused(self):
        """The production case: a security question answered "not a DIY or local AI build for the 3D track"."""
        for guide in ("track-v4", "track-check-v3"):
            with self.subTest(guide=guide):
                err = validate.check("track", answer("Cool 3D Projects"), question(), guide)[1]
                self.assertTrue(err and err.startswith("track:"), err)
                self.assertIn("Security news", err)

    def test_its_own_name_passes_case_spacing_and_punctuation_aside(self):
        for name in ("Security news", "security NEWS", " Security  news. ", "TRACK: Security news", "Security-news"):
            with self.subTest(name=name):
                self.assertIsNone(validate.check("track", answer(name), question(), "track-v4")[1])
        self.assertIsNone(validate.check("track", answer(inside=True), question(), None)[1], "the kind's guide: v4")

    def test_no_name_is_a_schema_error_and_a_part_name_is_refused(self):
        a = answer()
        del a["track"]
        self.assertIn("track", validate.check("track", a, question(), "track-v4")[1])
        self.assertIsNotNone(validate.check("track", answer("Security"), question(), "track-v4")[1])

    def test_the_old_guides_need_no_name(self):
        a = answer()
        del a["track"]
        for guide in ("track-v3", "track-check-v2"):
            self.assertIsNone(validate.check("track", a, question(), guide)[1], guide)

    def test_a_question_without_a_track_line_checks_the_rest(self):
        self.assertIsNone(validate.check("track", answer("anything"), "q", "track-v4")[1])

    def test_the_lease_carries_a_track_questions_group(self):
        a, b = str(uuid.uuid4()), str(uuid.uuid4())
        self.assertEqual(api._carried({"kind": "track", "a": a, "b": b}), {"group": b})
        self.assertEqual(api._carried({"kind": "entities", "a": a, "b": None}), {"post": a})
        self.assertEqual(api._carried({"kind": "pair", "a": a, "b": b}), {"post": b})
        self.assertEqual(api._carried({"kind": "read", "a": a, "b": None}), {})

    def test_the_repair_is_registered(self):
        r = data_repairs.by_name("reask_track_outs")
        self.assertEqual(r.version, "v10.67")


class _Repair(_Tracks):
    def setUp(self):
        super().setUp()
        self.describe()
        self.desc_vector(unit((0, 1)))

    def passive(self, title):
        p = self.post(title=title, source=self.other)
        self.vector(p, unit((0, 1), (3, 0.2)))
        return p

    def item(self, post):
        self.cur.execute("""SELECT i.verdict, i.why, i.task_id, k.guide, k.status, k.priority, i.asked_before,
                                   i.check_in, i.check_task_id, ck.guide
                              FROM mx_track_items i JOIN mx_tasks k ON k.id = i.task_id
                              LEFT JOIN mx_tasks ck ON ck.id = i.check_task_id
                             WHERE i.track_id = %s AND i.post_id = %s""", (self.folder, post))
        return dict(zip(("verdict", "why", "task", "guide", "status", "priority", "asked_before", "check_in",
                         "check_task", "check_guide"), self.cur.fetchone()))

    def as_old_guide(self, *posts, check=False):
        col, guide = ("check_task_id", "track-check-v2") if check else ("task_id", "track-v3")
        self.cur.execute(f"""UPDATE mx_tasks SET guide = %s WHERE id IN (SELECT {col} FROM mx_track_items
                                                                       WHERE track_id = %s AND post_id = ANY(%s::uuid[]))""",
                         (guide, self.folder, list(posts)))

    def reask(self, **kw):
        with self.conn.transaction():
            return tracks.reask_outs(self.cur, **kw)


class Lease(_Repair):
    def test_a_track_question_is_leased_with_its_track(self):
        p = self.post(title="active")
        self.plan()
        status, body = self.lease("track", plan=False)
        self.assertEqual(status, 200, body)
        got = [t for t in body["tasks"] if t["kind"] == "track"]
        self.assertTrue(got)
        self.assertEqual({t["group"] for t in got}, {self.folder})
        self.assertIn(str(self.item(p)["task"]), [t["id"] for t in got])


class Reask(_Repair):
    OLD = "Acme Widget 4.1 release: not a DIY or local AI build for another track."

    def test_the_outs_since_the_23rd_are_asked_again_the_old_verdict_kept(self):
        out, inside, before, labelled = (self.post(title=t) for t in ("an out", "an in", "an old out", "labelled"))
        self.plan()
        for p in (out, before, labelled):
            self.judge(p, verdict(False, 0.7, why=self.OLD))
        self.judge(inside, verdict(True, 0.9))
        self.as_old_guide(out, inside, before, labelled)
        self.cur.execute("UPDATE mx_track_items SET answered_at = %s WHERE post_id = %s",
                         (tracks.REASK_OUTS_SINCE - timedelta(days=1), before))
        self.label(labelled, "out")
        old_task = self.item(out)["task"]
        got = self.reask()
        self.assertEqual((got["judge"], got["checks"], got["added"]), (1, 0, 1), "the out since the 23rd only")
        r = self.item(out)
        self.assertEqual((r["verdict"], r["why"], r["guide"], r["status"]), (False, self.OLD, "track-v4", "open"),
                         "the old verdict shown until the new answer")
        self.assertEqual(r["asked_before"], [old_task])
        self.assertTrue(tracks.REPAIR_PRIORITY <= r["priority"] < tracks.REPAIR_PRIORITY + tracks.REPAIR_BAND)
        for p in (inside, before, labelled):
            self.assertEqual(self.item(p)["guide"], "track-v3", p)
        self.assertEqual(tracks.open_tasks(self.cur), 0, "the planner's cap leaves the repair's tasks out")
        self.assertEqual(self.reask()["judge"], 0, "a second run asks nothing again")
        self.judge(out, dict(verdict(True, 0.9), track=ITS_TRACK))
        r = self.item(out)
        self.assertEqual((r["verdict"], r["status"]), (True, "answered"))
        self.cur.execute("SELECT count(*) FROM mx_calls WHERE task_id = %s", (old_task,))
        self.assertEqual(self.cur.fetchone()[0], 1, "the old answer kept")

    def test_a_wrong_track_answer_is_refused_and_keeps_the_old_verdict(self):
        out = self.post(title="an out")
        self.plan()
        self.judge(out, verdict(False, 0.7, why=self.OLD))
        self.as_old_guide(out)
        self.reask()
        status, body = self.answer((self.item(out)["task"], dict(verdict(True, 0.9), track="Another track")))
        self.assertEqual((status, body["valid"]), (200, 0), body)
        self.assertTrue(body["invalid"][0]["error"].startswith("track:"), body)
        self.assertEqual(self.item(out)["verdict"], False)

    def test_a_check_out_is_checked_again_the_old_check_kept(self):
        p = self.passive("a passive in")
        self.plan()
        self.judge(p, verdict(True, 0.9))
        self.plan()
        first = self.item(p)["check_task"]
        status, body = self.answer((first, verdict(False, 0.8, why=self.OLD)))
        self.assertEqual((status, body["valid"]), (200, 1), body)
        self.assertEqual(self.item(p)["check_in"], False)
        self.as_old_guide(p, check=True)
        got = self.reask()
        self.assertEqual((got["judge"], got["checks"]), (0, 1))
        r = self.item(p)
        self.assertEqual((r["check_in"], r["check_guide"]), (False, "track-check-v3"), "the old check until settled")
        self.assertNotEqual(r["check_task"], first)
        for conf in (0.9, 0.92):
            status, body = self.answer((r["check_task"], verdict(True, conf)))
            self.assertEqual((status, body["valid"]), (200, 1), body)
        self.assertEqual(self.item(p)["check_in"], True)

    def test_an_older_check_guides_answer_fills_the_check(self):
        """A track-check-v2 question still open when v3 arrived is answered as a check, not as a judge verdict."""
        p = self.passive("a passive in")
        self.plan()
        self.judge(p, verdict(True, 0.9))
        self.plan()
        self.as_old_guide(p, check=True)
        status, body = self.answer((self.item(p)["check_task"], verdict(False, 0.8)))
        self.assertEqual((status, body["valid"]), (200, 1), body)
        r = self.item(p)
        self.assertEqual((r["check_in"], r["verdict"]), (False, True))


if __name__ == "__main__":
    unittest.main()
