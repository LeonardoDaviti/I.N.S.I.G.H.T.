# 0304 Discovery suggestions: what is proposed, and why

Status: built v10.67 (2026-12-07), not deployed. From the news review of 2026-12-05 (section I, "Discovery
suggestions": main-source 22/100 good, people 8/60, makers 0/8, reddit 6/18, track suggestions ~46/115, per-source
7/52). Discovery only suggests: nothing here adds, deletes or switches off a source or a post.

## Problem

Each Discover list proposed things that were not worth following, or hid things that were:

- **People** proposed a code host organisation's `<org>.atom` as its follow feed. It is empty, or members' activity.
- People counted one roundup cross-posted to two followed places (a newsletter and a forum it reposts to) as two
  sources. Every account the roundup quoted passed the 2-source floor.
- **Makers** counted every mention of a maker's product, passing ones too. They listed makers with no channel to
  follow, and makers whose site you already follow.
- **The per-source list** (`/api/sources/<id>/discoveries`) sorted followed rows first and cut at 50. A source that
  links many followed sites showed no open suggestion at all.
- **"Already followed" was decided per registrable site.** Following one blog of a big company hid every other blog
  of it: a security blog under the same blog domain as a developers blog you follow, a security response centre
  under the same domain as an engineer's blog you follow.
- **Main-source** made any link on the actor's domain the event's "own page", and its first path segment the
  channel: settings, FAQ, about, static, status, job and home pages were suggested. `/us/en/`, `/global/en/` and
  `/intl/en_us/` prefixes made the locale the channel. Rows were ranked by event count alone, and an actor's post a
  followed account had already reposted was suggested again.
- **Reddit** suggested every joined subreddit, Reddit's own default and admin subreddits too.
- **Track source suggestions** counted items the blind check had moved out (`checked_out`), and compared the raw
  share with 0.10 while the docstring said a lower bound. Mark X Sources disagreed with them.
- **"Not interested"** on a People row did not hide the main-source row of the same account (`x.com/<name>` vs
  `main:x.com/<name>`), and the other way round.

## What was built

All rules are generic: vocabularies of page kinds and words, never a list of sites.

1. **Code host owners** (`markx/discover_people.followable`, `author_follow`):
   - a code host owner has no follow address of its own: no `.atom`, `ready: false`;
   - a person folded from several accounts is followed at an account with a feed (X, a model hub), never the code host;
   - an organisation only on the code host is followed at its own site's channel, when official channels found
     one (a `section` row, not refused or undone);
   - otherwise it has no address.
2. **Per-source list** (`db/repo_source_discoveries`): open rows come first, then followed, then hidden. The cut
   at `LIMIT` never drops an open row for a followed one. Counts are over all rows, as before.
