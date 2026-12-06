"""News counts independent voices (0306): a post that only carries someone else's words is that someone's voice.

1a (behind voice.STRANGER_REPOST_VOICE, off: an owner decision) a repost of an account no source follows is that
   account's voice (x:<account>), never the reposter's;
1b confirming a channel never splits its automatic owner group;
1c a citation (a holder's post at a page another source owns, #!/cited-by/) is the page's publisher's voice;
1d a Hacker News item or a Reddit link post is the voice of the page it shares;
1e identical short texts with the same media files are copies at any length.
"""
from __future__ import annotations

import json
import unittest
import unittest.mock
import uuid
from datetime import datetime, timezone

import psycopg

from insight_core.db.repo_stories import SourceFacts, StoriesRepository
from insight_core.tests._db import db_url, requires_db
from insight_core.utils import voice
from insight_core.utils.story_rules import SAME_TEXT_MIN_CHARS, StoryPost, media_ids, named_voices, text_key

T0 = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)


def sp(i, src, kind, **kw):
    return StoryPost(id=i, source_id=src, kind=kind, own_site=kw.pop("site", ""), t=T0, **kw)


def news_count(posts, facts=None):
    for p in posts:
        if facts is not None:
            p.owner = facts.owner_voice(p.voice)
    return voice.count(posts, voice.Policy.NEWS_IX)


class StrangerRepostsAsBefore(unittest.TestCase):
    """1a is an open owner decision: by default (voice.STRANGER_REPOST_VOICE False) a stranger's repost is the
    reposting feed's voice, exactly as before 0306."""

    def test_the_switch_is_off(self):
        self.assertIs(voice.STRANGER_REPOST_VOICE, False)

    def test_a_stranger_repost_is_the_feeds_voice(self):
        rt = sp("a", "feed1", "x", author="Stranger", reposted=True)
        self.assertEqual(rt.voice, "source:feed1")
        for policy in (voice.Policy.STORIES_IX, voice.Policy.NEWS_IX):
            self.assertEqual(voice.voice_of(rt, policy), "source:feed1")
        a, b = rt, sp("b", "feed2", "x", author="stranger", reposted=True)
        self.assertEqual(news_count([a, b]), 2)
        self.assertEqual(voice.counted_source("feed1", "x.com/stranger", {"x.com/acme": "s-acme"}), "feed1")
        self.assertEqual(voice.counted_source("feed1", "x.com/acme", {"x.com/acme": "s-acme"}), "s-acme")

    def test_the_rules_stamp_holds_no_1a_case(self):
        """The stamp changes for 1b-1e only: the sample has no stranger's repost, so the switch leaves it as it is
        (flipping it adds that case to utils/stamps.py, so stored stories are made again)."""
        from insight_core.services.stories_service import _sample_stamps
        off = _sample_stamps()
        with unittest.mock.patch.object(voice, "STRANGER_REPOST_VOICE", True):
            self.assertEqual(_sample_stamps(), off)


@unittest.mock.patch.object(voice, "STRANGER_REPOST_VOICE", True)
class StrangerReposts(unittest.TestCase):
    """1a with the switch on (the rule kept for the owner's decision)."""

    def test_a_stranger_repost_is_the_strangers_voice(self):
        rt = sp("a", "feed1", "x", author="Stranger", reposted=True)
        self.assertEqual(rt.voice, "x:stranger")
        self.assertEqual(rt.place, "source:feed1", "said where its feed said it: joins are as before")
        for policy in (voice.Policy.STORIES_IX, voice.Policy.NEWS_IX):
            self.assertEqual(voice.voice_of(rt, policy), "x:stranger")

    def test_a_reposter_never_adds_a_voice(self):
        """Two feeds reposting one stranger's tweets are one voice; the reposter's own post is its own."""
        a = sp("a", "feed1", "x", author="stranger", reposted=True)
        b = sp("b", "feed2", "x", author="STRANGER", reposted=True)
        own = sp("c", "feed1", "x", author="feed1acct")
        self.assertEqual(news_count([a, b]), 1)
        self.assertEqual(news_count([a, own]), 2, "the stranger and the feed's own tweet")

    def test_a_followed_authors_repost_is_as_before(self):
        rt = sp("a", "feed1", "x", author="acme", reposted=True, author_source="s-acme")
        self.assertEqual(rt.voice, "source:feed1")
        self.assertEqual(voice.voice_of(rt, voice.Policy.NEWS_IX), "source:s-acme")

    def test_mark_x_counts_a_stranger_as_the_stranger(self):
        followed = {"x.com/acme": "s-acme"}
        self.assertEqual(voice.counted_source("feed1", "x.com/stranger", followed), "x.com/stranger")
        self.assertEqual(voice.counted_source("feed2", "x.com/stranger", followed), "x.com/stranger")
        self.assertEqual(voice.counted_source("feed1", "x.com/acme", followed), "s-acme")
        self.assertEqual(voice.counted_source("feed1", None, followed), "feed1", "the feed's own post")
        said = [voice.Said("feed1", "x", voice.counted_source("feed1", "x.com/stranger", followed)),
                voice.Said("feed2", "x", voice.counted_source("feed2", "x.com/stranger", followed))]
        self.assertEqual(voice.count(said, voice.Policy.MARKX), 1)


