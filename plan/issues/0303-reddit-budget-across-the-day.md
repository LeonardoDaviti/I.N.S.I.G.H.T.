# 0303 Reddit's budget across the day

Status: built v10.67 (2026-12-07), not deployed. Same daily total; the owner's rule holds: the browser is a reader
(few requests, reader's pace, stop on the first 429).

## Problem

Measured on prod, 2026-12-06/07 (news review, section I "Browser"):
- The browser service's Reddit budget (300 actions a UTC day, `browser/service/pace.py`) was spent by ~07:16 UTC
  every day (305/300 at 07:16 today).
- Reddit was then paused until 00:00 UTC: for ~17 h a day nothing was read, and posts arrived up to 17 h late.
- Thread reads (`markx/discussions.py`: FETCH_AFTER 2 h / 12 h / 48 h, PASS_THREADS 40, each read up to 21 actions)
  took the same morning budget as the listings. Only 29 of 210 recent Reddit posts had a thread read.
- 0 × 429: the 10-minute window (v10.61, 24 actions) works. It stays.

## What was built

1. **The day spread over its hours** (`pace.py`, `Pace.check(site, need, kind)`).
   - Hour h's allowance is `budget·(h+1)//24 − budget·h//24`: 12 or 13 at 300, and the 24 hours sum to the budget.
   - The hour has two parts: THREAD_SHARE (0.4) for threads, rounded, and the rest for listings. At 300 that is
     5 for threads and 7 or 8 for listings.
   - Each part's unused actions carry into the next hours of the same UTC day, at most CARRY_HOURS (2) of that
     part: 10 for threads, 15 for listings. A new UTC day starts with no unused carry.
   - Each part has left: its carry + its share − what its kind spent this hour. One part's overdraft is paid from
     the other part's leftover. Nothing goes above what the day has left.
   - Only reading calls are gated: `kind` "listing" (status check, listing, subscriptions) or "thread". A public
     page's render and the owner's login calls have no kind. The actions inside a started call are not gated either;
     they count in their kind's part (`act(site, kind)`; no kind counts as a listing's).
   - A call that does not fit is `limited`, reason **"hour"**, `until` the next hour. Like "window", it is never a
     pause.
     - `kinds/reddit.py`: the round is skipped (KindUnavailable, READER_HOUR). No pause is kept, nothing fails.
     - `markx/discussions.py`: the thread is deferred to `until` (the existing BrowserLimited path).
     - The settings page's "check now" keeps no pause for "hour" or "window".
   - The 10-minute window, the daily budget and stop-on-429 are unchanged.
2. **A held part for each kind** (review 2026-12-07: a first build gave threads only the listings' leftovers, and
   simulated thread reads fell to 0 a day at normal listing load).
   - A kind is due while it asked within DUE_S (3,900 s). That is an hour plus a discussions pass, so a thread
     deferred to the next hour keeps its part until it asks again.
   - While a kind is due, its part is held for it. A call may also use the other part's leftover, but only when the
     other kind is not due.
   - A listing starts with one action left. If its round spends more, the overrun is a debt, paid first from the
     threads' unspent part at the hour's end, then from the listings' next hours. A debt survives midnight.
   - A thread starts when its whole round fits. A round bigger than a full part (5 + 10 carried) needs the part
     full, like the window rule.
3. **A thread read sized by its comments** (`ingestion/discussions.thread_clicks`, used by `markx/discussions`).
   - The pass asks `max_clicks` from the post's comment count: the last fetch's total or the listing's count
     (`metadata.reddit.comments`), whichever is larger.
   - The comments are grown by a quarter and capped at CAP (200). FIRST_PAGE (75) is what the page shows before any
     click, and each click adds PER_CLICK (10):
     `max_clicks = clamp(ceil((min(n·1.25, 200) − 75) / 10), 1, 20)`. An unknown count gives 20.
   - These numbers come from the lab (plan/research/browser-lab): a 75-comment thread read 74 comments with no
     click, and with the top-level-first rule a 388-comment thread reached 200 in 10 clicks from a first page of
     about 100.
   - The service reserves `max_clicks + 1`. A 28-comment thread reserves 2 actions, a 100-comment one 6, a large one
     14 (20 before).
   - Simulated day at 300, run on the browser's own pace module. There is a listing round every 20 min and a
     discussions pass every 10 min, with threads always due.

     | Listing actions per 20 min | Listing rounds a day (of 72) | Hours with a listing | Thread reads a day (40-comment threads) | Thread reads a day (1 in 5 has 300 comments) |
     |---|---|---|---|---|
     | 2 | 72 | 24 | 60 | 60 |
     | 3 | 61 | 24 | 59 | 49 |
     | 4 | 48 | 24 | 54 | 49 |
     | 6 | 36 | 24 | 42 | 39 |
     | 8 | 24 | 24 | 54 | 49 |

     Today about 29 of 210 recent Reddit posts get a thread read. Listings are read in every hour at every load.
     Above about 2.5 actions per 20 min, listings spend their whole part, and rounds wait for the next hour.
