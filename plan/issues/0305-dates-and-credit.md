# 0305 Dates and credit: rows dated right, the right original, the right writer

Status: built v10.68 (2026-12-07), slice R2a of the 2026-12-05 production review (A3, A7, A8, A10; E; G2, G3, G13).
Not pushed. The real examples (sources, rows, stories) are in the private review notes
(plan/research/news-review-2026-12-05), not here.

## Problem

INSIGHT read the News sample of 2026-12-05 wrong in five deterministic ways:

1. **Fixed clock times read as times.** Some sources give every post the same clock time, which is really a date:
   08:00 every day, 12:00, or 05:00 (which is midnight in New York). These posts counted as the earliest timed post
   of their day, so they set a row's start hours too early, by up to 11 h. Midnight in the feed's own zone
   ("00:00 -0800") was also kept as a time; only 00:00 UTC was read as a date.
2. **A re-fetch moved a stored date later.** The upsert took the feed's new pubDate every time. A feed that
   re-stamps its items moved posts after the moment they were first read.
3. **Mark X ordered by the time a post surfaced.** The original's time on a sheet was its fetch time. A date alone
   counted as midnight, so it beat the timed posts of its own day. The release time became midnight, and
   launch-day leaks vanished. The maker's own post was only a hint, so an aggregator post carrying the maker's
   page won as the original. Haiku's "original" label never reached the sheet.
4. **Sheets credited the feed, not the writer.** A repost on a known person's feed was credited to that person. Its
   writer was another account.
5. **Connected placed links by direction.** A post this one links was always Earlier, and a post linking it was
   always Later, whatever their dates. A post that links back appeared in both lists.

## What was built

1. **Fixed clock as a date** (`story_rules.fixed_clock`, `repo_posts.PostsRepository.fixed_clocks`,
   `with_fixed_clock`).
   - **The rule.** A source has a fixed clock when, of its newest 20 dated posts (exact or date, midnight UTC left
     out; at least 4), 60% or more share one UTC clock time (HH:MM:SS.µs). The hour after that time also counts,
     so summer time doesn't split a fixed local clock.
   - **At ingest.** `save_batch` reads the batch's own drafts (a feed brings its newest items again). When they are
     fewer than 20, it tops them up from the stored posts, in one query for those sources. A draft with an exact
     date at the clock is saved as precision `date`. The time itself is kept.
   - **Midnight in the stated zone** is a date (`published_precision`, `story_rules.midnight_where_stated`). It is
     read from the date as parsed, so it applies to every kind and to new posts only. A stored UTC time has lost
     its zone.
   - **Repair `mark_fixed_clocks`** (v10.68, `scripts/mark_fixed_clocks.py`). It applies the same rule per source
     to the stored posts. Each exact post at the clock becomes `date`, and the old precision goes to metadata
     `precision_was`. It is idempotent.
2. **An exact date never moves later** (`repo_posts._post_update_pairs`, `held`).
   - A stored exact date stays when a re-fetch brings a later one, or a less precise one. The later date is kept
     as metadata `modified`, unless the kind sends its own.
   - An earlier exact date is taken.
   - Any date replaces `seen`, `none` or `date`, except that a `date` at the same instant stays a date.
3. **Published order in Mark X** (`pairing.span`, `perspectives.pub/order/before`, `built.release`).
   - **Time.** `pub()` is the published time and never the surfaced or fetched time. A date alone spans its UTC
     day: it sorts after the timed posts of that day and is "before" another post only on an earlier day.
   - **Release and leaks.** The release is the first member of the story's type in that order, so a timed post
     wins over a date alone on the same day. A leak counts only when it is surely before the release.
   - **The original** (`Story.found`, ORIGINAL_ORDER): the maker's own post or page first, then the page most
     members link, then a link post carrying the maker's page, then its staff's posts.
     - Within one kind, the page's own post comes before a carrier's (Hacker News, Reddit, Saved).
     - A carrier earlier in the story no longer stops the maker's own post from counting.
     - The sheet takes the code's original, else the earliest member Haiku labelled original, else the earliest
       report (`chosen_original`).
     - `built.original`, the News row's "original first", reads the same order.
4. **Credit the writer** (`perspectives.credit`, `perspective_views.read_sheet`).
   - **New sheets** name a member's writer when its feed did not write it: a repost's @author, a forward's channel.
   - **Stored sheets** are read through the bylines when the page is built. Each line names the byline's author,
     else the feed. The original is re-chosen as in 3, and its time is its published time. Stored sheets are right
     without asking Haiku again; `perspectives.VERSION` is unchanged.
5. **Connected by time** (`repo_post_refs.placed`).
   - Each linked post is placed by its published time against this post. The link's direction only breaks a tie
     (a date alone on the same day) or decides when a time is not a published time (`seen`, `none`).
   - A post is in one list only.

## Measured (the review's saved data; counts only)

| What | Before → after |
|---|---|
| Fixed-clock share, on 279 sampled sources | 0.8 finds 3 of the 7 sources read by hand as giving dates. 0.6 finds all 7, plus one more at 15:00/16:00 (may be a scheduled time). 0.5 adds scheduled publishing times (11 of 20 posts at 17:00). Chosen: 0.6. 36 sampled posts become dates |
| News rows whose start moves (1,266) | 15 move later, by 0.2 to 10.9 h. That includes a 36-voice launch (+7.0 h) and a 27-voice event (+5.5 h) |
| Exact posts dated after their first read | 93 of 6,453 sampled, in 57 rows. The first date is not recoverable (no copy kept), so there is no repair. They no longer move |
| Sheets (264 of 539 saved story pages) | Original changes: 38 (29 by the code's order, 9 by Haiku's label). Original time corrected: 15 more. Credit: 296 lines in 80 sheets name the writer |
| Release at midnight with a timed member that day | 32 of 477 stories. Each takes its first timed member of the story's type |
| Connected (18 saved pages) | 1 post in both lists, now one row. None was on the wrong side by a day |

## Out of scope / later

- **A source mixing midnight dates and real scheduled times** has no fixed clock. Its midnight-Pacific posts are
  caught only as new posts arrive (stated-zone midnight). The stored ones are UTC and can't be told apart.
- **Haiku's inputs** (the perspective context) change only when a story's members change. Stored
  perspectives keep their old "before the original" flags until then.
- **Thing timelines** (`markx/timeline.py`) still read `post_date` (surfaced first), by design for windows. Not
  changed here.
- **A row's date** being when it became News, outlier precursors, and a changelog that sets a row's start (G11, G13)
  belong to markx/news.py and News, other slices.