ROWS = [("r1", "rss", "https://www.acme.example/research", "Acme Research"),
        ("x1", "rss", "https://nitter.local/acme/rss", "Acme (X)"),
        ("x2", "rss", "https://nitter.local/acmedevs/rss", "Acme Devs (X)"),
        ("hn", "rss", "https://hnrss.org/frontpage", "Hacker News"),
        ("rd", "reddit", "https://www.reddit.com/r/samplesub/.rss", "r/samplesub")]
HOSTS = [("r1", "acme.example", 5), ("x1", "x.com", 5), ("x2", "x.com", 5)]


class ConfirmedOwners(unittest.TestCase):
    """1b."""

    def facts(self, voices=None):
        return SourceFacts.of(ROWS, HOSTS, links=[("x1", "r1"), ("r1", "x1")], voices=voices)

    def test_a_confirmed_channel_keeps_its_owner_group(self):
        auto = self.facts()
        self.assertEqual(auto.owner.get("x1"), auto.owner.get("r1"), "one automatic owner (precondition)")
        research, tweet, devs = (sp("a", "r1", "site", site="acme.example"), sp("b", "x1", "x"), sp("c", "x2", "x"))
        self.assertEqual(news_count([research, tweet], auto), 1)
        # the owner confirms Acme (X) with Acme Devs (X) as one voice: Acme Research stays in it (it was split off)
        facts = self.facts({"x1": "V", "x2": "V"})
        self.assertEqual({facts.owner_voice(k) for k in ("site:acme.example", "source:x1", "source:x2")}, {"voice:V"})
        self.assertEqual(news_count([research, tweet, devs], facts), 1)
        self.assertEqual(facts.owner_voice("x:acme"), "voice:V", "a link to its tweet is the voice too")

    def test_two_confirmed_voices_in_one_group_keep_their_own(self):
        facts = self.facts({"x1": "V", "x2": "V", "r1": "W"})
        self.assertEqual(facts.owner_voice("site:acme.example"), "voice:W")
        self.assertEqual(facts.owner_voice("source:x1"), "voice:V")