4. **Fewer thread re-reads** (`markx/discussions.skip_rereads`, run each pass before `due`).
   - A Reddit thread (any browser host) is read when wanted and at 2 h.
   - The 12 h and 48 h re-reads happen only while its post is in the newest News run's rows or a reader wanted it.
   - Any other due re-read moves to the next FETCH_AFTER point, or ends. A post that joins News later is still read
     at 48 h.
   - Hacker News, Lobsters and forums are public reads and are never skipped.
   - The pass reports `rereads_skipped`.
5. **The reader sees the hour** (Sources → Connections → Browser sessions).
   - The service's `/stats` gives each site `hour {allowance, actions, carry, left, listings_left, threads_left,
     next_at}`.
   - The Reddit row says "This hour: 9 actions, 8 left · the day is read hour by hour", or "This hour's share is
     read: next from 14:00 · …".
   - The daily-budget field says "Spread evenly over the hours of the day".
   - A source skipped for the hour shows "Reddit's reading is spread across the day and this hour's share is read:
     next read from HH:MM UTC". The "Paused until tomorrow (budget)" line from the mornings is gone.

## Settings

| Setting | Default | What it sets |
|---|---|---|
| `BROWSER_DAILY_ACTIONS` / settings' "Actions a day, per site" | 300 | The day's total, unchanged |
| `BROWSER_CARRY_HOURS` | 2 | Unused hours' allowance carried, at most |
| `BROWSER_THREAD_SHARE` | 0.4 | The threads' part of each hour |
| `BROWSER_DUE_S` | 3900 | A kind asked this recently is due: its part is held for it |
| `BROWSER_SPREAD` | 1 | "0" is the old one-lump day (the Docker tests' main service) |

Raising the daily total (~450 was proposed in the review) is **the owner's decision and is not made here**. The total
requests a day do not rise with this change.

## Tests

- `browser/tests/test_pace_hours.py` (no Docker):
  - the hours and both parts sum to the day;
  - a listing stops at its part with "hour" while threads are due, and it is no pause;
  - with no thread due, a listing uses the threads' part;
  - a thread keeps its part however busy the listings are;
  - with no listing due, a thread uses the listings' part;
  - a thread bigger than its part waits for the part to fill;
  - a listing's overrun is paid from the threads' unspent part, then is its debt;
  - each part carries 2 h at most, and the carry drops at midnight; a debt survives midnight;
  - a busy simulated day reads both kinds in all 24 hours, 48+ threads, never above the budget;
  - a restart keeps the hour, and an old state file loads.
- `browser/tests/test_service.py` (Docker): the main and budget services run with `BROWSER_SPREAD=0`; the window
  service's `/stats` shows the hour.
- `test_browser_0293`: a spent hour (status or listing) is a skip, never a pause.
- `test_browser_settings_0293`: the hour reaches the page; a check in a spent hour keeps no pause.
- `test_reddit_discussions_0293`: a read's clicks are sized by the post's comments (28 → 1 click); "hour" defers a
  thread like the other reasons; a News post and a reader's post are read at 12 h and 48 h, a track post is not.

## Out of scope / later

- **FIRST_PAGE and PER_CLICK on live threads.** They come from two lab threads. The service's thread answer gives
  `clicks` and the comments read: compare them on prod and adjust.
- **Pausing r/homelab and r/selfhosted.** The review lists them as budget eaters: the owner's call.
- **Measure on prod after deploy:** actions per hour (`/stats` recent_actions), listing vs thread share, and Reddit
  posts' delay.
