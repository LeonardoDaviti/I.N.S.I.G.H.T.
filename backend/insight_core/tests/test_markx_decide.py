"""Mark X decisions (0086 E): the pure rules on small synthetic stories, then the job on a test database (tasks,
answers, stories and memberships written, closed never deleted, Mark X News, Mark IX's tables untouched)."""
from __future__ import annotations

import json
import os
import unittest
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import mock

import psycopg
from psycopg import sql

from insight_core.markx import decide as D
from insight_core.markx import news as N
from insight_core.markx import repo, schemas, tasks, validate
from insight_core.tests._db import clear_tables, db_url, insert_scratch_source, requires_test_db
from insight_core.tests.test_markx_api import MX_TABLES

T = datetime(2100, 3, 1, 12, tzinfo=timezone.utc)
H = timedelta(hours=1)
LONG = 30   # words: over rule A's 20


def post(pid, source, hours=0.0, kind="telegram", words=LONG):
    return D.Post(pid, source, kind, T + hours * H, words)


def story(*members, why="time"):
    """Mark IX's members: the first the root, the others joined by `why`."""
    return [D.Member(m, "report", None if n == 0 else why) for n, m in enumerate(members)]


def v(relation, p, reason="r", call=None):
    return D.Verdict(relation, p, reason, call)


# v10.49.1: overlap merging is off on production (Config.overlap_min 0); these tests switch it on.
ON = D.Config(overlap_min=1, overlap_share=0.3)


