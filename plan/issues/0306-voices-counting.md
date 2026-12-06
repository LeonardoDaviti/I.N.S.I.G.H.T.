# 0306 Voices counting: a post that carries someone else's words is that someone's voice

Status: built v10.68 (release slice R2b, 2026-12-07), not deployed. Fixes the counting bugs of the 2026-12-05
break test (item 1): 1b–1e ship on. 1a is built behind a switch that is off (the rule before 0306) and waits for an
owner decision. The owner decisions of that review (staff with their company, translations and
cross-posts as copies, a Reddit poster a voice only for a self post) are not made here: those rules are unchanged.

## Problem

News shows a row when 2+ independent voices tell one story. The break test found rows that are 2-voice only
because the count gave one voice two names:

- **1a Stranger reposts.** A repost of an account no source follows counted as the reposter's voice. A followed
  author's repost counted as the author's. So following fewer accounts made more News.
- **1b Confirmed owners.** When the owner confirmed a voice, its channels took the confirmed key, but the other
  channels of their automatic owner group kept the group's key. Confirming split one owner into two voices
  (five owners on the server: a lab's research site and its X account, among others).
- **1c Citations.** A Hacker News post at a page a followed source owns is stored as that source's citation
  (`#!/cited-by/`, metadata `cites`). It still counted as Hacker News, a second voice for the page.
- **1d Submissions.** A Hacker News item or a Reddit link post only shares a page. It counted as Hacker News or
  as its poster, not as the page's publisher.
- **1e Short forwards.** Identical Telegram forwards under 120 characters (same text, same media files) were not
  copies, so each forwarding channel was a voice.

## What was built

All in `utils/voice.py` (the one place that says who a post counts as). `StoryPost` asks it through `voice.own`.

1. **A repost is its author's voice: built, switched off** (`voice.STRANGER_REPOST_VOICE = False`; `voice.own`,
   `author_key`). Off, a stranger's repost is the reposting feed's voice, exactly as before. On:
   - A tweet its source reposted, by an account no source follows, is `x:<account>`.
   - Two feeds reposting one stranger are one voice. The reposter's own posts stay its own voice.
   - A followed author's repost is unchanged: that author's source.
   - Mark X counts the same way (`counted_source`): a stranger's repost or forward (X, a Telegram forward naming
     its channel) is the stranger's account (`x.com/<user>`, `t.me/<channel>`), never the feed.
2. **Confirming keeps the owner group** (`SourceFacts._own`).
   - Every channel of an automatic owner group takes the group's confirmed voice: the voice of its first
     confirmed channel by id.
   - A channel confirmed itself keeps its own voice. The group's Reddit-poster and author keys follow.
3. **A post that only carries a page is the page's publisher's voice** (`stands_for`, `page_voice`).
   - The page is:
     - a citation's page (any source, `#!/cited-by/` address);
     - a Hacker News item's address;
     - a Reddit link post's shared page (`post_parts.link_target`).
   - Its voice is `site:<publication>` of the page's host.
   - A tweet is its author's voice (`x:<user>`). A followed account's tweet maps to that account's source through
     `SourceFacts.owners`.
   - A page on Reddit, Hacker News, Telegram, YouTube or Bluesky names no publisher. Such a post keeps its own voice:
     an Ask HN, a self post, a Reddit picture.
   - `place` (where a post was said; links never join posts of one place) is unchanged, so grouping is unchanged.
4. **Short copies with the same media** (`story_rules.text_key`, `media_ids`).
   - Under 120 characters, the copy key is the content hash plus the post's media ids.
   - A media id is a file name that holds an id (6+ digits or 20+ id characters). A `/preview/` thumbnail is not
     one, and neither are generic names (`hqdefault.jpg`).
   - The rule holds for any kind. The story loader reads the media only of short posts.
5. **Loader and readers.**
   - `StoriesRepository.load_posts` gives each post `page` and `media`.
   - `StoriesService._story_post` passes them on.
   - The reader's named voices (`repo_reader.story_voices`) take the media too, so a row still names as many
     sources as it counts.
   - The stamps sample (`utils/stamps.py`) has a short media copy and Hacker News pages. The rules' stamp changes
     for 1b–1e, so stories and News are made again on the next start. It holds no stranger's repost, so the 1a
     switch leaves the stamp as it is (a test says so); flipping it means adding that case to the sample.

