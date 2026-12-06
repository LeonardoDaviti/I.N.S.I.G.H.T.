# 0307 Reader fixes, backend: what the reader sees says what is true

Status: built v10.68 (2026-12-07), backend slice. The frontend slice reads the API contract below.

## Problem

The reading tests of 2026-12-05 (section F) and the break test of 2026-12-06 (section G) of
plan/research/news-review-2026-12-05/REPORT.md found seven reader-visible faults whose cause is in the backend:

1. **The personal "why" ignores the sign** (G5). `score` named the largest reason whatever its sign: 71 rows said
   "you often read …" (raised) while the row was lowered overall.
2. **Personal reads merged-away entity ids** (G6). A row's things, the learned weights and the taps were keyed by the
   mention's own entity id, not its merge root: 24% of reason things, 122 rows. One thing had two weights, a More tap
   taught half of it, 62 rows showed the same thing twice as chips.
3. **A post in two stories names the lowest story id; the row links `posts[0].story`** (G9). The Neon row opened a
   one-voice side thread; two rows carried the identical Fable headline.
4. **Search inside a topic track always returns 0** (F6). The scope `folder:<track>` was read as the folder's
   sources, and a topic track has none.
5. **A hyphenated model name finds almost nothing** (G16). "Qwen4-35B-A3B" found 1 post, "Qwen 4 35B A3B" 30+.
6. **The post page's "In News" line comes from Mark IX** (F10). In 21 of 25 rows its headline differed from News,
   its counts differed, it was missing on 4 of 25 leads, and it linked to the top of News, not the row.
7. **Links in post bodies point at INSIGHT's own host or at the LAN bridges** (F7, F3). Relative links and pictures
   (gwern, simonw, saved GitHub pages) resolved against INSIGHT; Telegram's `href="Sand.ai"` became `/posts/Sand.ai`;
   links to `nitter.local` and `telegram.local` open nothing outside the owner's LAN.

## What was built

1. **The why matches the sign** (`markx/personal.score`). The shown `why` is the largest reason whose amount has the
   sign of the row's p (a raised row names what raised it, a lowered row what lowered it); none when no reason has
   that sign. `reasons` is unchanged.
2. **Personal reads through merges** (`markx/personal`). Every thing id is read through the merge book as the story
   page's things are (`entity_views.story_things`: a mention's pin, else its own entity, then its root):
   - `row_facts` (the facts kept with a rank) and `gather` (the learned weights) key a thing by its root, named and
     typed as the root is shown; a not-entity root is no thing;
   - the facts read back in the API (`for_items`, kept before this change) are read through the roots again, two
     merged things becoming one (best role, most posts);
   - `weights` reads a tap or a learned weight on a merged-away id as its root's (the newest tap wins);
   - `teach` keeps a tap of a thing on its root.
   So a row shows one chip a thing, and one tap teaches the whole thing.
3. **A post names the story holding most of its row's voices** (`markx/news.post_stories`). A post in two stories
   of one row names the one holding most of the row's voices (then most of its posts, then the lowest id), not the
   lowest id. The `/markx` page's row `story` and the briefing's story key are `main_story(row)`, not the first
   post's.
4. **Search inside a topic track searches the track's posts** (`db/repo_search`). A folder scope is restricted as
   the feed restricts it (`markx/track_feed.restrict`: a topic track's items while Mark X is on; a plain folder
   reads its sources as before). Classics keep their source rule.
5. **A hyphenated name reads as its spaced form too** (migration 0194). A word of the query with letters and digits
   side by side and a hyphen, no dot, not quoted, not excluded, in a query without `or`, is read as (the query as
   written | the query with that word's hyphens as spaces). "state-of-the-art" (no digit) reads as before.
6. **"In News" comes from the News the reader reads** (`services/post_detail_service.news_row`). While Mark X has
   News (`NewsService.rows_of`), the post's row is the Mark X row of that run holding the post, read as News reads
   it (`NewsService.news_on(…, news_id, mx_run)`): its headline, its voices, its lead. Mark IX's row only when News
   itself falls back to Mark IX.
7. **Post HTML links are made public and absolute at output** (`utils/post_links.public_html`). The stored
   content is never rewritten; the post page (and its thread replies) gets:
   - a link into your Nitter: its x.com address (`/pic/…`: the picture on pbs.twimg.com); into the Telegram bridge:
     its t.me address (`/media/<channel>/<id>/…`, `/rss/<channel>`, `/<channel>/<id>`);
   - a relative link or picture: resolved against the post's own (public) address;
   - a scheme-less address (`t.me/…`, `habr.com/…`, `Sand.ai`, `//host/…`): https;
   - `#…`, `mailto:`, `tel:`, `data:` and pictures on the bridges (read through `/api/media`) as they are.
   `internal_links` is keyed by the hrefs as the page gets them.

## API contract (for the frontend slice)

- `GET /api/posts/{id}` → `post.news` (the "In News" line), or null:
  ```
  {"id": <row id>, "row": <row id>, "title": <the row's headline, as News shows it>, "voices": <int>,
   "lead_id": <the lead post id>, "scope": "all" | "source:<id>", "mark": "x" | "ix",
   "story": <the row's main Mark X story id, or null>}
  ```
  The row id is the News item's `story.id` (`/api/news` items: `item.story.id`). A link that targets the row:
  `/?view=news&row=<row id>` (the frontend scrolls to / highlights the item whose `story.id` is that id; when it is
  not on the loaded page, it may open it alone with `/api/news?…` as today). `story` opens the Mark X story page.
- `/api/markx/news` items: `story` is now the row's main story (most voices), not the first post's.
- `/api/search?scope=folder:<topic track id>` returns the track's posts (no new parameter).
- `post.content_html` and the thread replies' `html`: hrefs absolute and public as above; `internal_links` keys match
  them.

## Tests

`insight_core.tests.test_reader_fixes_0307` (one class a fix), with the modules they touch:
`test_markx_personal`, `test_markx_news_rank`, `test_markx_news_sections`, `test_search`, `test_search_v10131`,
`test_post_detail_reader`.

## Out of scope / later

- The News page scrolling to `row=` (frontend slice).
- Search's "covered by N" and the News filter still read Mark IX (G15).
- Cross-script and diacritic name matching in search (G17).