class Rules(unittest.TestCase):
    """The pure rules (plan_pass1, plan_pass2, decide)."""

    def setUp(self):
        self.posts = {p.id: p for p in (post("a", "s1"), post("b", "s2", 1), post("c", "s3", 2), post("d", "s4", 3),
                                        post("short", "s5", 4, words=5), post("e", "s6", 5), post("f", "s7", 6),
                                        post("g", "s8", 7), post("h", "s9", 8))}
        self.stories = {"A": story("a", "b", "c", "short"), "E": story("e", "f")}

    def plan(self, kinds=None, cands=(), pairs=(), config=D.Config()):
        return D.plan_pass1(self.posts, self.stories, kinds or {}, cands, pairs, config)

    def test_rule_a_and_roundups_and_certain_reasons(self):
        tids = {q.tid for q in self.plan()}
        self.assertEqual(tids, {"check:A:b", "check:A:c", "check:E:f"})        # never the origin, never under 20 words
        tids = {q.tid for q in self.plan(kinds={"short": "roundup"})}
        self.assertIn("check:A:short", tids)                                    # a roundup is checked, whatever its length
        self.stories["A"] = [D.Member("a", "report"), D.Member("b", "report", "quote"), D.Member("c", "report", "citation")]
        self.assertEqual({q.tid for q in self.plan() if q.story == "A"}, {"check:A:c"})   # a quote is not a guess

    def test_a_roundup_that_begins_a_story_is_checked_too(self):
        """A roundup is checked even when it is the story's first post; any other first post is not (0205)."""
        self.stories["E"] = [D.Member("e", "report"), D.Member("f", "report", "citation")]
        tids = {q.tid for q in self.plan(kinds={"e": "roundup", "f": "roundup"}) if q.story == "E"}
        self.assertEqual(tids, {"check:E:e", "check:E:f"})
        qs = {q.tid: q for q in self.plan(kinds={"e": "roundup"}) if q.story == "E"}
        self.assertEqual((qs["check:E:e"].side, qs["check:E:e"].roundup), (("f",), True))
        self.assertNotIn("check:A:a", {q.tid for q in self.plan()})   # a first post that is no roundup: never

    def test_a_connection_holds_only_while_the_members_it_was_asked_about_stay(self):
        """A connection holds only while the members its question showed stay in the story (0205)."""
        c = {"a_kind": "story", "a": "S1", "b_kind": "story", "b": "S2", "shown": {"a": ["p1", "p2"], "b": ["q1"]}}
        self.assertTrue(D.holds(c, {"S1": {"p1", "p2", "p3"}, "S2": {"q1"}}))
        self.assertFalse(D.holds(c, {"S1": {"p3", "p4"}, "S2": {"q1"}}), "S1's id now holds other posts")
        self.assertFalse(D.holds(c, {"S1": {"p1", "p2"}}), "S2 gone")
        late = {"a_kind": "post", "a": "x", "b_kind": "story", "b": "S2", "shown": {"b": ["q1"]}}
        self.assertTrue(D.holds(late, {"S2": {"q1"}}))
        self.assertTrue(D.holds({"a_kind": "story", "a": "S1", "b_kind": "story", "b": "S2"}, {}), "no record: as before")
        posts = {p.id: p for p in (post("a", "s1"), post("b", "s2", 1), post("e", "s3", 2), post("f", "s4", 3))}
        out = D.decide(posts, {"A": story("a", "b"), "E": story("e", "f")}, [])
        self.assertEqual(D.members_of(out, {"A": "S1", "E": "S2"}), {"S1": {"a", "b"}, "S2": {"e", "f"}})

    def test_a_member_joined_by_thread_is_checked_but_not_in_the_prototypes_config(self):
        self.stories["A"] = [D.Member("a", "report"), D.Member("b", "report", "citation"), D.Member("c", "report", "thread")]
        self.assertEqual({q.tid for q in self.plan() if q.story == "A"}, {"check:A:b", "check:A:c"})
        self.assertEqual({q.tid for q in self.plan(config=D.Config.prototype()) if q.story == "A"}, {"check:A:b"})

    def test_the_tree_root_is_the_origin_not_the_earliest_post(self):
        """The origin is the member with no parent reason, not the earliest post; the earliest is checked (v10.39)."""
        self.stories["A"] = [D.Member("a", "report", "none"), D.Member("b", "report"), D.Member("c", "report", "citation")]
        self.assertEqual({q.tid for q in self.plan() if q.story == "A"}, {"check:A:a", "check:A:c"})
        self.stories["A"] = [D.Member("a", "report", "citation"), D.Member("b", "report", "citation"),
                             D.Member("c", "report", "citation")]   # a page origin: no root post, the earliest as before
        self.assertEqual({q.tid for q in self.plan() if q.story == "A"}, {"check:A:b", "check:A:c"})

    def test_a_check_never_shows_an_empty_story(self):
        """A check shows the story's other members, any role, never an empty story (0112)."""
        self.stories["A"] = [D.Member("a", "share"), D.Member("b", "report", "citation"), D.Member("c", "share", "citation")]
        qs = {q.tid: q for q in self.plan() if q.story == "A"}
        self.assertEqual(qs["check:A:b"].side, ("a", "c"))     # b is the only report: the others, any role
        self.assertEqual(qs["check:A:c"].side, ("b",))         # the reports but the post, as before
        for q in self.plan():
            if q.type == "check":
                self.assertTrue(q.side, q.tid)

    def test_a_near_copy_is_never_checked(self):
        """A near-copy of another member is never a check question (0112)."""
        qs = {q.tid for q in D.plan_pass1(self.posts, self.stories, {}, (), (), D.Config(), copies={"A": {"a", "b"}})}
        self.assertNotIn("check:A:b", qs)
        self.assertIn("check:A:c", qs)

    def test_a_one_voice_story_is_not_checked(self):
        self.posts["b"] = post("b", "s1", 1)
        self.stories = {"A": story("a", "b")}
        self.assertEqual(self.plan(), [])

    def test_candidates_become_joins_pairs_and_merges(self):
        qs = {q.tid: q for q in self.plan(cands=[("a", "g", 0.9), ("g", "h", 0.8), ("b", "e", 0.7), ("g", "h", 0.64),
                                                  ("short", "h", 0.9)], pairs=[("A", "E", 0.75)])}
        self.assertEqual(qs["join:A:g"].anchor, "a")
        self.assertEqual(qs["pair:g:h"].type, "pair")
        self.assertIn("merge:A:E", qs)                     # both in 2+ voice stories: a merge, asked once
        self.assertNotIn("pair:short:h", qs)               # rule A
        self.assertEqual(sum(1 for t in qs if t.startswith("merge")), 1)

    def test_a_roundup_is_never_a_candidate_as_a_whole(self):
        qs = {q.tid for q in self.plan(kinds={"g": "roundup"}, cands=[("a", "g", 0.9)])}
        self.assertNotIn("join:A:g", qs)

    def test_checks_remove_below_030_and_015_in_two_voice_stories(self):
        q3 = D.Question("check:A:b", "check", story="A", post="b", voices=3)
        q2 = D.Question("check:E:f", "check", story="E", post="f", voices=2)
        out = D.decide(self.posts, self.stories, [(q3, v("different", 0.2)), (q2, v("different", 0.2))])
        self.assertNotIn("b", out.about["A"])
        self.assertIn("f", out.about["E"])                  # rule B: 0.2 keeps a 2-voice story's member
        out = D.decide(self.posts, self.stories, [(q2, v("different", 0.1))])
        self.assertNotIn("f", out.about["E"])

    def test_a_check_never_removes_a_member_joined_by_a_link_to_the_storys_page(self):
        """A member joined by a citation, quote or address is demoted at most; a time join can go (0121)."""
        q = D.Question("check:A:b", "check", story="A", post="b", voices=3)
        for why in ("citation", "quote", "address"):
            self.stories["A"] = story("a", "b", "c", why=why)
            out = D.decide(self.posts, self.stories, [(replace(q, why=why), v("different", 0.05))])
            self.assertEqual(out.log[0]["change"], "demote", why)
            self.assertEqual(out.mentions["A"]["b"]["guard"], "link")
            self.assertNotIn("b", out.about["A"])
        out = D.decide(self.posts, self.stories, [(replace(q, why="time"), v("different", 0.05))])
        self.assertEqual(out.log[0]["change"], "remove")
        out = D.decide(self.posts, self.stories, [(replace(q, why="citation"), v("different", 0.05))], D.Config.prototype())
        self.assertEqual(out.log[0]["change"], "remove")                 # the prototype had no such guard

    def test_a_check_knows_when_it_would_take_out_a_storys_last_second_voice(self):
        """A check of a 2-voice story's member whose source is its only one there (0121)."""
        self.posts["b2"] = post("b2", "s2", 1.5)
        self.stories = {"A": story("a", "b", "c"), "E": story("e", "f"), "B": story("a", "b", "b2")}
        qs = {q.tid: q for q in self.plan() if q.type == "check"}
        self.assertTrue(qs["check:E:f"].last_voice)
        self.assertFalse(qs["check:A:b"].last_voice)                     # 3 voices: two are left
        self.assertFalse(qs["check:B:b"].last_voice)                     # b2 is the same voice
        self.assertFalse(qs["check:B:b2"].last_voice)

    def test_taking_out_a_second_voice_counts_only_once_asked_again_and_agreeing(self):
        """(verdict, ask again) from a check's answers, oldest first (0121)."""
        c = D.Config()
        out1, out2 = v("different", 0.05, call="c1"), v("mention", 0.10, call="c2")
        keep = v("same_event", 0.9, call="c2")
        self.assertEqual(D.settle_check([out1], 0.15, c), (None, True))              # once: not yet
        got, again = D.settle_check([out1, out2], 0.15, c)                           # both out: the one that says less
        self.assertEqual((got.relation, got.p, got.call, again), ("mention", 0.10, "c1", False))
        self.assertEqual(D.settle_check([out1, keep], 0.15, c), (keep, False))       # a keep counts at once
        self.assertEqual(D.settle_check([keep], 0.15, c), (keep, False))
        self.assertEqual(D.settle_check([out1, keep, out2], 0.15, c), (None, False)) # three asks at most: it stays
        self.assertEqual(D.settle_check([keep, out1], 0.15, c), (None, True))
        self.assertEqual(D.settle_check([out1], 0.15, D.Config(confirm_check=False)), (out1, False))

    def test_mention_and_digest_item_demote(self):
        q = D.Question("check:A:b", "check", story="A", post="b", voices=3)
        out = D.decide(self.posts, self.stories, [(q, v("digest_item", 0.1))])
        self.assertNotIn("b", out.about["A"])
        self.assertEqual(out.mentions["A"]["b"]["relation"], "digest_item")
        self.assertEqual(out.log[0]["change"], "demote")

    def test_v1035_a_check_at_the_bar_keeps_the_member(self):
        """At the bar a member stays whatever the relation; it leaves below the bar only (v10.35)."""
        q = D.Question("check:A:b", "check", story="A", post="b", voices=3)
        for rel in ("digest_item", "mention", "different"):
            out = D.decide(self.posts, self.stories, [(q, D.Verdict.of({"relation": rel, "confidence": 70}))])
            self.assertIn("b", out.about["A"], rel)

    def test_the_two_event_guard_demotes_instead_of_removing(self):
        q = D.Question("check:A:b", "check", story="A", post="b", voices=3)
        out = D.decide(self.posts, self.stories, [(q, v("different", 0.1))], D.Config(), events={"b": "several"})
        self.assertEqual(out.log[0]["change"], "demote")
        self.assertEqual(out.mentions["A"]["b"]["guard"], "two-event")
        out = D.decide(self.posts, self.stories, [(q, v("different", 0.1))], D.Config.prototype(), events={"b": "several"})
        self.assertEqual(out.log[0]["change"], "remove")

    def test_joins_at_06_and_only_about(self):
        q = D.Question("join:A:g", "join", story="A", post="g", anchor="a")
        self.assertNotIn("g", D.decide(self.posts, self.stories, [(q, v("same_event", 0.59))]).about["A"])
        self.assertIn("g", D.decide(self.posts, self.stories, [(q, v("development", 0.6))]).about["A"])
        self.assertNotIn("g", D.decide(self.posts, self.stories, [(q, v("mention", 0.9))]).about["A"])

    def test_pairs_make_new_stories_and_pairs_sharing_a_post_are_one(self):
        p1 = D.Question("pair:g:h", "pair", post="h", anchor="g")
        p2 = D.Question("pair:h:d", "pair", post="d", anchor="h")
        out = D.decide(self.posts, self.stories, [(p1, v("same_event", 0.9)), (p2, v("same_event", 0.9))])
        new = [s for s in out.stories(self.posts) if s["story"] not in out.ix]
        self.assertEqual(len(new), 1)
        self.assertEqual(set(new[0]["posts"]), {"g", "h", "d"})

    def test_a_story_pair_with_no_cosine_is_asked_a_merge(self):
        """A story pair found by a shared document (cosine None) is a merge question without the bar (0121)."""
        self.stories["F"] = story("g", "h")
        tids = {q.tid for q in self.plan(pairs=[("A", "F", None)]) if q.type == "merge"}
        self.assertIn("merge:A:F", tids)
        tids = {q.tid for q in self.plan(pairs=[("A", "F", 0.5)]) if q.type == "merge"}
        self.assertNotIn("merge:A:F", tids)

    def test_the_second_pass_asks_a_new_story_and_one_sharing_a_document(self):
        first = D.decide(self.posts, self.stories, [(D.Question("pair:g:h", "pair", post="h", anchor="g"),
                                                    v("same_event", 0.9))])
        far = lambda a, b: False   # noqa: E731 - the days rule says no; a shared document has its own 30 days
        never = lambda a, b: None   # noqa: E731
        self.assertEqual(D.plan_pass2(self.posts, first, never, within=far), [])
        qs = D.plan_pass2(self.posts, first, never, within=far,
                          documents=lambda a, b: "h" in a and "a" in b or "h" in b and "a" in a)
        self.assertEqual({(q.story, q.other) for q in qs}, {("A", "g")})

    def test_the_second_pass_asks_two_first_pass_stories_with_one_event_key(self):
        """0286: two stories Mark IX made of one launch never met in the second pass (only a story made of lone posts
        was compared); a pair with one event key is asked there, any two 2+ voice stories, once."""
        first = D.decide(self.posts, self.stories, [])
        never = lambda a, b: None   # noqa: E731
        made = {s["story"] for s in first.stories(self.posts) if s["story"] in first.ix
                and D.voices(self.posts, s["posts"]) >= D.Config().same_story().min_voices}
        x, y = sorted(made)[:2]
        self.assertEqual(D.plan_pass2(self.posts, first, never), [], "no lone-post story: nothing")
        qs = D.plan_pass2(self.posts, first, never, keyed=[(x, y), (y, x), ("A", "nowhere")])
        self.assertEqual([(q.type, q.second) for q in qs], [("merge", True)])
        self.assertEqual({qs[0].story, qs[0].other}, {x, y})

    def test_merges_at_085_and_a_development_is_a_connection(self):
        m = D.Question("merge:A:E", "merge", story="A", other="E")
        out = D.decide(self.posts, self.stories, [(m, v("same_event", 0.85))])
        self.assertEqual(set(out.about["A"]), {"a", "b", "c", "short", "e", "f"})
        self.assertNotIn("E", out.about)
        self.assertEqual(out.merged_into, {"E": "A"})       # the older (Mark IX) story keeps its key
        out = D.decide(self.posts, self.stories, [(m, v("same_event", 0.84))])
        self.assertIn("E", out.about)
        out = D.decide(self.posts, self.stories, [(m, v("development", 0.9, call="c1"))])
        self.assertIn("E", out.about)
        self.assertEqual([(c["relation"], c["a"], c["b"], c["call"]) for c in out.connections], [("development", "A", "E", "c1")])

    def test_a_merge_answered_different_is_a_refusal_with_what_it_was_shown(self):
        """A merge answered "different" writes a refusal row; a stale one or one under the bar does not (0217)."""
        m = D.Question("merge:A:E", "merge", story="A", other="E", side=("a", "b"), side_b=("e",))
        out = D.decide(self.posts, self.stories, [(m, v("different", 0.9, call="c1"))])
        self.assertIn("E", out.about)
        rows = D.refusals(out, {"A": "S2", "E": "S1"}, [])
        self.assertEqual([(r["a"], r["b"], r["p"], r["call"], r["shown"]) for r in rows],
                         [("S1", "S2", 0.9, "c1", {"a": ["e"], "b": ["a", "b"]})])   # a < b, shown swapped with it
        apart = [{"a": "S1", "b": "S2", "p": 0.95, "call": "c2", "tid": "connect:x", "shown": {"a": ["e"], "b": ["a"]}}]
        self.assertEqual([r["call"] for r in D.refusals(out, {"A": "S2", "E": "S1"}, apart)], ["c2"])   # the higher p
        stale = [{"a": "S1", "b": "S2", "p": 0.99, "call": "c3", "tid": "connect:y", "shown": {"a": ["gone"], "b": ["a"]}}]
        self.assertEqual([r["call"] for r in D.refusals(out, {"A": "S2", "E": "S1"}, stale)], ["c1"])
        low = D.decide(self.posts, self.stories, [(m, v("different", 0.5))])
        self.assertEqual(D.refusals(low, {"A": "S2", "E": "S1"}, []), [])
        merged = D.decide(self.posts, self.stories, [(m, v("same_event", 0.9))])
        self.assertEqual(D.refusals(merged, {"A": "S2"}, apart[:0]), [])

    def test_a_new_story_merges_into_a_mark_ix_story_which_keeps_its_key(self):
        p = D.Question("pair:g:h", "pair", post="h", anchor="g")
        m = D.Question("merge2:E:g", "merge", story="E", other="g", second=True)
        out = D.decide(self.posts, self.stories, [(p, v("same_event", 0.9)), (m, v("same_event", 0.9))])
        self.assertEqual(set(out.about["E"]), {"e", "f", "g", "h"})
        self.assertEqual(out.final["g"], "E")

    def test_the_second_pass_compares_new_stories_with_the_others(self):
        p = D.Question("pair:g:h", "pair", post="h", anchor="g")
        first = D.decide(self.posts, self.stories, [(p, v("same_event", 0.9))])
        asked = []

        def cos(pa, pb):
            asked.append((tuple(pa), tuple(pb)))
            return 0.9 if "e" in pb or "e" in pa else 0.5
        qs = D.plan_pass2(self.posts, first, cos)
        self.assertEqual([(q.tid, q.second) for q in qs], [("merge2:E:g", True)])
        self.assertTrue(all("g" in a or "g" in b for a, b in asked))     # only the new story is compared

    def test_the_late_post_table(self):
        self.posts["late"] = post("late", "s10", 100)                   # 4 days after story A began
        q = D.Question("join:A:late", "join", story="A", post="late", anchor="c")
        out = D.decide(self.posts, self.stories, [(q, v("development", 0.9, call="c2"))])
        self.assertNotIn("late", out.about["A"])
        self.assertEqual([(c["relation"], c["a"], c["b"]) for c in out.connections], [("follows_up", "late", "A")])
        out = D.decide(self.posts, self.stories, [(q, v("same_event", 0.85))])
        self.assertIn("late", out.about["A"])                          # the same event, at the merge bar
        out = D.decide(self.posts, self.stories, [(q, v("same_event", 0.8))])
        self.assertEqual(out.connections[0]["relation"], "related")
        out = D.decide(self.posts, self.stories, [(q, v("development", 0.9))], D.Config.prototype())
        self.assertIn("late", out.about["A"])                          # the prototype had no late rule

    def joined_to_both(self, rel_a="same_event", rel_e="same_event", posts=("g", "h")):
        """Each of `posts` joined by the judge to story A and to story E (0280 K1: one event, several stories)."""
        out = []
        for p in posts:
            out.append((D.Question(f"join:A:{p}", "join", story="A", post=p, anchor="a"), v(rel_a, 0.9)))
            out.append((D.Question(f"join:E:{p}", "join", story="E", post=p, anchor="e"), v(rel_e, 0.9)))
        return out

    def overlap_merge(self, out):
        """The overlap's merge question for `out` (plan_overlaps), asserting there is exactly one."""
        qs = D.plan_overlaps(self.posts, out, ON)
        self.assertEqual([(q.tid, q.type, q.story, q.other) for q in qs], [("merge3:A:E", "merge", "A", "E")])
        return qs[0]

    def test_stories_whose_core_members_overlap_are_a_merge_question(self):
        """Two posts the judge put in both stories as the same event, half of the smaller story: the overlap only
        proposes (0280 K1, the four Jensen Huang stories; v10.48 owner: Haiku's merge judge decides). Unanswered,
        the two stay apart; same_event at the merge bar makes them one story under the older Mark IX key."""
        joined = self.joined_to_both()
        out = D.decide(self.posts, self.stories, joined, config=ON)
        self.assertEqual(set(out.about), {"A", "E"})                  # no merge without an answer
        m = self.overlap_merge(out)
        self.assertEqual((m.side, m.side_b), (("a", "b", "c"), ("e", "f", "g")))   # each side's own posts first
        out = D.decide(self.posts, self.stories, joined + [(m, v("same_event", 0.9, call="c9"))], config=ON)
        self.assertEqual(set(out.about), {"A"})
        self.assertEqual(set(out.about["A"]), {"a", "b", "c", "short", "e", "f", "g", "h"})
        self.assertEqual(out.final["E"], "A")
        self.assertEqual([(x["change"], x["story"], x["other"]) for x in out.log if x["change"] == "merge"],
                         [("merge", "A", "E")])
        rows = D.wanted(out, self.posts)
        self.assertEqual(rows["A"]["f"][1], "merge")                 # merged in by the judge's call
        self.assertEqual(rows["A"]["b"][1], "rule:time")             # its own posts keep their reason
        self.assertEqual(D.plan_overlaps(self.posts, out, ON), [])        # one story: nothing left to ask
        for rel, p in (("same_event", 0.84), ("development", 0.9), ("different", 0.9)):
            out = D.decide(self.posts, self.stories, joined + [(m, v(rel, p))], config=ON)
            self.assertEqual(set(out.about), {"A", "E"}, (rel, p))   # under the bar, or not one event: apart

    def test_overlap_needs_its_core_posts_and_share_of_the_smaller_story(self):
        """With the judge deciding, one core post shared, 0.3 of the smaller story, is a question (v10.48)."""
        def ov(a, e, config=ON):
            return D.overlapping(self.posts, {"A": {p: {"by": "rule"} for p in a}, "E": {p: {"by": "rule"} for p in e}},
                                 {}, {}, {"A", "E"}, set(), config)
        one = D.decide(self.posts, self.stories, self.joined_to_both(posts=("g",)), config=ON)
        self.assertEqual([q.tid for q in D.plan_overlaps(self.posts, one, ON)], ["merge3:A:E"])   # 1 of E's 3
        self.assertEqual(ov("abcgh", "defg"), [])                       # 1 of 4: under 0.3
        old = D.Config(overlap_min=2, overlap_share=0.5)               # v10.47's code-only bar
        self.assertEqual(D.plan_overlaps(self.posts, one, old), [])
        self.assertEqual(ov("abcgh", "bcdef", old), [])                 # 2 of 5: under half
        self.assertEqual(ov("abcgh", "bcdefg", old), [("A", "E", 3)])

    def test_a_development_or_reaction_join_is_no_overlap(self):
        """A post joined to one story as a development (or reaction) says the stories differ: apart."""
        for rel in ("development", "reaction"):
            out = D.decide(self.posts, self.stories, self.joined_to_both(rel_e=rel), config=ON)
            self.assertEqual(D.plan_overlaps(self.posts, out, ON), [], rel)
            self.assertIn("g", out.about["E"])

    def test_a_pair_the_judge_kept_apart_is_not_asked_again_by_its_overlap(self):
        m = D.Question("merge:A:E", "merge", story="A", other="E")
        for rel, p in (("development", 0.9), ("different", 0.9)):
            out = D.decide(self.posts, self.stories, self.joined_to_both() + [(m, v(rel, p))], config=ON)
            self.assertEqual(D.plan_overlaps(self.posts, out, ON), [], rel)
        out = D.decide(self.posts, self.stories, self.joined_to_both(), D.Config.prototype())
        self.assertEqual(D.plan_overlaps(self.posts, out, D.Config.prototype()), [])   # the prototype: no overlap
        out = D.decide(self.posts, self.stories, self.joined_to_both(), D.Config(overlap_min=0))
        self.assertEqual(D.plan_overlaps(self.posts, out, D.Config(overlap_min=0)), [])

    def test_checks_come_before_joins_and_merges_after_glue(self):
        c = D.Question("check:A:b", "check", story="A", post="b", voices=3)
        j = D.Question("join:A:b", "join", story="A", post="b", anchor="a")
        out = D.decide(self.posts, self.stories, [(j, v("same_event", 0.9)), (c, v("different", 0.1))], config=ON)
        self.assertIn("b", out.about["A"])                              # removed by its check, joined again by meaning
        self.assertEqual([x["change"] for x in out.log], ["remove", "join"])

    def test_a_reason_that_says_not_this_story(self):
        """An "about" answer whose own reason says the post is not about the story is never accepted (0112); a
        different angle on the same event or a reaction is not that class."""
        said = ["The post is about a ternary model release, not LFM3; the model family is absent from its text.",
                "The post is a trending entry for another project, not the launch, so it is a different event.",
                "The post's main subject is a benchmark of the tool, so this is closer to a mention.",
                "It uses the review as its opening hook; the main subject is a broader argument, so this is a mention "
                "rather than a retelling of the review.",
                "The post reports a cipher result, a different event from the evaluation story, so this is a mismatch.",
                "Post reports failure modes in a long project; this is a different event, so the relation should be "
                "different.",
                "A pull request for kernel speedups that benefits other models, so the model family is not its subject.",
                "Commentary on a leaked draft bill, which is unrelated to the unreleased model in the story.",
                "A short reaction to the product's comeback, with the store's block not mentioned.",
                "The post reports a release that is a different model from the story's model.",
                # "distinct" and "different ... post"
                "A Rust inference engine for the models: a related but distinct event.",
                "The Telegram piece is a different commentary post, so this relation applies to the Reddit member only.",
                "The essay is the same debate as the commentary but a different piece.",
                # the story's event as one point of a wider post
                "Commentary on an election win, with the data center halt as one of several points rather than a report.",
                "Commentary on the election and the market, with the permit pause as a related theme.",
                "Commentary on tech stocks and ballot measures, with the compact only in background."]
        for reason in said:
            self.assertTrue(D.contradicts(reason), reason)
        fine = ["The post reports the same release, a different angle on the same launch.",
                "Benchmark results for the model that is the story's subject, though it does not mention the "
                "open-weights status.",
                "A user's hands-on run of the released model rather than the release itself.",
                "The same release as the story, with the paper only as background.",
                "Both stories cover the single release and differ only in headline framing.",
                "A one-line reaction to the model, whose subject is its usability, not a distinct release event.",
                "The post reports the statement, which is the story's event; the CEO is only background.",
                "Post reports the release, with the earlier leak as background.",
                "", None]
        for reason in fine:
            self.assertFalse(D.contradicts(reason), reason)

    def test_a_story_changing_answer_counts_only_once_asked_again_and_agreeing(self):
        """A story-changing answer counts only when a second answer agrees (0112). (verdict, ask again)."""
        c = D.Config()
        same, same2 = v("same_event", 0.9, call="c1"), v("same_event", 0.8, call="c2")
        self.assertEqual(D.settle("join", [same], c), (None, True))                      # once: not yet
        got, again = D.settle("join", [same, same2], c)
        self.assertEqual((got.relation, got.p, got.call, again), ("same_event", 0.8, "c1", False))   # the lower p
        no = v("different", 0.2, call="c2")
        self.assertEqual(D.settle("pair", [same, no], c), (no, False))                   # disagrees: the "no" counts
        dev = v("development", 0.9, call="c2")
        # "both about": a join's two answers agree whatever their relations, at the lower p, the one that says less
        got, again = D.settle("join", [same, dev], c)
        self.assertEqual((got.relation, got.p, got.call, again), ("development", 0.9, "c1", False))
        reaction = v("reaction", 0.7, call="c1")
        self.assertEqual(D.settle("join", [reaction, same2], c)[0].relation, "reaction")
        # a pair needs "same event" twice: its development never counts, and isn't asked again
        self.assertEqual(D.settle("pair", [same, dev], c), (None, False))
        self.assertEqual(D.settle("pair", [dev], c), (None, False))
        self.assertEqual(D.settle("pair", [dev, same2], c), (None, True))                # a third ask
        self.assertEqual(D.settle("pair", [dev, same2, same], c)[0].relation, "same_event")
        self.assertEqual(D.settle("join", [same, v("mention", 0.2), same2], c), (None, False))   # three asks at most
        against = v("same_event", 0.9, "unrelated to the story's release", call="c1")
        self.assertEqual(D.settle("join", [against], c), (None, True))                   # never accepted: asked again
        self.assertEqual(D.settle("join", [against, same2], c), (None, True))
        self.assertEqual(D.settle("join", [against, same2, same], c)[0].relation, "same_event")
        self.assertEqual(D.settle("join", [against, same], D.Config(confirm=False)), (same, False))
        # a merge: "same event" at 0.85 changes stories; a development at the bar is a connection, never asked again
        m = v("same_event", 0.9, call="c1")
        self.assertEqual(D.settle("merge", [m], c), (None, True))
        self.assertEqual(D.settle("merge", [m, v("same_event", 0.86)], c)[0].p, 0.86)
        self.assertEqual(D.settle("merge", [v("development", 0.9)], c), (v("development", 0.9), False))
        # an answer that changes nothing is final at once; the prototype asked once and read no reason
        self.assertEqual(D.settle("join", [no], c), (no, False))
        self.assertEqual(D.settle("join", [against], D.Config.prototype()), (against, False))

    def test_a_verdict_reads_the_confidence_as_the_prototype(self):
        self.assertAlmostEqual(D.Verdict.of({"relation": "same_event", "confidence": 70}).p, 0.70)
        self.assertAlmostEqual(D.Verdict.of({"relation": "different", "confidence": 70}).p, 0.30)
        self.assertAlmostEqual(D.Verdict.of({"relation": "mention"}).p, 0.50)