class LinkPosts(unittest.TestCase):
    """1c and 1d: a post that carries a page is the page's publisher's voice."""

    def test_the_page_a_post_stands_for(self):
        cite = "https://acme.example/research/a-result#!/cited-by/hn"
        self.assertEqual(voice.stands_for("hn", cite), "https://acme.example/research/a-result")
        self.assertEqual(voice.stands_for("site", cite), "https://acme.example/research/a-result", "any citation")
        self.assertEqual(voice.stands_for("hn", "https://news.example/a"), "https://news.example/a")
        self.assertEqual(voice.stands_for("reddit", "https://reddit.com/r/s/comments/1/x", "https://news.example/a"),
                         "https://news.example/a")
        self.assertIsNone(voice.stands_for("reddit", "https://reddit.com/r/s/comments/1/x", None), "a self post")
        self.assertIsNone(voice.stands_for("x", "https://x.com/a/status/1900000000000000001"))
        self.assertIsNone(voice.stands_for("site", "https://acme.example/research/a-result"))

    def test_the_pages_voice(self):
        self.assertEqual(voice.page_voice("https://www.acme.example/research/a"), "site:acme.example")
        self.assertEqual(voice.page_voice("https://x.com/Someone/status/1900000000000000001"), "x:someone")
        for platform in ("https://news.ycombinator.com/item?id=1", "https://i.redd.it/abc.png",
                         "https://www.youtube.com/watch?v=abc", "https://t.me/chan/5", None):
            self.assertIsNone(voice.page_voice(platform), platform)

    def test_an_hn_citation_is_the_cited_pages_voice(self):
        facts = SourceFacts.of(ROWS, HOSTS)
        page = sp("a", "r1", "site", site=facts.publication("r1"), url="https://acme.example/research/a-result")
        hn = sp("b", "hn", "hn", url="https://acme.example/research/a-result#!/cited-by/hn",
                page="https://acme.example/research/a-result")
        self.assertEqual(hn.voice, "site:acme.example")
        self.assertEqual(hn.place, "source:hn")
        self.assertEqual(news_count([page, hn], facts), 1, "Hacker News adds no voice to the page it cites")
        ask = sp("c", "hn", "hn", url="https://news.ycombinator.com/item?id=1",
                 page=voice.stands_for("hn", "https://news.ycombinator.com/item?id=1"))
        self.assertEqual(ask.voice, "source:hn", "an Ask HN is Hacker News' own")

    def test_submissions_of_one_page_are_its_publishers_voice(self):
        page = "https://news.example/2026/11/a-story"
        hn = sp("a", "hn", "hn", url=page, page=page)
        reddit = sp("b", "rd", "reddit", author="poster1", url="https://reddit.com/r/samplesub/comments/1/x", page=page)
        self.assertEqual({hn.voice, reddit.voice}, {"site:news.example"})
        self.assertEqual(reddit.place, "source:rd")
        self.assertEqual(news_count([hn, reddit]), 1)
        selfpost = sp("c", "rd", "reddit", author="poster2", url="https://reddit.com/r/samplesub/comments/2/y")
        self.assertEqual(selfpost.voice, "reddit:poster2", "a self post stays its poster's (owner decision pending)")
        image = sp("d", "rd", "reddit", author="poster3", page="https://i.redd.it/abc.png")
        self.assertEqual(image.voice, "reddit:poster3", "Reddit's own picture host names no publisher")

    def test_a_link_to_a_followed_accounts_tweet_is_its_voice(self):
        facts = SourceFacts.of(ROWS, HOSTS)
        hn = sp("a", "hn", "hn", page="https://x.com/acme/status/1900000000000000001")
        tweet = sp("b", "x1", "x", author="acme")
        self.assertEqual(hn.voice, "x:acme")
        self.assertEqual(news_count([hn, tweet], facts), 1)

    def test_named_voices_match_the_count(self):
        """The row's named sources are as many as its count (News' "voices == len(sources)")."""
        page = "https://news.example/2026/11/a-story"
        posts = [sp("a", "hn", "hn", url=page, page=page),
                 sp("b", "rd", "reddit", author="poster1", page=page),
                 sp("c", "feed1", "x", author="stranger", reposted=True),
                 sp("d", "feed2", "x", author="stranger", reposted=True)]
        for switch, want in ((False, 3), (True, 2)):
            with unittest.mock.patch.object(voice, "STRANGER_REPOST_VOICE", switch):
                shaped = [{"source_id": p.source_id, "name": p.source_id, "kind": p.kind, "voice": p.voice,
                           "owner": None, "others": [], "text_key": p.text_key} for p in posts]
                self.assertEqual((len(named_voices(shaped)), news_count(posts)), (want, want), switch)


