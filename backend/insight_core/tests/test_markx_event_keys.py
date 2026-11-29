"""News 2.0's event key (0286, markx/event_types.main_subjects / key_pairs): two stories reporting one happening, by
their main specific subject and their kind of happening, begun within the saga guard, are a merge question.
Invented entities; the database is faked (one read)."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from insight_core.markx import event_types as E, pairing

T0 = datetime(2026, 11, 23, 4, 0, tzinfo=timezone.utc)
POL = E.key_policy()


class Rows:
    """A cursor that answers main_subjects' one read: (post, entity, type, level, version, variant, build, status)."""

    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_a, **_k):
        pass

    def fetchall(self):
        return self.rows


def subject(post, entity, type_="model", level="version", status=None):
    return (post, entity, type_, level, "5.4" if level == "version" else None, None, None, status)


class MainSubjects(unittest.TestCase):
    def test_the_specific_subject_of_half_its_posts(self):
        stories = {"glm-a": ["a1", "a2", "a3"], "glm-b": ["b1", "b2"], "mixed": ["m1", "m2", "m3"],
                   "family": ["f1", "f2"]}
        cur = Rows([subject("a1", "glm"), subject("a2", "glm"), subject("b1", "glm"), subject("b2", "glm"),
                    subject("m1", "neon"),                                         # one of three: no main subject
                    subject("f1", "gemini", level="family"), subject("f2", "gemini", level="family")])
        self.assertEqual(E.main_subjects(cur, stories, POL), {"glm-a": "glm", "glm-b": "glm"},
                         "a family is never specific; one post of three is no story's subject")

    def test_a_named_thing_is_specific_and_a_model_only_as_one_release(self):
        """0286: "Riemann Hypothesis" (other, thing) keyed two stories of one claim; "Claude" (model, thing) keys none."""
        cur = Rows([subject("a1", "riemann", type_="other", level="thing"), subject("a2", "riemann", type_="other", level="thing"),
                    subject("b1", "claude", type_="model", level="thing"), subject("b2", "claude", type_="model", level="thing")])
        self.assertEqual(E.main_subjects(cur, {"claim": ["a1", "a2"], "chat": ["b1", "b2"]}, POL), {"claim": "riemann"})

    def test_not_an_entity_is_never_a_subject(self):
        cur = Rows([subject("a1", "x", status="not_entity"), subject("a2", "x", status="not_entity")])
        self.assertEqual(E.main_subjects(cur, {"s": ["a1", "a2"]}, POL), {})


class KeyPairs(unittest.TestCase):
    def pairs(self, subjects, kinds, first):
        stories = {s: [f"{s}-1", f"{s}-2"] for s in first}
        with mock.patch.object(E, "main_subjects", lambda cur, st, pol: subjects), \
                mock.patch.object(E, "of_stories", lambda cur, st: {s: kinds.get(s) for s in st}):
            return E.key_pairs(None, stories, first, POL)

    def test_one_subject_one_kind_within_the_window_is_a_question(self):
        """GLM-5.4's launch in two rows (production 2026-11-29): one subject, one kind, begun 6 hours apart."""
        first = {"launch": T0, "again": T0 + timedelta(hours=6), "later": T0 + timedelta(days=4),
                 "update": T0 + timedelta(hours=2), "other": T0}
        subjects = {"launch": "glm", "again": "glm", "later": "glm", "update": "glm", "other": "neon"}
        kinds = {"launch": "model_release", "again": "model_release", "later": "model_release",
                 "update": "research_result", "other": "model_release"}
        self.assertEqual(self.pairs(subjects, kinds, first), [("again", "launch")],
                         "4 days apart is a saga, another kind another happening, another subject another story")

    def test_the_related_key_is_one_subject_of_any_kind(self):
        """A claim and what was said about it (two kinds): a connect question's pair, over the connect window."""
        stories = {"claim": ["c1"], "said": ["s1"], "far": ["f1"]}
        first = {"claim": T0, "said": T0 + timedelta(days=5), "far": T0 + timedelta(days=40)}
        with mock.patch.object(E, "main_subjects", lambda cur, st, pol: {s: "riemann" for s in st}), \
                mock.patch.object(E, "of_stories", lambda cur, st: self.fail("no kind is read")):
            self.assertEqual(E.key_pairs(None, stories, first, days=30, same_kind=False), [("claim", "said")])

    def test_a_story_without_a_kind_or_a_subject_pairs_with_nothing(self):
        first = {"a": T0, "b": T0, "c": T0}
        self.assertEqual(self.pairs({"a": "glm", "b": "glm"}, {"a": "model_release"}, first), [])


if __name__ == "__main__":
    unittest.main()
