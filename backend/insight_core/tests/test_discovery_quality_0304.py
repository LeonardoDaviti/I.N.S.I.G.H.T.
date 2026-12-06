"""Discovery suggestions' quality (0304): what People, makers, main-source, Reddit and track suggestions propose,
each rule on synthetic rows. Invented names and example domains only."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from insight_core.markx import discover_people as P
from insight_core.services import discover_main_source as M
from insight_core.utils import discover_rules as R

NOW = datetime(2100, 4, 1, 12, tzinfo=timezone.utc)
DAY = timedelta(days=1)
CODE = "git" + "hub.com/"


def hit(pid, key, *, word="x", source="s1", voice="", title="", where="track:Agents", how="quote"):
    return P.Hit(pid, where, key, word, how, f"https://example.org/{pid}", title or f"post {pid}", NOW, "", source,
                 voice)


# ---- 1. a code host owner's feed is no follow address ------------------------------------------------------------

class CodeOwners(unittest.TestCase):
    def test_a_code_host_owner_has_no_follow_address(self):
        got = P.followable(CODE + "acme-org", "code")
        self.assertEqual((got["address"], got["feed"], got["ready"]), (None, None, False))

    def test_a_person_is_followed_at_an_account_with_a_feed_never_the_code_host(self):
        s = P.Suggestion("person:e1", "code", "Jane Example", accounts={CODE + "janeex", "x.com/janeex"})
        with mock.patch("insight_core.ingestion.feed_finder.nitter_origin", return_value="https://bridge.local"):
            self.assertEqual(P.author_follow(s)["address"], "https://x.com/janeex")

    def test_an_org_only_on_the_code_host_follows_its_own_site_when_known_else_nothing(self):
        s = P.Suggestion("person:e2", "code", "Acme", accounts={CODE + "acme-org"})
        site = [{"key": "acme.example/blog/", "kind": "section", "state": "proven",
                 "follow": {"address": "https://acme.example/blog"}}]
        self.assertEqual(P.author_follow(s, site)["address"], "https://acme.example/blog")
        refused = [{**site[0], "state": "refused"}]
        self.assertIsNone(P.author_follow(s, refused)["address"])
        self.assertIsNone(P.shown(P.Suggestion(CODE + "acme-org", "code", "acme-org"))["follow"]["address"])


# ---- 5. a cross-posted piece is one voice ----------------------------------------------------------------------

class CrossPosts(unittest.TestCase):
    ROUNDUP = "Weekly roundup number 12: models, chips and policy"

    def test_one_roundup_posted_at_two_places_is_one_piece_and_one_voice(self):
        hits = [hit("a1", "x.com/quoted", source="newsletter", title=self.ROUNDUP),
                hit("a2", "x.com/quoted", source="forum", title=self.ROUNDUP)]
        self.assertEqual(P.rank(hits), [])                    # was 2 posts from 2 sources: suggested

    def test_two_roundups_each_cross_posted_are_still_one_voice(self):
        other = "Weekly roundup number 13: more models and more chips"
        hits = [hit("a1", "x.com/quoted", source="newsletter", title=self.ROUNDUP),
                hit("a2", "x.com/quoted", source="forum", title=self.ROUNDUP),
                hit("b1", "x.com/quoted", source="newsletter", title=other),
                hit("b2", "x.com/quoted", source="forum", title=other)]
        self.assertEqual(P.rank(hits), [])

    def test_a_confirmed_voices_two_channels_count_once(self):
        hits = [hit("a1", "x.com/quoted", source="s1", voice="voice:v1"),
                hit("a2", "x.com/quoted", source="s2", voice="voice:v1")]
        self.assertEqual(P.rank(hits), [])

    def test_two_voices_two_pieces_are_still_suggested(self):
        hits = [hit("a1", "x.com/quoted", source="s1", title=self.ROUNDUP),
                hit("a2", "x.com/quoted", source="s2", title="A different essay about chips and power")]
        got = P.rank(hits)
        self.assertEqual([s.key for s in got], ["x.com/quoted"])
        self.assertEqual(P.shown(got[0])["sources"], 2)


# ---- 6. makers: about it, followable, not followed ---------------------------------------------------------------

class Makers(unittest.TestCase):
    def test_maker_hits_ask_for_subject_or_actor_mentions_only(self):
        cur = mock.MagicMock()
        cur.fetchall.return_value = []
        P.maker_hits(cur, {"p1": {"news"}}, {})
        sql, params = cur.execute.call_args[0]
        self.assertIn("m.role = ANY(%s)", sql)
        self.assertEqual(sorted(params[1]), sorted(M.ACTOR_ROLES))

    def test_a_maker_with_no_followable_channel_is_none(self):
        self.assertEqual(P.followable_channels([{"key": "acme.example/3d/", "state": "refused", "follow": "https://acme.example/3d"},
                                                {"key": "x.com/acme", "state": "candidate", "follow": None}]), [])
        ok = {"key": "x.com/acme", "state": "would_add", "follow": "https://x.com/acme"}
        self.assertEqual(P.followable_channels([ok]), [ok])

    def test_a_channel_on_a_followed_host_is_followed_another_host_of_the_site_is_not(self):
        from insight_core.markx.scout import Followed
        followed = Followed(["acme.example"], [], ["https://news.acme.example/feed", "https://x.com/acmelabs"])
        self.assertTrue(P.channel_followed({"key": "news.acme.example/blog/", "kind": "section"}, followed))
        self.assertFalse(P.channel_followed({"key": "research.acme.example/", "kind": "section"}, followed))
        self.assertTrue(P.channel_followed({"key": "x.com/acmelabs", "kind": "x"}, followed))


# ---- 9. one "Not interested" for both lists ----------------------------------------------------------------------

class HideKeys(unittest.TestCase):
    def test_people_honours_main_sources_hide_and_back(self):
        self.assertTrue(P.hidden_as("x.com/acmelabs", {"main:x.com/acmelabs"}))
        self.assertTrue(P.hidden_as("X.com/AcmeLabs", {"x.com/acmelabs"}))
        self.assertFalse(P.hidden_as("x.com/acmelabs", {"main:x.com/other"}))

    def test_main_source_honours_peoples_hide(self):
        row = {"key": "main:x.com/acmelabs", "kind": "missing", "events": [],
               "channel": {"key": "x.com/acmelabs", "kind": "account"}, "fit": {}}
        got = M.page({"rows": [row], "checked": 1, "events": 1}, {}, {"x.com/acmelabs"})
        self.assertEqual(got["rows"], [])


# ---- 4. main-source: the event's own page, a publishing channel, ranked by fit -----------------------------------

def ev(pages, *, headline="Acme launches Widget 5, a faster widget", at=NOW, story="s1", posts=None, held=None):
    return M.Event(story=story, headline=headline, event_type="product_launch", voices=2, first_at=at, actor="acme",
                   actor_name="Acme", pages=[M.OwnPage(u, "linked", [], list((held or {}).get(u, []))) for u in pages],
                   member_sources={"m1", "m2"}, actor_sources=set(),
                   posts=posts or [{"id": "p1", "title": "t", "source": "m1", "source_id": "m1", "url": None, "at": None}])


def src(sid, *, kind="site", host="", account=None, enabled=True):
    return M.Src(sid, sid, enabled, kind, account, host)


MEMBERS = {"m1": src("m1", kind="telegram", account="t.me/m1"), "m2": src("m2", host="reporter.example")}


class OwnPage(unittest.TestCase):
    def test_two_level_locale_prefixes(self):
        self.assertEqual(M.section_of("https://acme.example/us/en/newsroom/widget-5"), "/us/en/newsroom/")
        self.assertEqual(M.section_of("https://acme.example/global/en/newsroom/retail/widget-5"), "/global/en/newsroom/")
        self.assertEqual(M.section_of("https://acme.example/intl/en_us/new-features/featured/widget"),
                         "/intl/en_us/new-features/")
        self.assertEqual(M.section_of("https://acme.example/en/blog/widget-5"), "/en/blog/")
        self.assertEqual(M.section_of("https://acme.example/us/widget"), "/us/")   # no page after: no locale

    def test_non_publishing_pages_by_host_or_path(self):
        for url in ("https://faq.acme.example/123456", "https://myaccount.acme.example/permissions",
                    "https://acme.example/static/about/index.htm", "https://jobs.acme.example/en-us/details/1/engineer",
                    "https://acme.example/about/international-rates", "https://uptime.acme.example/event/2026",
                    "https://acme.example/search-services/settings", "https://acme.example/plans/waitlist",
                    "https://learn.acme.example/en-us/windows/a"):
            self.assertTrue(M.not_publishing(url), url)
        self.assertFalse(M.not_publishing("https://acme.example/blog/widget-5-is-here"))
        self.assertFalse(M.not_publishing("https://developers.acme.example/search/blog/2100/04/x"))   # a product's blog

    def test_the_page_must_be_the_events_by_date_or_words(self):
        h = "Acme launches Widget 5, a faster widget"
        self.assertTrue(M.matches_event("https://acme.example/blog/widget-5-is-here", h, NOW))
        self.assertTrue(M.matches_event("https://acme.example/news/2100/04/02/a-day", h, NOW))      # its date
        self.assertFalse(M.matches_event("https://acme.example/news/2099/10/20/widget-deal", h, NOW))   # dated far
        self.assertFalse(M.matches_event("https://acme.example/drive/services/kids", h, NOW))
        self.assertFalse(M.matches_event("https://acme.example/acme-example", h, NOW))   # the site's own name only

    def test_a_settings_page_or_an_unrelated_page_makes_no_row(self):
        for page in ("https://myaccount.acme.example/permissions", "https://acme.example/about/rates",
                     "https://acme.example/drive/services/kids"):
            self.assertEqual(M.judge([ev([page])], MEMBERS), [], page)

    def test_a_page_outside_an_announcing_section_needs_a_test_that_found_something(self):
        page = "https://commandline.acme.example/widget-5-ga"
        self.assertEqual(M.judge([ev([page])], MEMBERS), [])
        rows = M.judge([ev([page])], MEMBERS, tested={"commandline.acme.example/": {"label": "feed"}})
        self.assertEqual([r["channel"]["key"] for r in rows], ["commandline.acme.example/"])

    def test_the_next_page_that_fits_stands_for_the_event(self):
        rows = M.judge([ev(["https://acme.example/us/en/drive/services/kids", "https://acme.example/us/en/newsroom/widget-5"])],
                       MEMBERS)
        self.assertEqual([r["channel"]["key"] for r in rows], ["acme.example/us/en/newsroom/"])

    def test_a_page_a_followed_account_reposted_is_carried_already(self):
        tweet = "https://x.com/acmelabs/status/2112345678901234567"
        reposter = src("r1", kind="x", account="x.com/someone")
        got = M.judge([ev([tweet], held={tweet: ["r1"]})], {**MEMBERS, "r1": reposter})
        self.assertEqual(got, [])
        aggregator = src("hn", kind="hn", host="news.forum.example")
        self.assertEqual(len(M.judge([ev([tweet], held={tweet: ["hn"]})], {**MEMBERS, "hn": aggregator})), 1)

    def test_rows_rank_by_fit_before_events(self):
        busy = [ev(["https://acme.example/solutions/widget-5"], story=f"b{k}") for k in range(3)]
        fit = ev(["https://other.example/blog/widget-5"], story="f1",
                 posts=[{"id": "tp", "title": "t", "source": "m1", "source_id": "m1", "url": None, "at": None}])
        rows = M.judge(busy + [fit], MEMBERS, in_tracks={"tp"},
                       tested={"acme.example/solutions/": {"label": "feed"}})
        self.assertEqual([r["channel"]["key"] for r in rows], ["acme.example/solutions/", "other.example/blog/"])
        page = M.page({"rows": rows, "checked": 4, "events": 4},
                      {"acme.example/solutions/": {"label": "feed"}}, set())
        # the blog: announcing + in a track (2); the solutions page: its test found a feed (1), 3 events or not
        self.assertEqual([r["channel"]["key"] for r in page["rows"]], ["other.example/blog/", "acme.example/solutions/"])


# ---- 3. followed by publication host ----------------------------------------------------------------------------

class FollowedHosts(unittest.TestCase):
    def open_(self, key, articles=()):
        return R.discover_open(key, R.site_of(key), False, followed={"acme.example"}, hidden=set(), followed_accounts=set(),
                               followed_hosts={"devblog.acme.example"}, articles=articles)

    def test_another_blog_of_a_followed_company_is_open(self):
        self.assertTrue(self.open_("security.acme.example", ["https://security.acme.example/blog/2100/a-finding"]))
        self.assertTrue(self.open_("blog.acme.example"))                                    # its name says so
        self.assertTrue(R.discover_open("security.acmeblog.example", "acmeblog.example", False,
                                        followed={"acmeblog.example"}, hidden=set(), followed_accounts=set(),
                                        followed_hosts={"developers.acmeblog.example"}))

    def test_the_followed_host_the_main_host_and_an_archive_stay_followed(self):
        self.assertFalse(self.open_("devblog.acme.example"))
        self.assertFalse(self.open_("acme.example", ["https://acme.example/newsroom/a"]))       # 0248
        self.assertFalse(self.open_("lists.acme.example", ["https://lists.acme.example/archives/2100/msg-1.html"]))
        self.assertFalse(R.discover_open("security.acme.example", "acme.example", False, followed={"acme.example"},
                                         hidden=set(), followed_accounts=set()))   # without hosts: by site, as before


# ---- 8. track suggestions: checked_out not counted, the Wilson lower bound ---------------------------------------

class TrackSuggestions(unittest.TestCase):
    def suggest(self, items, totals):
        from insight_core.markx import tracks
        track = {"folder_id": "t1", "name": "Agents"}
        with mock.patch.object(tracks, "described", return_value=[track]), \
                mock.patch("insight_core.markx.track_kept.suggestible", return_value=None), \
                mock.patch.object(tracks, "placed", return_value={"items": items}), \
                mock.patch("insight_core.db.repo_stories.switched_off", return_value=set()), \
                mock.patch.object(tracks, "_posts_since", side_effect=lambda cur, ids, since: {i: totals[i] for i in ids}):
            return tracks.suggestions(mock.MagicMock(), now=NOW)

    @staticmethod
    def item(sid, place="discover"):
        return {"source_id": sid, "source": sid, "at": NOW - DAY, "verdict": True, "label": None, "active": False,
                "place": place}

    def test_checked_out_items_are_not_counted(self):
        items = [self.item("a") for _ in range(2)] + [self.item("a", "checked_out") for _ in range(3)]
        self.assertEqual(self.suggest(items, {"a": 5}), [])          # 2 < SUGGEST_MIN once the check's outs leave

    def test_the_lower_bound_not_the_raw_share(self):
        items = [self.item("wide") for _ in range(12)] + [self.item("narrow") for _ in range(4)]
        got = self.suggest(items, {"wide": 100, "narrow": 5})
        self.assertEqual([s["source_id"] for s in got], ["narrow"])  # 12/100 = 0.12 raw, lower bound ~0.07
        self.assertGreaterEqual(got[0]["lower"], 0.10)


# ---- the people build's failure is recorded ---------------------------------------------------------------------

class PeopleFailure(unittest.TestCase):
    def test_a_failed_people_build_is_the_runs_error(self):
        from insight_core.services import discover_reads as DR
        stories = mock.MagicMock()
        stories.served_due.return_value = False
        with mock.patch.object(DR, "enabled", return_value=False):
            out = DR.keep("postgresql://unused", stories=stories, people=lambda url: {"failed": "boom"})
        self.assertIn("boom", out["error"])

    def test_the_kept_view_run_with_an_error_is_recorded_failed(self):
        from insight_core.markx import jobs
        j = jobs.Jobs("postgresql://unused")
        finished = []
        with mock.patch.object(j, "_begin"), mock.patch.object(j, "_tx", side_effect=RuntimeError("no db")), \
                mock.patch.object(j, "_finish", side_effect=lambda job, last, again=False: finished.append(last)):
            j._keep("discover", lambda _cur: {"built": [], "error": "the people list was not built: boom"},
                    snapshot=False)
            j._keep("discover", lambda _cur: {"built": ["answer"]}, snapshot=False)
        self.assertEqual([f["ok"] for f in finished], [False, True])


if __name__ == "__main__":
    unittest.main()
