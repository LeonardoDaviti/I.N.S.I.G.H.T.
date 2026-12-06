# 0301 Polling cadence, User-Agent and source names

Status: built v10.67 (2026-12-07), not deployed. From the health sweep of 2026-12-06 (news review, sections H and I).

## Problem

1. **Daily publishers were polled every 21 days.**
   - The cadence refresh took the mean gap as (newest − oldest) / (n − 1) over a source's newest 20 posts.
   - One old evergreen item among them (an "about" page dated 2016, a 2020 explainer) stretched it to 1,000–5,000 h.
   - The source then sat at the 21-day cap (504 h).
   - 26 posts were missing from 7 sources on 2026-12-06. Some are lost for good: one news feed holds about 2.5 days of items.
   - The opposite also happened. A source whose posts are stamped when they are fetched (microseconds apart) had a mean gap of 2.4 s, so it was polled hourly.
2. **Sites that refuse generic readers served a stand-in feed.**
   - The User-Agent was "INSIGHT Archive Fetcher/1.0".
   - One blog answered it with a 302 to a one-entry feed titled "Your feed reader has a problem".
   - Its source took that title as its name.
3. **Unnamed sources kept their address as their name.** Only generic_rss gave an unnamed source its feed's title. 14 Substack and page_watch sources kept URL names.

## What was built

1. **The usual gap is a median** (`schedule.cadence_gap`, the same rule in `repo_fetch_state._REFRESH_CADENCE_SQL`).
   - **A moment** is a distinct publication time. A time within 60 s (`SAME_MOMENT`) of the one before it is the same moment, so a batch stamped when it was fetched counts as one sample.
   - **The usual gap** is the median of the gaps between the source's newest 20 moments.
   - **Samples:** `cadence_sample_size` counts those moments. Under 3 moments, the tier stays `unknown` (6 h probation), as before.
   - **Storage:** the result is still stored in `sources.mean_gap_seconds`. The column name is kept; it now holds the median.
   - **Same reader everywhere:** the tiers, the interval, the backlog guard, the source doctor's "silent" check and health's "quiet" mark all read it unchanged.
   - **Parity:** tests pin the SQL to `cadence_gap` on the same posts (evergreen outlier, an even count, bursts, shared and near-shared times, the 60 s edge, a window cut, too few). The tier parity test is kept.
2. **Migration 0193** recomputes every source's cadence once at deploy.
   - It holds a literal copy of the refresh (window 20, 60 s, 3 samples, 12 h / 7 d), and a test pins it to the code's SQL.
   - Without it, the daily refresh would fix the sources up to 24 h after the deploy.
   - It writes only the cadence columns, one row per source, and no post. It is the same statement the scheduler runs daily.
3. **The interval rule is unchanged:** `min(gap, max(gap / 2, 24 h))`, clamped to 1 h..21 d, then the backlog guard.
   - **Decided, with tests:** no separate recency cap. Any usual gap under 7 days is already fetched at least every 84 h (3.5 days).
   - A 72 h cap would only change gaps of 6–7 days.
   - A "posted in the last 14 days" rule needs each source's newest post time in the runner's catalog, an extra read every run, for a gain not measured.
   - A source whose median gap is truly months keeps the 21-day cap.
4. **The User-Agent** is `INSIGHT/<version> (feed reader; +https://github.com/LeonardoDaviti/I.N.S.I.G.H.T.)` (`http.insight_user_agent`).
   - **The version** comes from `INSIGHT_VERSION` (`./update` exports VERSION into the image), else the checkout's VERSION file, else `dev`.
   - **The URL** is the public repository, already named by the Showcase. No e-mail address.
   - `RSS_USER_AGENT` still replaces the whole string.
5. **A site's stand-in feed is a failed fetch, never a name** (`kinds/base.refused_feed`, `redirected_single`).
   - **Refused:** the feed answered from another address after redirects, it holds exactly one item, and the source already holds two or more posts.
   - **Then:** the fetch raises EmptyFetch with "the site refuses our reader: <address> answered from <landing> with a one-item feed". Nothing is stored, health shows the error and backoff applies.
   - **No name:** a redirected one-item feed never names a source, even a new one.
   - **What still counts as a normal read:**
     - a feed that moved with its items;
     - a one-item feed at its own address;
     - the same address written another way (normalized).
   - **Limit:** the landing address is known on the scheduler's conditional reads (AddressMemory), which every scheduled generic_rss fetch uses.
6. **Every feed-like kind names an unnamed source** (`kinds/base.unnamed`; the runner and `inspection.named` write only where `display_name` is empty).
   - **substack:** the publication feed's title.
     - If the fetch already read the feed (archive API refused), it is not read twice.
     - Otherwise `/feed` is read once more, only while the source is unnamed.
     - A feed that does not answer costs no post.
   - **page_watch:** what the listing page calls its site (`source_names.page_name`): og:site_name, else its `<title>`. No extra request.
     - With conditional reads, a listing page that answers 304 brings no name. The name comes on the next changed read.

## Measured

On the review's sample of 141 slow sources (their newest ≤ 40 post dates, `discovery/a2/slowposts.json`), comparing the old interval with the new one (pure formula, no backlog guard):

| | Old (mean over span) | New (median of moments) |
|---|---|---|
| ≤ 24 h | 2 | 11 |
| 24–84 h | 9 | 28 |
| 84–504 h | 104 | 91 |
| at the 504 h cap | 26 | 11 |

- **Overall:** 110 sources faster, 16 slower (each by under ~10 %), 15 the same.
- **The named cases:**
  - one news feed: 492 h → 6 h;
  - a foundation's blog: 504 h → 35 h;
  - a news site: 504 h → 42 h;
  - a company newsroom: 504 h → 45 h;
  - a personal blog: 504 h → 60 h.
- **Not in the sample:** the release feed and the prize blog. Their new gaps come at deploy.

## Not done / later

- **Names already taken from a stand-in feed stay.** The rule never renames a source, so the owner renames it once.
- **`per_week` stays inflated by back-filled posts.** Section I reports it; it is a different count.
- **The "silent" and "quiet" checks** compare silence with the usual gap. With the median, a bursty source can read as silent somewhat sooner; it is not measured yet.