class Tags(unittest.TestCase):
    def test_the_five_tags(self):
        ix_of = {"a": "R1", "b": "R1", "c": "R2", "d": "R2"}
        ix_rows = {"R1": {"a", "b"}, "R2": {"c", "d"}}
        x_of = {"a": "X1", "b": "X1", "c": "X2", "d": "X3", "e": "X4"}
        self.assertEqual(N.tag(["a", "b"], x_of, "X1", ix_of, ix_rows), "SAME")
        self.assertEqual(N.tag(["e", "f"], x_of, "X4", ix_of, ix_rows), "NEW")
        self.assertEqual(N.tag(["a", "c"], x_of, "X5", ix_of, ix_rows), "MERGED")
        self.assertEqual(N.tag(["c", "x"], x_of, "X2", ix_of, ix_rows), "SPLIT")
        self.assertEqual(N.tag(["a", "b", "z"], {**x_of, "z": "X1"}, "X1", ix_of, ix_rows), "CHANGED")


def checksums(cur, skip_prefix="mx_"):
    """{table: md5 of its rows} of every table but Mark X's."""
    cur.execute("SELECT relname FROM pg_class WHERE relnamespace = current_schema()::regnamespace AND relkind = 'r' ORDER BY 1")
    out = {}
    for (table,) in cur.fetchall():
        if table.startswith(skip_prefix):
            continue
        cur.execute(sql.SQL("SELECT count(*), md5(coalesce(string_agg(h, '' ORDER BY h), '')) "
                            "FROM (SELECT md5(x::text) h FROM {} x) s").format(sql.Identifier(table)))
        out[table] = cur.fetchone()
    return out


