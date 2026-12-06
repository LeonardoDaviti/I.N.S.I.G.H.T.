# 0308 Reader fixes (frontend): what the reading tests found on desktop and phone

Status: built v10.68 (2026-12-07), frontend only.

## Problem

Nine readers walked production in a real browser on 2026-12-05, on a desktop and on a 390×844 phone. Section F of
that review lists what they found. This slice fixes the reader-visible problems that live in the frontend alone.

1. YouTube never plays. The CSP has `frame-src 'self'`, so the post page's player is blocked.
2. j/k do nothing on a post opened from News. News opened posts with no `?ctx=`, so the page had no list to walk.
3. An entity page scrolls sideways on a phone: 640 px wide on 390. A long address under "Cited" never breaks.
4. A track's Stream shows a false "N new posts" on open. The pill takes the folder's count first, then the track's
   own when it arrives, and reads the difference as new posts.
5. An X post whose text is its title shows none of its 1–4 images. The pictures sit in the hidden body, so they
   count as already shown.
6. On a post page, the "Mark X story" title is plain text. On a story page, "Mark X News" goes to /markx, not News.
7. A discussion's "N points" is the number of summary bullets, shown beside real upvote scores. A News row sums
   them across threads ("75 points").
8. Phone ergonomics:
   - Frequent text controls (Not why, Teach, More/Less, a row's source name) are 15–20 px targets.
   - The Aa panel cuts off at "125".
   - Two always-on sticky bars cover about 100 px of the text.
9. Internal words reach the reader:
   - "77,120 entitys";
   - "(issue 0162)";
   - "code: maker link";
   - raw table values ("3d_print").

## What was built

1. **CSP.** `frame-src 'self' https://www.youtube-nocookie.com`: the player's origin and nothing broader. The player
   uses only the no-cookie domain. `src/lib/csp.test.ts` fails when an iframe on the post page names an origin the
   policy blocks.
2. **News opens posts with a News context.**
   - The context is `?ctx=<scope>:news:<view>`, where `<view>` is `<mark>-<order>-<all|unread>[-sections]`. A reload
     asks for the same News list.
   - j/k on the post page walk News rows in the order the list shows them (`lib/news.newsRowOrder`, shared with
     NewsList):
     - from the cached rows when they hold the post;
     - else from that list's first page;
     - at the last loaded row, from the next page.
   - u (and "Back to feed" after a reload) goes to that News view.
   - A post that is no row of the list has no neighbours.
   - `newsKey` moved to `hooks/useFeed`.
3. **Long addresses break.** A `TextLink`/`ExternalLink` whose text is a web address gets `overflow-wrap:anywhere`,
   which covers every page that shows a raw URL as a link. Other link text breaks as words do. The post page's body,
   page line and replies already did this.
4. **The new-posts pill waits for the right count.** While a track's kind is unknown (Mark X or the topic counts
   still loading), the pill has no count. Which count it reads (the track's own, or the scope's) is part of its
   key, so a switch of counts starts a new baseline.
5. **Images of a title-only post.** When the body is hidden because it is only the title, its pictures are not
   inline, so they show as the post's own: the first under the title, the rest after.
6. **Links.**
   - The post page's Mark X story line links `/markx/stories/<id>`.
   - The story page's "Back to News" opens `/?view=news#story-<id>`.
   - NewsList scrolls to that story's row once it is loaded, found by the row's Mark X story, else the row's own id.
7. **"takeaways", not "points"**, on the post page's Discussion and in a News row's "discussion: N takeaways".
8. **Phone.**
   - `.tap-area` (touch screens only): a small text control's box grows 10 px above and below and 4 px each side,
     and negative margins give the space back, so nothing moves. It is applied to Not why, Teach, More/Less, Undo,
     a row's source name, the post page's source name and Show. `.tap-area-over` does the same for a bordered chip
     with an invisible box.
   - The ✓/× buttons are already 32 px.
   - The Aa panel is up to 21 rem wide, scrolls when the screen is short, and its rows wrap instead of scrolling
     sideways.
   - The second sticky bar hides while the reader scrolls down and comes back on a scroll up (`useBarOnScroll`). This
     is the post page's band and the feed's title row, below `sm` only. Near the top it always shows. Keyboard focus
     inside it (focus-visible) keeps it shown.
9. **Words.**
   - `plural` makes regular English plurals ("entities", "matches", "replies").
   - The rule codes of perspectives read as words ("by rule: links to the maker's page").
   - "(issue 0162)" is gone from Research this.
   - Enum values in track tables read as words ("3d print"); the API keeps its own value in params.

## Measured

- **Dev server, 390×844 touch viewport, the `?data=worst` fixtures:**
  - The post page and the feed are 390 px wide (no sideways scroll).
  - The Aa panel shows "125%" whole: the panel is 336 px at x=38.
  - The band moves to y=16 (under the top bar) after scrolling down and back to y=56 after a scroll up.
- **Tests:** the unit and component tests listed in the commit.

## Out of scope / later

- The entity page on a phone was not walked on real data: the dev server has no entity fixture. The fix is the
  class fix in the link components.
- The post page's "In News" line still links to the top of News, and its headline comes from Mark IX (F10). That
  needs the row id from the backend.
- The story header "Experimental 83% (lab, 2026-11-05)" is written by the backend.
- Labels a write needs (✓/×, More/Less, Translate) were not exercised on production.
