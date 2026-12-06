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
   - An hour's unused allowance carries into the next hours of the same UTC day, at most CARRY_HOURS (2) hours'
     worth (25 at 300). A new UTC day starts with no unused carry.
   - Available this hour = carry + the hour's allowance − the hour's actions, never above what the day has left.
   - Only reading calls are gated: `kind` "listing" (status check, listing, subscriptions) or "thread". A public
     page's render and the owner's login calls have no kind. The actions inside a started call are not gated either;
     they count in the hour.
   - A call that does not fit is `limited`, reason **"hour"**, `until` the next hour. Like "window", it is never a
     pause.
     - `kinds/reddit.py`: the round is skipped (KindUnavailable, READER_HOUR). No pause is kept, nothing fails.
     - `markx/discussions.py`: the thread is deferred to `until` (the existing BrowserLimited path).
     - The settings page's "check now" keeps no pause for "hour" or "window".
   - The 10-minute window, the daily budget and stop-on-429 are unchanged.
2. **Listings first.**
   - A listing starts while the hour has at least one action left. If its round spends more than the hour had, the
     overrun is a debt taken from the next hours (a debt survives midnight).
   - A thread read starts only when its whole round (`need` = max_clicks + 1 = 21) fits, and it must still leave the
     listings their share: ⌈(1 − THREAD_SHARE)·allowance⌉, 8 of 12 or 13. So at 300 it needs 29 actions available.
   - Threads read only what listings leave over about two hours, and they never borrow.
   - Simulated day at 300, threads taking 8 actions each:

     | Listing actions per 20 min | Thread reads a day |
     |---|---|
     | 2 | 17 |
     | 3 | 8 |
     | 4 | 0 |
3. **Fewer thread re-reads** (`markx/discussions.skip_rereads`, run each pass before `due`).
   - A Reddit thread (any browser host) is read when wanted and at 2 h.
   - The 12 h and 48 h re-reads happen only while its post is in the newest News run's rows or a reader wanted it.
   - Any other due re-read moves to the next FETCH_AFTER point, or ends. A post that joins News later is still read
     at 48 h.
   - Hacker News, Lobsters and forums are public reads and are never skipped.
   - The pass reports `rereads_skipped`.
4. **The reader sees the hour** (Sources → Connections → Browser sessions).
   - The service's `/stats` gives each site `hour {allowance, actions, carry, left, next_at}`.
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
| `BROWSER_THREAD_SHARE` | 0.4 | What threads may take of an hour's allowance |
| `BROWSER_SPREAD` | 1 | "0" is the old one-lump day (the Docker tests' main service) |

Raising the daily total (~450 was proposed in the review) is **the owner's decision and is not made here**. The total
requests a day do not rise with this change.

## Tests

- `browser/tests/test_pace_hours.py` (no Docker): the hours sum to the day; a listing stops at the hour's
  allowance with "hour", no pause; a listing's overrun is the next hour's debt; a thread reads only what listings
  leave; the carry is 2 h at most and drops at midnight; a debt survives midnight; a whole simulated day stays at or
  under the budget and is read through 22+ hours; a restart keeps the hour; an old state file loads.
- `browser/tests/test_service.py` (Docker): the main and budget services run with `BROWSER_SPREAD=0`; the window
  service's `/stats` shows the hour.
- `test_browser_0293`: a spent hour (status or listing) is a skip, never a pause.
- `test_browser_settings_0293`: the hour reaches the page; a check in a spent hour keeps no pause.
- `test_reddit_discussions_0293`: "hour" defers a thread like the other reasons; a News post and a reader's post are
  read at 12 h and 48 h, a track post is not.

## Out of scope / later

- **A thread's `need` from its size.** A thread call reserves 21 actions; a 75-comment thread took 1. Asking
  `max_clicks` from the listing's comment count would let more threads fit. This needs measuring first.
- **Pausing r/homelab and r/selfhosted.** The review lists them as budget eaters: the owner's call.
- **Measure on prod after deploy:** actions per hour (`/stats` recent_actions), listing vs thread share, and Reddit
  posts' delay.