@requires_test_db
class Job(unittest.TestCase):
    """The job on a test database, in one transaction rolled back after each test."""

    def setUp(self):
        self.conn = psycopg.connect(db_url())
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        self.cur = self.conn.cursor()
        clear_tables(self.cur, MX_TABLES)
        schemas.load_guides(self.cur)
        self.now = T + 30 * H

    def test_a_question_asked_under_judge_read_v1_is_read_never_asked_again(self):
        """join and pair ask judge-read-v2; a question already asked under v1 keeps its task and answer (0258)."""
        from insight_core.markx import incremental
        old, new = "STORY\nHeadline: old question", "STORY\nHeadline: new question"
        tid, _ = repo.add_task(self.cur, kind="pair", guide="judge-read-v1", subject_kind="post_post", input=old)
        ans = {"relation": "same_event", "confidence": 90, "reason": "v1"}
        call = repo.add_call(self.cur, task_id=tid, executor="claude-code", model="haiku", valid=True, answer=ans)
        repo.answer_task(self.cur, tid)
        ask = D.Ask(self.cur, self.now)
        self.assertEqual(ask.answer("pair", old), (ans, str(call)))
        self.assertIsNone(ask.answer("pair", new))
        self.assertEqual(ask.added["pair"], 1)
        self.cur.execute("SELECT guide, count(*) FROM mx_tasks WHERE kind = 'pair' GROUP BY guide ORDER BY guide")
        self.assertEqual(self.cur.fetchall(), [("judge-read-v1", 1), ("judge-read-v2", 1)])
        state = incremental.State(db="t", key="k")
        incremental.refresh(self.cur, state)
        memo_ask = D.Ask(self.cur, self.now, memo=state)
        self.assertEqual(memo_ask.answer("pair", old), (ans, str(call)))
        self.assertIsNone(memo_ask.answer("pair", new))
        self.assertEqual(memo_ask.added["pair"], 0)   # the v2 task already asks it

    def test_an_unquoted_story_changing_answer_is_asked_under_the_current_guide(self):
        """A story-changing v1 answer is asked again under judge-read-v2 (a new task, the v1 task never reopened);
        the v1 verdict counts until v2 is answered (v10.34)."""
        from insight_core.markx import incremental
        text = "STORY\nHeadline: Cursor added Model 5.2\n\nPOST\nPlatform: x | Source: Lab (X)\nTitle: Model 5.2 found it"
        tid, _ = repo.add_task(self.cur, kind="pair", guide="judge-read-v1", subject_kind="post_post", input=text)
        wrong = {"relation": "same_event", "confidence": 90,
                 "reason": "Post announces Model 5.2 availability in Cursor, matching the story."}
        c1 = repo.add_call(self.cur, task_id=tid, executor="claude-code", model="haiku", valid=True, answer=wrong)
        repo.add_call(self.cur, task_id=tid, executor="claude-code", model="haiku", valid=True,
                      answer=dict(wrong, confidence=88, reason="Post reports the finding."))
        repo.answer_task(self.cur, tid)
        self.assertTrue(validate.unquoted("pair", wrong))
        self.assertFalse(validate.unquoted("pair", dict(wrong, post_quote="Model 5.2 found it")))
        self.assertFalse(validate.unquoted("merge", wrong))          # merge's guide quotes nothing

        def ask_it(memo=None):
            ask = D.Ask(self.cur, self.now, memo=memo)
            qs = D.Questions.__new__(D.Questions)
            qs.ask, qs.config = ask, D.Config()
            q = D.Question("pair:a:p", "pair", post="p", anchor="a")
            return qs.settled(q, text, a=None, b=None, priority=0), ask

        v, ask = ask_it()
        self.assertEqual((v.relation, v.p, str(v.call)), ("same_event", 0.88, str(c1)))   # counts meanwhile
        self.assertEqual((ask.reasked["pair"], ask.again), (1, {}))                       # v1 never reopened
        self.cur.execute("SELECT guide, status FROM mx_tasks WHERE kind = 'pair' ORDER BY guide")
        self.assertEqual(self.cur.fetchall(), [("judge-read-v1", "answered"), ("judge-read-v2", "open")])
        state = incremental.State(db="t", key="k")
        incremental.refresh(self.cur, state)
        v, ask = ask_it(state)                                    # the incremental index: the answered task first
        self.assertEqual((v.relation, str(v.call), ask.reasked["pair"]), ("same_event", str(c1), 0))
        self.cur.execute("SELECT id FROM mx_tasks WHERE guide = 'judge-read-v2'")
        v2 = self.cur.fetchone()[0]
        right = {"relation": "different", "confidence": 95, "post_quote": "Model 5.2 found it",
                 "reason": "The post is a finding, the story is Cursor availability."}
        c2 = repo.add_call(self.cur, task_id=v2, executor="claude-code", model="haiku", valid=True, answer=right)
        repo.answer_task(self.cur, v2)
        v, ask = ask_it()
        self.assertEqual((v.relation, str(v.call), ask.reasked["pair"]), ("different", str(c2), 0))
        state = incremental.State(db="t", key="k")
        incremental.refresh(self.cur, state)
        self.assertEqual(str(ask_it(state)[0].call), str(c2))

    def test_refusals_open_and_close_never_deleted(self):
        """A run's refusals become current; one no longer found closes; untouched stories keep theirs (0217)."""
        s1, s2, s3, far = (str(uuid.uuid4()) for _ in range(4))
        a, b = sorted([s1, s2])
        row = {"a": a, "b": b, "p": 0.9, "call": None, "tid": "merge:x:y", "reason": "two events",
               "shown": {"a": ["p1"], "b": ["p2"]}}
        self.assertEqual(D.persist_refusals(self.cur, None, [row], {s1, s2, s3}, self.now), {"opened": 1})
        self.assertEqual(D.persist_refusals(self.cur, None, [row], {s1, s2, s3}, self.now), {})
        other = dict(row, shown={"a": ["p1", "p3"], "b": ["p2"]})
        self.assertEqual(D.persist_refusals(self.cur, None, [other], {s1, s2}, self.now + H), {"closed": 1, "opened": 1})
        self.cur.execute("INSERT INTO mx_refusals (a, b, p, shown) VALUES (%s, %s, 0.8, '{}')", (s3, far))
        self.assertEqual(D.persist_refusals(self.cur, None, [], {s1, s2}, self.now + 2 * H), {"closed": 1})
        self.cur.execute("SELECT count(*), count(*) FILTER (WHERE valid_to IS NULL) FROM mx_refusals")
        self.assertEqual(self.cur.fetchone(), (3, 1))   # the untouched pair's stays current

    def post(self, hours, title, *, platform="telegram"):
        source = insert_scratch_source(self.cur, platform=platform, settings_json=json.dumps({"display_name": "Example"}))
        url = f"https://test.invalid/mark-x/{uuid.uuid4().hex}"
        # each post a text of its own: posts of one text are near-copies, never checked
        body = title + ". " + " ".join(f"word{k}{url[-6:]}" for k in range(LONG))
        self.cur.execute("INSERT INTO posts (source_id, url, normalized_url, title, content, published_at) "
                         "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id", (source, url, url, title, body, T + hours * H))
        pid = str(self.cur.fetchone()[0])
        from insight_core.db.repo_post_parts import PostPartsRepository
        PostPartsRepository.write(self.cur, [pid])
        return pid

    def ix_story(self, *members, reason="citation"):
        self.cur.execute("SELECT min(published_at) FROM posts WHERE id = ANY(%s::uuid[])", (list(members),))
        self.cur.execute("INSERT INTO stories (id, first_at, voices) VALUES (%s, %s, %s)",
                         (members[0], self.cur.fetchone()[0], len(members)))
        for n, m in enumerate(members):
            self.cur.execute("INSERT INTO story_posts (post_id, story_id, role, voice, parent_id, parent_reason) "
                             "VALUES (%s, %s, 'report', %s, %s, %s)",
                             (m, members[0], f"v{n}", members[n - 1] if n else None, reason if n else None))
        return members[0]

    def answer(self, kind, answer_of):
        """Answer every open task of `kind` (answer_of(task) -> the answer) as the worker would, valid calls only."""
        self.cur.execute("SELECT id, kind, guide, input, a FROM mx_tasks WHERE kind = %s AND status = 'open'", (kind,))
        n = 0
        for tid, k, guide, text, a in self.cur.fetchall():
            ans = answer_of({"id": tid, "kind": k, "input": text, "a": a})
            call = repo.add_call(self.cur, task_id=tid, executor="claude-code", model="haiku", valid=True, answer=ans)
            repo.answer_task(self.cur, tid)
            tasks.record(self.cur, {"kind": k, "guide": guide, "a": a}, call, ans)
            n += 1
        return n

    def read_all(self, ids, kind="report", events="one"):
        for pid in ids:
            tasks.read_task(self.cur, pid)
        self.answer("read", lambda t: {"kind": kind, "events": events, "lang": "en", "items": [], "mentions": [],
                                       "main": {"headline_en": "Acme released Widget", "actors": ["Acme"],
                                                "object": "Widget", "action": "released"}})

    def go(self):
        return D.run(self.cur, now=self.now)

    def twice(self, kind, answer_of):
        """A story-changing answer counts once asked again (0112): answer, run, answer."""
        n = self.answer(kind, answer_of)
        self.go()
        return n + self.answer(kind, answer_of)

    def current(self):
        self.cur.execute("SELECT story_id::text, post_id::text, role, reason FROM mx_story_posts WHERE valid_to IS NULL")
        return self.cur.fetchall()

    def test_a_run_mirrors_mark_ix_then_checks_remove_with_the_row_kept(self):
        a, b, c = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 is out"), self.post(2, "Widget 4 hands-on")
        self.ix_story(a, b, c, reason="time")   # a guess no link backs: a check can remove it (0121 Decided 1)
        first = self.go()
        self.assertEqual(first["stories"], 1)
        self.assertEqual({(p, r) for _, p, _, r in self.current()}, {(a, "rule:none"), (b, "rule:time"), (c, "rule:time")})
        self.assertEqual(first["tasks_added"].get("check"), 2)          # b and c are uncertain members
        # the same run again changes nothing
        again = self.go()
        self.assertEqual(again["memberships"], {})
        # c's check says "different": c's membership closes, the row stays
        self.answer("check", lambda t: {"relation": "different" if c in str(t["a"]) else "same_event", "confidence": 90})
        third = self.go()
        self.assertEqual(third["changes"], {"remove": 1})
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b})
        self.cur.execute("SELECT valid_to IS NOT NULL FROM mx_story_posts WHERE post_id = %s", (c,))
        self.assertEqual(self.cur.fetchall(), [(True,)])

    def test_a_two_voice_storys_second_voice_goes_only_when_asked_twice_and_a_linked_one_stays_a_mention(self):
        """Removing a 2-voice story's second voice is asked again first; a linked member is demoted at most (0121)."""
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 is out")
        c, d = self.post(2, "Beta shipped Gizmo 2"), self.post(3, "Gizmo 2 hands-on")
        self.ix_story(a, b)                                  # b cites a's page
        self.ix_story(c, d, reason="time")                  # d joined by its time only
        self.go()
        different = lambda t: {"relation": "different", "confidence": 95, "reason": "another event"}   # noqa: E731
        self.assertEqual(self.answer("check", different), 2)
        first = self.go()
        self.assertEqual(first["changes"], {})                         # once is not enough
        self.assertEqual(first["tasks_reasked"], {"check": 2})
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b, c, d})
        self.assertEqual(self.answer("check", different), 2)
        out = self.go()
        # linked, b is a mention at most; d, joined by its time only, is removed. Each story is one post now: no row
        self.assertEqual(out["changes"], {"demote": 1, "remove": 1})
        self.assertEqual(self.current(), [])
        self.cur.execute("SELECT count(*) FROM mx_calls c JOIN mx_tasks t ON t.id = c.task_id WHERE t.kind = 'check'")
        self.assertEqual(self.cur.fetchone()[0], 4)                    # every call kept

    def test_a_second_answer_that_keeps_the_second_voice_keeps_the_story(self):
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 is out")
        self.ix_story(a, b, reason="time")
        self.go()
        self.answer("check", lambda t: {"relation": "different", "confidence": 95, "reason": "another event"})
        self.go()
        self.answer("check", lambda t: {"relation": "same_event", "confidence": 80, "reason": "the same release"})
        out = self.go()
        self.assertEqual(out["changes"], {})
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b})
        self.assertEqual(out["news"]["rows"], 1)

    def test_a_rows_headline_comes_from_its_main_story_not_its_first_posts(self):
        """A row whose first post joined by a name takes the headline of the story holding most of its voices (0121)."""
        a, b, c = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 is out"), self.post(2, "Widget 4 hands-on")
        sid = repo.add_story(self.cur, first_at=T, run_id=repo.start_run(self.cur, code_version="t", config={}))
        repo.set_story_headline(self.cur, sid, headline="Acme releases Widget 4")
        row = {"id": a, "posts": [{"post_id": a, "voice": "v0", "story": None},
                                  {"post_id": b, "voice": "v1", "story": str(sid)},
                                  {"post_id": c, "voice": "v2", "story": str(sid)}]}
        self.assertEqual(N.main_story(row), str(sid))
        self.assertEqual(N.headlines(self.cur, [row])[a], {"text": "Acme releases Widget 4", "from": "haiku"})

    def test_an_address_is_no_row_title_while_the_row_has_a_title(self):
        """0280 K3: a lead whose title is "alpo.ge/remark.pdf" gives way to a row post's own title; the main News
        reads the row's headline by its run (row_titles), and a Haiku headline titles it (K2)."""
        a, b = self.post(0, "alpo.ge/remark.pdf"), self.post(1, "Levent Alpöge posts a proof of the Riemann hypothesis")
        self.cur.execute("UPDATE post_parts SET title = 'alpo.ge/remark.pdf' WHERE post_id = %s", (a,))   # a link tweet
        row = {"id": a, "posts": [{"post_id": a, "voice": "v0", "story": None},
                                  {"post_id": b, "voice": "v1", "story": None}]}
        self.assertEqual(N.headlines(self.cur, [row])[a],
                         {"text": "Levent Alpöge posts a proof of the Riemann hypothesis", "from": "post title"})
        run = str(repo.start_run(self.cur, code_version="t", config={}))
        repo.add_news_rows(self.cur, run, [{**row, "first_at": T, "voices": 2, "reports": 2, "shares": 0,
                                            "mentions": 0, "score": 2.0, "tag": "NEW",
                                            "posts": [{**p, "role": "report", "name": None, "position": n}
                                                      for n, p in enumerate(row["posts"])]}])
        self.assertEqual(N.row_titles(self.cur, run, [a])[a]["from"], "post title")
        self.assertEqual(N.row_titles(self.cur, None, [a]), {})
        from insight_core.services.news_service import NewsService
        items = [{"title": "alpo.ge/remark.pdf", "story": {"id": a}}]
        NewsService.titled(self.cur, run, items)
        self.assertEqual(items[0]["title"], "Levent Alpöge posts a proof of the Riemann hypothesis")
        sid = repo.add_story(self.cur, first_at=T, run_id=run)
        repo.set_story_headline(self.cur, sid, headline="Levent Alpöge claims a Riemann hypothesis proof with Claude")
        self.cur.execute("UPDATE mx_news SET posts = jsonb_set(jsonb_set(posts, '{0,story}', to_jsonb(%s::text)), "
                         "'{1,story}', to_jsonb(%s::text)) WHERE run_id = %s", (str(sid), str(sid), run))
        items = [{"title": "Совет директоров Nvidia одобрил", "story": {"id": a}}]
        NewsService.titled(self.cur, run, items)
        self.assertEqual(items[0]["title"], "Levent Alpöge claims a Riemann hypothesis proof with Claude")

    def test_what_an_address_title_is(self):
        for t in ("alpo.ge/remark.pdf", "nitter.net/i/article/212463487068…", "https://x.com/a/status/1", "remark.pdf",
                  "github.com/NVIDIA/kumo-engine"):
            self.assertTrue(N.address_title(t), t)
        for t in ("Grok-4.7", "Pruna-Qwen-Image-2.1", "GPT 6.2 is out", "", None, "Claude Fable 5.2 is now #1"):
            self.assertFalse(N.address_title(t), t)

    def test_every_news_row_gets_a_headline_task(self):
        """A row of posts in no 2+ voice story is asked a headline of its own, found again by its input (0121)."""
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 is out")
        row = {"id": a, "posts": [{"post_id": a, "voice": "v0", "story": None},
                                  {"post_id": b, "voice": "v1", "story": None}]}
        self.assertEqual(N.headlines(self.cur, [row])[a]["from"], "lead title")
        ask = D.Ask(self.cur, self.now)
        self.assertEqual(N.ask_row_headlines(self.cur, [row], ask, headed=set()), {"asked": 1, "answered": 0})
        self.assertEqual(ask.added["headline"], 1)
        self.answer("headline", lambda t: {"id": "x", "headline_en": "Acme releases Widget 4"})
        self.assertEqual(N.ask_row_headlines(self.cur, [row], D.Ask(self.cur, self.now), headed=set()),
                         {"asked": 1, "answered": 1})
        self.assertEqual(N.headlines(self.cur, [row])[a], {"text": "Acme releases Widget 4", "from": "haiku"})
        # a row whose main story is asked a headline of its own is not asked again
        sid = repo.add_story(self.cur, first_at=T, run_id=repo.start_run(self.cur, code_version="t", config={}))
        row2 = {"id": b, "posts": [{"post_id": b, "voice": "v1", "story": str(sid)},
                                   {"post_id": a, "voice": "v0", "story": str(sid)}]}
        self.assertEqual(N.ask_row_headlines(self.cur, [row2], D.Ask(self.cur, self.now), headed={str(sid)}),
                         {"asked": 0, "answered": 0})

    def test_a_run_asks_no_second_headline_for_a_row_whose_main_story_has_its_own(self):
        """The job: every News row it writes is asked a headline, or its main story is (here: a story of 2 voices)."""
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 by Acme is here")
        self.ix_story(a, b)
        out = self.go()
        self.assertEqual(out["news"]["rows"], 1)
        self.assertEqual(out["tasks_added"].get("headline"), 1)        # the story's own (2 voices): not twice
        self.assertEqual(out["news"]["row_headlines"], {"asked": 0, "answered": 0})

    def link(self, pid, url):
        self.cur.execute("INSERT INTO post_links (post_id, target_url, target_site, position, link_text) "
                         "VALUES (%s, %s, 'test.invalid', 0, NULL)", (pid, url))

    def test_two_stories_linking_one_document_within_30_days_are_asked_a_merge(self):
        """A document's later analyses linking the same document page within 30 days are a merge question, never a rule
        (0121; off by default)."""
        a, b = self.post(0, "Acme files its prospectus"), self.post(1, "Acme's prospectus is out")
        c, d = self.post(24 * 20, "Reading the prospectus, part 1"), self.post(24 * 20 + 1, "Prospectus notes")
        e, f = self.post(24 * 20 + 2, "Gizmo 2 launches"), self.post(24 * 20 + 3, "Gizmo 2 hands-on")
        for pid in (a, c):
            self.link(pid, "https://records.test.invalid/documents/acme-prospectus-2100")
        self.link(e, "https://news.test.invalid/2100/03/gizmo-2")          # an article: no document
        self.link(b, "https://news.test.invalid/2100/03/gizmo-2")
        self.ix_story(a, b), self.ix_story(c, d), self.ix_story(e, f)
        self.read_all([a, b, c, d, e, f])
        self.now = T + 24 * 21 * H
        on = replace(D.Config(), document_merges=True)
        D.run(self.cur, now=self.now, config=on)
        self.answer("card", lambda t: {"headline_en": "Acme files a prospectus", "actors": ["Acme"],
                                       "object": "prospectus", "action": "filed", "odd": []})
        self.assertNotIn("merge", D.run(self.cur, now=self.now)["questions"], "off by default (the owner, 2026-11-06)")
        out = D.run(self.cur, now=self.now, config=on)
        self.assertEqual(out["questions"].get("merge"), 1)
        self.cur.execute("SELECT a::text, b::text FROM mx_tasks WHERE kind = 'merge'")
        self.assertEqual(self.cur.fetchall(), [(a, c)])

    def edge_row(self, first_hours):
        """Mark IX's story (a, b) inside News' window and e, of no story, joined by a surging name at `first_hours`."""
        self.now = T + 30 * H + timedelta(days=30)
        e = self.post(first_hours, "Gizmo 9 announced")
        a, b = self.post(40, "Gizmo 9 is out"), self.post(41, "Gizmo 9 hands-on")
        self.ix_story(a, b)
        self.cur.execute("INSERT INTO news_surges (name, at, posts, usual) VALUES ('gizmo 9', %s, %s::uuid[], 0)",
                         (T + first_hours * H, [e, a, b]))
        return e, a, b

    def test_mark_x_news_reads_the_edge_before_the_window_as_mark_ix_does(self):
        """A row whose first post is before the window and joins by a surging name is not tagged NEW (0124)."""
        from insight_core.markx import incremental
        from insight_core.services.news_service import NewsService
        from insight_core.utils.story_rules import Story, story_times
        e, a, b = self.edge_row(20)
        out = self.go()
        self.assertEqual(out["news"]["rows"], 0, out["news"])
        # Mark IX's own code over the same posts makes no row either: the row begins before the window
        sp = N._story_posts(self.cur, [e, a, b])
        ps = sorted([sp[a], sp[b]], key=lambda p: p.t)
        story = Story(id=a, first_at=story_times(ps)[ps[0].id], posts=ps, voices=0, roles={}, reasons={}, mentions=set())
        made = NewsService.rows(posts=list(sp.values()), stories=[story], found=incremental.surges(self.cur, None),
                                since=self.now - timedelta(days=30))
        self.assertEqual(made, [])

    def test_a_post_of_no_story_inside_the_window_still_joins_the_row(self):
        e, a, b = self.edge_row(35)          # 5 h inside the window
        out = self.go()
        self.assertEqual(out["news"]["rows"], 1, out["news"])
        rows = repo.news_rows(self.cur, N.last_written(self.cur))
        self.assertEqual({p["post_id"] for p in rows[0]["posts"]}, {e, a, b})

    def test_a_pair_makes_a_new_story_and_news_tags_it(self):
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 by Acme is here")
        repo.add_candidate(self.cur, kind="post_post", a=a, b=b, source="embedding", score=0.8)
        self.read_all([a, b])
        self.go()
        self.twice("pair", lambda t: {"relation": "same_event", "confidence": 90, "reason": "same release"})
        out = self.go()
        self.assertEqual(out["changes"], {"new_pair": 1})
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b})
        self.assertEqual({r for _, _, _, r in self.current()}, {"judge:pair"})
        self.assertEqual(out["news"]["tags"], {"NEW": 1})
        self.assertTrue(out["news"]["written"])
        self.assertFalse(self.go()["news"]["written"])                # the same rows are not written again

    def test_removals_made_under_bugs_2_and_3_are_re_decided_by_the_next_run(self):
        """Answers to a check that showed an empty story, or about a copy, are not trusted (0112)."""
        a, b, c = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 hands-on"), self.post(2, "Widget 4 price")
        d = self.post(3, "Acme released Widget 4")
        self.cur.execute("UPDATE posts SET content = (SELECT content FROM posts WHERE id = %s) WHERE id = %s", (a, d))
        from insight_core.db.repo_post_parts import PostPartsRepository
        self.cur.execute("DELETE FROM post_parts WHERE post_id = %s", (d,))
        PostPartsRepository.write(self.cur, [d])
        story = self.ix_story(a, b, c, d, reason="time")
        self.cur.execute("UPDATE story_posts SET role = 'share' WHERE story_id = %s AND post_id <> %s", (story, b))
        first = self.go()
        sid = {s for s, _, _, _ in self.current()}.pop()
        # old questions and answers: b against an empty story, d against the story, both "different"
        text = tasks.load_posts(self.cur, [a, b, c, d])
        old = {b: tasks.check_input(text[b], []), d: tasks.check_input(text[d], [text[b]])}
        self.assertIn("Headline: \n", old[b])
        for pid, question in old.items():
            tid, new = tasks.add(self.cur, "check", question, a=pid)
            self.assertTrue(new)
            call = repo.add_call(self.cur, task_id=tid, executor="claude-code", model="haiku", valid=True,
                                 answer={"id": "x", "relation": "different", "confidence": 90, "reason": "no relation"})
            repo.answer_task(self.cur, tid)
            repo.close_membership(self.cur, story_id=sid, post_id=pid, at=self.now)   # the old removal
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, c})
        self.cur.execute("SELECT a::text FROM mx_tasks WHERE kind = 'check' AND status = 'open'")
        self.assertEqual({r[0] for r in self.cur.fetchall()}, {b, c})      # d, a copy of a, is never asked
        again = self.go()
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b, c, d})   # not trusted: members again
        self.assertNotIn("remove", again["changes"])
        self.cur.execute("SELECT count(*) FROM mx_story_posts WHERE post_id = ANY(%s::uuid[]) AND valid_to IS NOT NULL",
                         ([b, d],))
        self.assertEqual(self.cur.fetchone()[0], 2)                        # the closed rows stay
        self.answer("check", lambda t: {"relation": "same_event" if str(t["a"]) == b else "different", "confidence": 90})
        third = self.go()
        self.assertEqual(third["changes"], {"remove": 1})                  # c, asked once, says different
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b, d})
        self.assertEqual(first["tasks_added"].get("check"), 2)

    def test_a_pair_counts_only_once_asked_again(self):
        """A story-changing answer reopens its task; an agreeing next answer makes the story (0112)."""
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 by Acme is here")
        c, d = self.post(2, "Beta shipped Gizmo 2"), self.post(3, "Gizmo 2 by Beta is out")
        repo.add_candidate(self.cur, kind="post_post", a=a, b=b, source="embedding", score=0.8)
        repo.add_candidate(self.cur, kind="post_post", a=c, b=d, source="embedding", score=0.8)
        self.read_all([a, b, c, d])
        self.go()
        self.answer("pair", lambda t: {"relation": "same_event", "confidence": 90, "reason": "same release"})
        first = self.go()
        self.assertEqual(first["changes"], {})                         # once is not enough
        self.assertEqual(first["tasks_reasked"], {"pair": 2})
        self.assertEqual(self.current(), [])
        self.cur.execute("SELECT status, (SELECT count(*) FROM mx_calls c WHERE c.task_id = t.id) FROM mx_tasks t "
                         "WHERE kind = 'pair'")
        self.assertEqual(self.cur.fetchall(), [("open", 1), ("open", 1)])
        self.assertEqual(self.go()["tasks_reasked"], {})               # open: not asked again twice
        self.answer("pair", lambda t: {"relation": "same_event" if a in str(t["a"]) else "different",
                                       "confidence": 85, "reason": "same release"})
        out = self.go()
        self.assertEqual(out["changes"], {"new_pair": 1})
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b})
        self.cur.execute("SELECT sp.p, c.answer->>'confidence' FROM mx_story_posts sp JOIN mx_calls c ON c.id = sp.call_id "
                         "WHERE sp.valid_to IS NULL AND sp.reason = 'judge:pair'")
        self.assertEqual(sorted(self.cur.fetchall()), [(0.85, "90"), (0.85, "90")])   # the lower p, the first call
        self.assertEqual(self.go()["changes"], {"new_pair": 1})        # settled: nothing asked again
        self.cur.execute("SELECT count(*) FROM mx_tasks WHERE kind = 'pair' AND status <> 'answered'")
        self.assertEqual(self.cur.fetchone()[0], 0)

    def test_an_answer_whose_reason_says_another_story_never_counts(self):
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 by Acme is here")
        repo.add_candidate(self.cur, kind="post_post", a=a, b=b, source="embedding", score=0.8)
        self.read_all([a, b])
        self.go()
        said = {"relation": "same_event", "confidence": 90, "reason": "a ternary model, not Widget; Acme is absent from it"}
        for _ in range(3):
            self.answer("pair", lambda t: said)
            self.assertEqual(self.go()["changes"], {})
        self.cur.execute("SELECT status FROM mx_tasks WHERE kind = 'pair'")
        self.assertEqual(self.cur.fetchall(), [("answered",)])        # three asks, then it rests

    def test_a_short_pair_is_never_asked(self):
        a = self.post(0, "Widget")
        b = self.post(1, "Acme released Widget 4")
        self.cur.execute("UPDATE posts SET content = 'Image' WHERE id = %s", (a,))
        from insight_core.db.repo_post_parts import PostPartsRepository
        self.cur.execute("DELETE FROM post_parts WHERE post_id = %s", (a,))
        PostPartsRepository.write(self.cur, [a])
        repo.add_candidate(self.cur, kind="post_post", a=a, b=b, source="embedding", score=0.95)
        self.read_all([a, b])
        self.assertNotIn("pair", self.go()["tasks_added"])

    def test_mark_ix_tables_are_identical_before_and_after_runs(self):
        a, b, c = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 is out"), self.post(2, "Another thing")
        self.ix_story(a, b)
        repo.add_candidate(self.cur, kind="post_post", a=b, b=c, source="embedding", score=0.8)
        self.read_all([a, b, c])
        before = checksums(self.cur)
        self.go()
        self.answer("check", lambda t: {"relation": "different", "confidence": 95})
        self.twice("join", lambda t: {"relation": "same_event", "confidence": 95})
        self.go()
        self.assertEqual(checksums(self.cur), before)

    def test_every_membership_names_a_rule_or_a_valid_call(self):
        a, b = self.post(0, "Acme released Widget 4"), self.post(1, "Widget 4 by Acme")
        repo.add_candidate(self.cur, kind="post_post", a=a, b=b, source="embedding", score=0.8)
        self.read_all([a, b])
        self.go()
        self.twice("pair", lambda t: {"relation": "same_event", "confidence": 90})
        self.go()
        self.assertEqual({p for _, p, _, _ in self.current()}, {a, b})
        self.cur.execute("""SELECT count(*) FROM mx_story_posts sp LEFT JOIN mx_calls c ON c.id = sp.call_id
                             WHERE sp.valid_to IS NULL AND NOT (sp.reason LIKE 'rule:%%' OR c.valid)""")
        self.assertEqual(self.cur.fetchone()[0], 0)

    def vector(self, pid, k):
        v = [0.0] * 1024
        v[0], v[k] = 1.0, 0.2
        repo.put_embedding(self.cur, post_id=pid, model=D.MODEL, text_hash="h-" + pid, vector=v, model_sha256="a" * 64)

    def test_connect_questions_are_capped_a_run_newest_pairs_first(self):
        keys = []
        for n in range(3):                                   # three 2-voice stories a day apart, all alike
            a, b = self.post(24 * n - 60, f"Story {n} first"), self.post(24 * n - 59, f"Story {n} second")
            self.vector(a, 1 + 2 * n)
            self.vector(b, 2 + 2 * n)
            keys.append((self.ix_story(a, b), b))
        out = D.run(self.cur, config=D.Config(connect_new=1), now=self.now)
        self.assertEqual(out["tasks_added"].get("connect"), 1)
        self.assertEqual(out["tasks_waiting"].get("connect"), 2)
        self.cur.execute("SELECT a::text, b::text FROM mx_tasks WHERE kind = 'connect'")
        self.assertEqual(self.cur.fetchall(), [(keys[1][0], keys[2][0])])     # the newest pair: stories 1 and 2
        self.cur.execute("SELECT config->>'connect_new', config->>'connect_voices' FROM mx_runs")
        self.assertEqual(self.cur.fetchall(), [("1", "2")])                   # the setting is the run's config
        again = D.run(self.cur, config=D.Config(connect_new=1), now=self.now)
        self.assertEqual(again["tasks_added"].get("connect"), 1)              # the next run asks the next newest
        self.cur.execute("SELECT count(*) FROM mx_tasks WHERE kind = 'connect'")
        self.assertEqual(self.cur.fetchone()[0], 2)

    def test_a_connect_pair_whose_first_posts_are_far_apart_is_settled_when_on_counted_in_shadow(self):
        def put(pid, k, w):
            v = [0.0] * 1024
            v[0], v[k] = 1.0, w
            repo.put_embedding(self.cur, post_id=pid, model=D.MODEL, text_hash="h-" + pid, vector=v, model_sha256="a" * 64)
        for n in range(2):          # two stories alike as a whole (centroids 0.74) whose first posts are not (0.41)
            a, b = self.post(24 * n - 60, f"Story {n} first"), self.post(24 * n - 59, f"Story {n} second")
            put(a, 1 + n, 1.2)
            put(b, 5, 0.0)
            self.ix_story(a, b)
        out = D.run(self.cur, config=D.Config(connect_settle_below=0.55), now=self.now)
        self.assertEqual((out["tasks_added"].get("connect"), out["tasks_settled"].get("connect")), (None, 1))
        out = D.run(self.cur, config=D.Config(), now=self.now)   # the default: Shadow, counted and asked
        self.assertEqual((out["tasks_added"].get("connect"), out["tasks_shadow_settled"].get("connect")), (1, 1))

    def test_no_new_connect_question_while_the_backlog_is_full(self):
        for n in range(3):                                   # three alike 2-voice stories: three pairs
            a, b = self.post(24 * n - 60, f"Story {n} first"), self.post(24 * n - 59, f"Story {n} second")
            self.vector(a, 1 + 2 * n)
            self.vector(b, 2 + 2 * n)
            self.ix_story(a, b)
        config = D.Config(connect_new=5, connect_open=2)
        first = D.run(self.cur, config=config, now=self.now)
        self.assertEqual((first["tasks_added"].get("connect"), first["tasks_waiting"].get("connect")), (2, 1))
        self.assertNotIn("connect", D.run(self.cur, config=config, now=self.now)["tasks_added"])   # 2 open: full
        self.assertEqual(len(repo.lease_tasks(self.cur, kinds=["connect"], limit=10, worker="w")), 2)   # leased still waits
        self.assertNotIn("connect", D.run(self.cur, config=config, now=self.now)["tasks_added"])
        self.cur.execute("SELECT id FROM mx_tasks WHERE kind = 'connect' LIMIT 1")
        repo.answer_task(self.cur, self.cur.fetchone()[0])                                   # one answered: room for one
        self.assertEqual(D.run(self.cur, config=config, now=self.now)["tasks_added"].get("connect"), 1)
        self.cur.execute("SELECT config->>'connect_open' FROM mx_runs LIMIT 1")
        self.assertEqual(self.cur.fetchone()[0], "2")

    def test_the_lock_skips_a_second_run(self):
        other = psycopg.connect(db_url())
        self.addCleanup(other.close)
        with other.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (D.LOCK_KEY,))
            try:
                self.assertIn("skipped", self.go())
            finally:
                cur.execute("SELECT pg_advisory_unlock(%s)", (D.LOCK_KEY,))