class ShortCopies(unittest.TestCase):
    """1e."""
    TG = "https://telegram.local/media/{}/{}/{}"

    def media(self, chan, n, *files):
        return [self.TG.format(chan, n, f) for f in files] + [self.TG.format(chan, n, "preview/thumb.jpeg")]

    def test_media_ids(self):
        self.assertEqual(media_ids(self.media("a", 1, "5400000000000000001_w_2.jpg")), ("5400000000000000001_w_2.jpg",))
        self.assertEqual(media_ids(["https://i.ytimg.com/vi/abc/hqdefault.jpg", "https://x.example/thumb.jpeg"]), ())
        self.assertEqual(media_ids(None), ())

    def test_identical_short_forwards_are_copies(self):
        same = media_ids(self.media("a", 1, "5400000000000000001_w_2.jpg"))
        again = media_ids(self.media("b", 7, "5400000000000000001_w_2.jpg"))
        other = media_ids(self.media("c", 9, "5400000000000000999_w_2.jpg"))
        self.assertEqual(same, again)
        short = SAME_TEXT_MIN_CHARS - 70
        self.assertEqual(text_key("h", short, same), text_key("h", short, again))
        self.assertNotEqual(text_key("h", short, same), text_key("h", short, other))
        self.assertIsNone(text_key("h", short), "a short text with no media is no copy key, as before")
        self.assertEqual(text_key("h", SAME_TEXT_MIN_CHARS, same), "h", "a long text's key is its hash, as before")
        a = sp("a", "tg1", "telegram", content_hash="h", text_chars=short, media=same)
        b = sp("b", "tg2", "telegram", content_hash="h", text_chars=short, media=again)
        c = sp("c", "tg3", "telegram", content_hash="h", text_chars=short, media=other)
        self.assertEqual(news_count([a, b]), 1)
        self.assertEqual(news_count([a, c]), 2, "other files: another post")


@requires_db
class LoadedPosts(unittest.TestCase):
    """The story job's loader gives each post the page it carries and its media ids."""

    def setUp(self):
        self.conn = psycopg.connect(db_url())
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        self.cur = self.conn.cursor()
        self.mark = uuid.uuid4().hex[:8]

    def source(self, platform, handle):
        self.cur.execute("INSERT INTO sources (platform, handle_or_url, enabled, in_main_digest, settings) "
                         "VALUES (%s, %s, false, false, '{}'::jsonb) RETURNING id::text", (platform, handle))
        return self.cur.fetchone()[0]

    def post(self, source, url, content, html, media=()):
        self.cur.execute("INSERT INTO posts (source_id, url, normalized_url, title, content, content_html, content_hash, "
                         "published_at, media_urls) VALUES (%s, %s, %s, 'A title', %s, %s, %s, %s, %s::jsonb) "
                         "RETURNING id::text", (source, url, url, content, html, "hash-" + self.mark, T0,
                                                json.dumps(list(media))))
        return self.cur.fetchone()[0]

    def test_page_and_media(self):
        m = self.mark
        hn = self.source("rss", f"https://hnrss.org/frontpage?m={m}")
        rd = self.source("reddit", f"https://www.reddit.com/r/sub{m}/.rss")
        tg = self.source("telegram", f"chan{m}")
        page = f"https://news-{m}.example/2026/a-story"
        cite = self.post(hn, f"{page}#!/cited-by/{hn}", "", "")
        link = self.post(rd, f"https://reddit.com/r/sub{m}/comments/1/x", "A link",
                         f'<p>x</p> submitted by <a href="https://www.reddit.com/user/u1"> /u/u1 </a> <br/>'
                         f' <span><a href="{page}">[link]</a></span>'
                         f' <span><a href="https://www.reddit.com/r/sub{m}/comments/1/x/">[comments]</a></span>')
        short = self.post(tg, f"https://t.me/chan{m}/5", "Кадр",
                          "<p>Кадр</p>", media=[f"https://telegram.local/media/chan{m}/5/5400000000000000001_w_2.jpg",
                                               f"https://telegram.local/media/chan{m}/5/preview/thumb.jpeg"])
        rows = {r["id"]: r for r in StoriesRepository.load_posts(self.cur, SourceFacts(self.cur), [cite, link, short])}
        self.assertEqual(rows[cite]["page"], page)
        self.assertEqual(rows[link]["page"], page)
        self.assertEqual((rows[short]["page"], rows[short]["media"]), (None, ("5400000000000000001_w_2.jpg",)))


if __name__ == "__main__":
    unittest.main()