3. **Followed by publication host** (`SourceFacts.followed_hosts`, `discover_rules.discover_open(followed_hosts=,
   articles=)`, used by the per-source list and Discover's main list). On a followed company site, a host you don't
   follow stays **open** when it is a publication of its own (`own_publication`):
   - a label of it, the registrable name too, is, starts with or ends with an announcing host word (`blog.`,
     `<x>blog.<tld>`, `news<x>.`);
   - or half its articles sit in an announcing section (main-source's `_says`: `/blog/`, `/news/`...).

   The company's main host and its non-publishing hosts (a mailing-list archive) stay followed, as 0248 decided.
   A site of publications (federation) is unchanged.
4. **Main-source own pages** (`services/discover_main_source`):
   - **Locale:** up to two leading locale segments (language-shaped, or `intl`/`global`/`international`/
     `worldwide`/`ww`/`world`) are kept in the prefix: `/us/en/newsroom/`.
   - **Non-publishing pages** (`not_publishing`):
     - a host whose first label is `faq`, `jobs`, `careers`, `learn`, `uptime`, `account`, `myaccount`,
       `myactivity`, `signin` or `auth` (besides 0196's help/docs/status/... hosts);
     - or a path segment that is an account, settings, permissions, FAQ, help, jobs, careers, status, static, about,
       legal, contact, sign-in, pricing, download, waitlist or shop page.

     Such a page is never an event's own page.
   - **The page must be the event's** (`matches_event`):
     - a date in its address within 14 days of the event's first post (a month-only date: 45 days);
     - with no date, a word of its last two segments in the headline (the site's own name words aside, first five
       letters compared);
     - a page dated far from the event is another one's.

     A page a member post sits at (`held`) is the event's by itself.
   - **Announcing:** a site page needs `announcing()` (0241's rule), or a follow test of its channel that found a
     feed or a page.
   - **Reposts:** a page held by a followed account (a repost; not Hacker News, Saved or Reddit) is already
     carried, so it is not suggested.
   - **Which page:** the event's channel is the best evidenced own page that passes these checks, not simply the
     first.
   - **Ranking:** rows carry `fit {announcing, tracks}`. `page()` ranks by `fit_score`, then by events:
     - +1 for an announcing page, or an account;
     - +1 when an event's post is in a topic track;
     - +1 when the test found a feed or a page;
     - −1 when the test of a site channel found nothing.
5. **Cross-posts** (`discover_people.rank`):
   - a suggestion counts pieces: a title of 4+ words is one piece wherever it is posted;
   - it counts voices: a confirmed voice's channels are one, and sources carrying the same piece are one.

   The floor is 2 pieces from 2 voices.
6. **Makers** (`maker_hits`, `suggestions`):
   - only subject or actor mentions count (main-source's `ACTOR_ROLES`);
   - a maker is left out when no official channel can be followed (an address, not refused or undone);
   - it is also left out when you follow it: a channel added or with a source, a channel on a followed source's host
     or account (`channel_followed`), or the maker as a person you follow (`People.followed`).
7. **Reddit** (`services/reddit_suggestions`): a joined subreddit is suggested only when at least `JOINED_POSTS`
   (1) of its posts in "Your Reddit feed" reached News or a track in 14 days. Joined alone is no reason. Default
   and admin subreddits never reach either, so no list of them is needed.
8. **Track source suggestions** (`markx/tracks.suggestions`, `markx/track_kept.suggestible`):
   - items the blind check moved out (`checked_out`) are not counted;
   - the source is kept when the Wilson lower bound of its share reaches `SUGGEST_SHARE`, as the docstring says.
9. **One "Not interested"** (`discover_people.hidden_as`, `discover_main_source.page`): a key hidden as
   `x.com/<name>` or `main:x.com/<name>` hides both rows. A hidden `person:<id>` now hides the folded person too.

## The People list that stayed `refreshing: true`

Not fixed here: the cause needs the server's logs. What the code shows:

- `discover_reads.keep_people` caught any failure and returned `{"failed": ...}`.
- The "discover" job still recorded `ok: true`, so Operations showed a good run.
- The list kept its old `built_at`, and every visit to the page wanted the job again (`refreshing: true`).

Now a failed people build is the run's `error` (`discover_reads.keep`). `jobs._keep` records a run that returns an
`error` as failed: Operations shows it, and the job is retried at its backoff.

A second possibility the code allows, unconfirmed: the "discover" and "main_source" views run only when wanted
(`when="wanted"`) and one at a time in the jobs process. A web read in `read_first_page` (or main-source's
`run_tests`) that never returns would stop both. This matches "main-source web tests stopped the same moment". The
stale-run sweep marks such a run dead only after the hard limit. The server's logs and `mx_jobs` rows say which.

## Measured

Main-source's gate on the audit's 100 shown rows (`discovery/a1/ms_all.json`, reposts and track fit not counted):

| | Rows |
|---|---|
| Accounts (unchanged) | 19 |
| Site rows kept | 41 |
| Site rows dropped | 40 |

The 40 dropped rows:

| Why | Rows |
|---|---|
| Not in an announcing section and no test found a feed | 19 |
| The page is not the event's | 11 |
| A non-publishing page | 10 |

The review's "best to add" on this surface are all kept: the security agency's advisories, a type checker maker's
blog, a mail provider's blog, a threat-intelligence blog, a search product's blog, a command-line blog.

## Tests

- `test_discovery_quality_0304` (26, synthetic);
- updated: `test_discover_people_0276`, `test_discover_main_source`, `test_reddit_feed_0293`, `test_smart_archiver`
  (open first; another publication of a followed company open; its main host and archive followed).

## Out of scope / later

- **Personal interest in main-source ranking.** Only tracks and the follow test count.
- **Announcing words in other languages.** `/noticias/` is not announcing yet.
- **Security-incident pages titled unlike the headline.** "update on a recent incident" vs "breach" is matched only
  when a member post sits at the page (`held`), else it is dropped. Matching by meaning is Mark X's.
- **The cause of the stuck People list** (server logs).