@requires_test_db
class Snapshot(unittest.TestCase):
    """A run reads one snapshot (REPEATABLE READ): a story-job commit landing mid-run is not seen by that run, and a
    task the worker's planner commits mid-run is taken, not a failed run. Committed rows, removed after."""

    def setUp(self):
        self.other = psycopg.connect(db_url(), autocommit=True)
        self.addCleanup(self.other.close)
        self.cur = self.other.cursor()
        tables = ", ".join(MX_TABLES + ("mx_inc_state", "mx_inc_posts", "mx_inc_inputs", "mx_inc_copies",
                                        "mx_inc_tasks"))
        clear_tables(self.cur, f"{tables}")
        self.addCleanup(clear_tables, self.cur, f"{tables}")
        schemas.load_guides(self.cur)
        from insight_core.markx import consumers   # Back in the news is off; these tests use its stage
        consumers.set_on(self.cur, "back", True)
        self.addCleanup(consumers.forget)
        self.now = T + 30 * H
        self.posts, self.sources = [], []
        self.addCleanup(self._clean)
        self.a, self.b, self.c = (self.post(n, f"Acme released Widget {n}") for n in range(3))
        self.story = self.a
        self.cur.execute("INSERT INTO stories (id, first_at, voices) VALUES (%s, %s, 2)", (self.story, T))
        self.cur.execute("INSERT INTO story_posts (post_id, story_id, role, voice, parent_id, parent_reason) VALUES "
                         "(%s, %s, 'report', 'v0', NULL, NULL), (%s, %s, 'report', 'v1', %s, 'citation')",
                         (self.a, self.story, self.b, self.story, self.a))

    def _clean(self):
        self.cur.execute("DELETE FROM story_posts WHERE story_id = %s", (self.story,))
        self.cur.execute("DELETE FROM stories WHERE id = %s", (self.story,))
        self.cur.execute("DELETE FROM post_parts WHERE post_id = ANY(%s::uuid[])", (self.posts,))
        self.cur.execute("DELETE FROM posts WHERE id = ANY(%s::uuid[])", (self.posts,))
        self.cur.execute("DELETE FROM sources WHERE id = ANY(%s::uuid[])", (self.sources,))

    def post(self, hours, title):
        source = insert_scratch_source(self.cur, platform="telegram", settings_json=json.dumps({"display_name": "Example"}))
        url = f"https://test.invalid/mark-x/{uuid.uuid4().hex}"
        # each post a text of its own: posts of one text are near-copies, never checked
        body = title + ". " + " ".join(f"word{k}{url[-6:]}" for k in range(LONG))
        self.cur.execute("INSERT INTO posts (source_id, url, normalized_url, title, content, published_at) "
                         "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id", (source, url, url, title, body, T + hours * H))
        pid = str(self.cur.fetchone()[0])
        from insight_core.db.repo_post_parts import PostPartsRepository
        PostPartsRepository.write(self.cur, [pid])
        self.posts.append(pid)
        self.sources.append(str(source))
        return pid

    def run_with(self, transaction, mid_run):
        """One run whose think() first lets `mid_run` commit on another connection, then counts the story's members
        on the run's own cursor: what the rest of the run reads."""
        seen = {}
        real = D.think

        def think(cur, world, config, ask, now, *rest, **kw):
            mid_run()
            cur.execute("SELECT count(*) FROM story_posts WHERE story_id = %s", (self.story,))
            seen["members"] = cur.fetchone()[0]
            return real(cur, world, config, ask, now, *rest, **kw)
        with mock.patch.object(D, "think", think), transaction() as cur:
            seen["out"] = D.run(cur, now=self.now)
        return seen

    def add_member(self):
        self.cur.execute("INSERT INTO story_posts (post_id, story_id, role, voice, parent_id, parent_reason) "
                         "VALUES (%s, %s, 'report', 'v2', %s, 'citation') ON CONFLICT DO NOTHING", (self.c, self.story, self.b))

    def test_a_story_change_committed_mid_run_is_not_seen_by_that_run(self):
        from insight_core.db import database
        seen = self.run_with(lambda: D.snapshot(db_url()), self.add_member)
        self.assertEqual(seen["out"]["isolation"], "repeatable read")
        self.assertEqual(seen["members"], 2)                       # the commit came after the run's snapshot
        self.cur.execute("DELETE FROM story_posts WHERE post_id = %s", (self.c,))
        control = self.run_with(lambda: database.transaction(db_url()), self.add_member)
        self.assertEqual(control["out"]["isolation"], "read committed")
        self.assertEqual(control["members"], 3)                    # what READ COMMITTED would have mixed in

    def test_a_task_the_planner_commits_mid_run_is_not_a_failed_run(self):
        def plan():   # the worker's check planner asks the run's own check first, and commits
            tasks.check_task(self.cur, self.b, [self.a])
        seen = self.run_with(lambda: D.snapshot(db_url()), plan)
        self.assertEqual(seen["out"]["tasks_raced"], {"check": 1})
        self.assertNotIn("check", seen["out"]["tasks_added"])
        self.cur.execute("SELECT count(*) FROM mx_tasks WHERE kind = 'check'")
        self.assertEqual(self.cur.fetchone()[0], 1)
        self.cur.execute("SELECT count(*) FROM mx_runs")
        self.assertEqual(self.cur.fetchone()[0], 1)                # the run committed


    # -- a concurrent update never loses the run ---------------------------------------------------------------
    def back_row(self):
        """A back row asking whether c brings the story (a, b) back: committed, no task yet."""
        self.cur.execute("""INSERT INTO mx_back (story, members, first_at, last_at, window_at, trig, posts)
                            VALUES (%s, %s::uuid[], %s, %s, %s, ARRAY['L'], %s::uuid[]) RETURNING id""",
                         (self.story, [self.a, self.b], T, T + H, T + 2 * H, [self.c]))
        return str(self.cur.fetchone()[0])

    def back_input(self):
        from insight_core.markx import back
        ps = tasks.load_posts(self.cur, [self.a, self.b, self.c])
        return back.render(sorted((ps[self.a], ps[self.b]), key=lambda p: (p.at, p.id)), [ps[self.c]])

    def test_the_cause_a_task_another_transaction_changed_since_the_snapshot_fails_its_insert(self):
        """In one REPEATABLE READ snapshot, inserting a task another transaction added or leased since is a
        serialization failure."""
        from insight_core.markx import back
        text = self.back_input()
        conn = psycopg.connect(db_url())
        self.addCleanup(conn.close)
        run = conn.cursor()
        run.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        run.execute("SELECT 1")                                       # the run's snapshot
        tid, _ = tasks.add(self.cur, back.KIND, text, a=self.story)  # a worker's lease plans it, and commits
        self.cur.execute("UPDATE mx_tasks SET status = 'leased', lease_until = now() + interval '5 minutes' "
                         "WHERE id = %s", (tid,))
        with self.assertRaises(psycopg.errors.SerializationFailure):
            tasks.add(run, back.KIND, text, a=self.story)
        conn.rollback()

    def test_a_back_question_another_transaction_asked_mid_run_is_left_for_the_next_run(self):
        from insight_core.markx import back
        row = self.back_row()
        text = self.back_input()

        def lease():   # a worker's lease plans the same back question mid-run, and commits
            tasks.add(self.cur, back.KIND, text, a=self.story)
        seen = self.run_with(lambda: D.snapshot(db_url()), lease)
        self.assertNotIn("deferred", seen["out"])
        self.assertEqual(seen["out"]["back"]["planned"], 0)
        self.cur.execute("SELECT count(*) FROM mx_runs WHERE finished_at IS NOT NULL")
        self.assertEqual(self.cur.fetchone()[0], 1)                # the run committed
        self.cur.execute("SELECT task_id FROM mx_back WHERE id = %s", (row,))
        self.assertIsNone(self.cur.fetchone()[0])                  # left for the next plan ...
        with D.snapshot(db_url()) as cur:
            D.run(cur, now=self.now)
        self.cur.execute("SELECT t.input_hash = encode(sha256(convert_to(%s, 'UTF8')), 'hex') FROM mx_back b "
                         "JOIN mx_tasks t ON t.id = b.task_id WHERE b.id = %s", (text, row))
        self.assertTrue(self.cur.fetchone()[0])                    # ... which points it at the lease's task

    def test_a_concurrent_update_of_a_row_a_stage_writes_defers_that_stage_never_the_run(self):
        from insight_core.markx import back

        def owner():   # another transaction writes the back stage's own clock mid-run, and commits
            repo.set_setting(self.cur, back.SINCE_KEY, "2100-01-01T00:00:00+00:00")
        seen = self.run_with(lambda: D.snapshot(db_url()), owner)
        out = seen["out"]
        self.assertIn("back", out["deferred"])
        self.assertIn("could not serialize", out["deferred"]["back"])
        self.assertIsNone(out["back"])
        self.assertIn("news", out)                                  # the stages after it ran
        self.cur.execute("SELECT count(*), max(counts->'run'->>'kind') FROM mx_runs WHERE finished_at IS NOT NULL")
        self.assertEqual(self.cur.fetchone(), (1, "full"))         # the run committed, its decisions kept
        self.cur.execute("SELECT count(*) FROM mx_story_posts WHERE valid_to IS NULL")
        self.assertGreater(self.cur.fetchone()[0], 0)
        self.cur.execute("SELECT s.run_id = r.id FROM mx_inc_state s, mx_runs r")
        self.assertTrue(self.cur.fetchone()[0])                    # and the state it leaves
        self.assertEqual(repo.get_setting(self.cur, back.SINCE_KEY), "2100-01-01T00:00:00+00:00")   # the other's
        with D.snapshot(db_url()) as cur:
            again = D.run(cur, now=self.now)
        self.assertEqual(again["run"]["kind"], "incremental")
        self.assertNotIn("deferred", again)                          # the next run does the back stage

    def test_a_stage_asked_skipped_is_deferred_and_the_run_kept(self):
        """A stage skipped two runs in a row over its limit is deferred, the run kept (0188)."""
        with D.snapshot(db_url()) as cur:
            out = D.run(cur, now=self.now, skip=["graph", "entities"])
        self.assertIn("skipped this run", out["deferred"]["graph"])
        self.assertIn("skipped this run", out["deferred"]["entities"])
        self.assertIsNone(out["graph"])
        self.assertNotIn("entities", out)
        self.assertIn("back", out)                                   # the other stages ran
        self.cur.execute("SELECT count(*) FROM mx_runs WHERE finished_at IS NOT NULL")
        self.assertEqual(self.cur.fetchone()[0], 1)