## Measured (the break test's saved rows, breakit/b5)

The real `voice.count(…, NEWS_IX)` and `SourceFacts` ran over StoryPosts built from the saved post JSON. The
review's server copy is gone and there is no DB access, so these are fixtures from that data, not a run on the
server.

- **Rows:** 1,266 News rows; 1,030 have every post saved.
- **Baseline:** the old rules give prod's voice count on 972 of the 1,030. The 58 others count more voices than
  prod: owner links I could not read (a source's posts linking another's).
- **Owner links:** inferred from the rows' named voices (`with`).
- **1b:** owner links the data can't show, so it was measured both without and with the six owner pairs the
  reviewer checked on prod (breakit/b5/owners4.py).

| Fix | Rows with fewer voices | Rows with more | Rows that fall below 2 voices |
|---|---|---|---|
| 1a stranger reposts | 3 | 44 | 3 |
| 1b confirmed owners (inferred links / + reviewer's 6 pairs) | 0 / 16 | 0 | 0 / 10 |
| 1c citations | 14 | 0 | 10 |
| 1d submissions | 23 | 3 | 14 |
| 1e short media copies | 3 | 0 | 3 |
| All five | 44 / 57 | 44 | 31 / 40 |
| **As shipped (1b–1e, 1a off)** | 41 / 58 | 1 | **28 / 38** |

No row rises to 2+ voices.

### Against the review's numbers

The review counted 153 rows (118 from the new forms).

**1a was measured with another rule, and is held.** The review dropped a stranger's repost as no voice at all (87
rows). With the switch on, the stranger is a voice of its own, so 1a removes 3 rows. It adds voices to 44 rows: a reposter's
reposts of several strangers are now several voices. In one row a followed account's 6 reposts of
6 accounts go from 1 voice to 6 (row 3 → 9). Following an author no longer changes the count.

**The other fixes match the review.** 1c gives 10 rows (review: 11) and 1d 14 (review: 14). 1b gives 10 with the
reviewer's pairs (review: 15, on its hand-made owner groups).

The measuring script was a scratch file over the private data (not kept in git): it builds each row's StoryPosts
from the saved posts and toggles one fix at a time.

### Examples (row → voice before → after)

- **1b** a model-release row: a lab's X account `source:…` → `voice:<lab>`, one voice with the lab's
  blog. 3 → 2 voices.
- **1c** a policy row: Hacker News `source:<HN>` → `site:<the publisher>`, the followed publisher's post's
  voice. 2 → 1.
- **1d** a software-release row: two HN items `source:<HN>` → the project's site and a vendor's blog. 3 → 4.
  Two publishers are two voices.
- **1e** an event row: three channels forwarding one 48-character post with
  one picture, one copy now. 3 → 1.

## Out of scope / later

- **Owner decisions** (review G part 2, item 3), unchanged here:
  - staff with their company;
  - one person's tweet and their papers page;
  - translations and cross-posts;
  - Reddit posters (only for a self post);
  - re-measuring NEWS_MIN_VOICES.
- **1a, an open owner decision.** A repost of an account no source follows is, today, the reposting feed's voice
  (`voice.STRANGER_REPOST_VOICE = False`). Two readings were measured:
  - *The stranger is a voice of its own* (built; flip the switch to True and add a stranger's repost to the stamps
    sample): 44 rows gain voices (a followed account's 6 reposts of 6 accounts: 1 voice → 6, row 3 → 9), 3 rows
    drop below 2. Following an author no longer changes the count.
  - *A stranger seen only through a repost is no voice* (the review's reading, not built): 87 rows drop below 2,
    and real makers' announcements reposted by their staff would go with them.
- **Naming.** A voice whose first post is a link post is named by that post's source, e.g. "Hacker News" for
  `site:<publisher>` when HN's post comes first. The count is right; the name is cosmetic.
- **Discover's link voices** (`key_sql`, SQL) still key a link post by its source: Discover counts who linked an
  address, which is unchanged.
- **The reader's media.** The reader's named voices read a post's first 8 media URLs. A short copy with more files
  may be named apart from the count.