class Routes(unittest.TestCase):
    def test_the_page_routes_are_404_when_off(self):
        from insight_core.tests.test_markx_api import call
        with mock.patch.dict(os.environ, {"INSIGHT_MARKX": "off"}):
            for path in ("/api/markx/on", "/api/markx/news", "/api/markx/overview",
                         f"/api/markx/posts/{uuid.uuid4()}"):
                self.assertEqual(call("GET", path)[0], 404, path)



class GatesAndFolds(unittest.TestCase):
    """Owner 2026-12-03 (wayfinder news-duplicates-pipeline, tickets 02 and 04): a saved page never makes a story
    look older to Mark X's gates, and a story wholly inside another is that one's News row."""

    def test_a_story_starts_at_its_first_voiced_post_when_an_old_saved_page_leads_it(self):
        posts = {"s": post("s", "me", hours=-24 * 30, kind="saved"), "b": post("b", "x1"), "c": post("c", "x2", 1)}
        self.assertEqual(D.gate_start(posts, ["s", "b", "c"]), T)
        posts["s"] = post("s", "me", hours=-48, kind="saved")   # within 72 h: not background, the start
        self.assertEqual(D.gate_start(posts, ["s", "b", "c"]), T - 48 * H)
        only = {"s": post("s", "me", hours=-24 * 30, kind="saved"), "t": post("t", "me", kind="saved")}
        self.assertEqual(D.gate_start(only, ["s", "t"]), T - 24 * 30 * H, "no voiced post: its earliest")

    def test_the_second_pass_days_gate_reads_the_start_without_the_saved_page(self):
        posts = {"s": post("s", "me", hours=-24 * 30, kind="saved"), "b": post("b", "x1"), "c": post("c", "x2", 1),
                 "g": post("g", "x3", 2), "h": post("h", "x4", 3)}
        first = D.decide(posts, {"A": story("b", "c", "s")},
                         [(D.Question("pair:g:h", "pair", post="h", anchor="g"), v("same_event", 0.9))])
        within = lambda a, b: abs(a - b) <= timedelta(days=14)   # noqa: E731
        qs = D.plan_pass2(posts, first, lambda a, b: 0.95, within=within)
        self.assertEqual([(q.type, q.story) for q in qs], [("merge", "A")], "asked: its news began with the others'")
        self.assertEqual(qs[0].side[0], "s", "the sides keep first-post order: an asked question's text is unchanged")

    def test_a_story_wholly_inside_a_bigger_one_folds_into_it(self):
        st = lambda *ps: (list(ps), set())   # noqa: E731
        self.assertEqual(N.nested({"s1": st("a", "b"), "s2": st("a", "b", "c"), "s3": st("x", "y")}, "abcxy"),
                         {"s1": "s2"})
        self.assertEqual(N.nested({"k2": st("a", "b"), "k1": st("a", "b")}, "ab"), {"k2": "k1"}, "the same posts: the lower id")
        self.assertEqual(N.nested({"s0": st("a", "b"), "s1": st("a", "b", "c"), "s2": st("a", "b", "c", "d")}, "abcd"),
                         {"s0": "s2", "s1": "s2"}, "to the outermost")
        self.assertEqual(N.nested({"s1": st("a", "b", "z"), "s2": st("a", "b", "c")}, "abcz"), {}, "overlap is not nesting")
        self.assertEqual(N.nested({"s1": st("a", "b", "z"), "s2": st("a", "b", "c")}, "abc"), {"s1": "s2"},
                         "only the posts News reads count")
        self.assertEqual(N.nested({"s1": st("a"), "s2": st("a", "b")}, "ab"), {}, "a one-post story is no row of its own")

if __name__ == "__main__":
    unittest.main()
