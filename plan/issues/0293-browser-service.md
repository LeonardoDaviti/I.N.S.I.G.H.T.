# 0293 Browser service: INSIGHT reads what plain HTTP cannot, with the owner's own sessions

Status: **spec · ready-for-agent** (2026-11-29). Measured on the owner's machine (lab: `plan/research/browser-lab/REPORT.md`,
private). Not built. Gates G1 and G2 run on the server before the parts they gate ship ON.

## Problem Statement

The owner reads Reddit and the web through INSIGHT, but INSIGHT can no longer see much of it:

- **Reddit is closed to servers.** Every server path answers 403 (OAuth app refused, public `.rss`/`.json`, the owner's
  private feed, Redlib). r/LocalLLaMA, about 63 posts a day, has had no new post in INSIGHT since 2026-11-17. The
  owner's own home feed, the subreddits they follow and the discussions under posts never reach INSIGHT.
- **Even when Reddit worked, INSIGHT got less than a reader sees:** the old feed gave no author, no points, no comment
  count and no comments.
- **Pages built by scripts or behind bot walls are lost.** On the 2026-11-27 server copy, 130 posts stayed "summary
  only" because their page needs a script, and 362 because the site answered 403 to INSIGHT's fetcher, while a person
  in a browser reads them fine.
- The owner wants an "agent with a browser", like a bot that reads with the owner's own accounts, that runs on its
  own for months without being noticed as a bot and without costing much CPU or memory.

## Solution

A **browser service**: one container, opt-in, on INSIGHT's internal network, that reads the web the way the owner
does, at a reader's pace.

- **Public pages** that INSIGHT's normal fetch could not read (script-built or bot-walled) are rendered once by a
  lightweight engine (Lightpanda) and handed to INSIGHT's own article reader, which decides as always whether it is
  the full article.
- **The owner's Reddit** is read through a real browser that the owner logged into once, from a page inside INSIGHT.
  The login survives restarts (about 6 months). INSIGHT reads each followed subreddit's "new" page and the owner's
  home feed like a person scrolling, keeps every post's author, points, comment count, flair and full body, follows
  how points grow, and reads the discussions of the posts that matter.
- **Home-feed posts are stored too** ("seen in your Reddit feed"), also from subreddits INSIGHT does not follow;
  those subreddits are not sources, but good ones are suggested as sources later.
- In INSIGHT, Reddit posts look and behave like every other post (feed, post page, News, stories, entities, tracks),
  with points and a discussion panel like Hacker News posts.
- The browser never has database access, never gets the owner's password, and stops at the first sign of being
  limited.

## User Stories

**Reading Reddit through INSIGHT**

1. As the owner, I want INSIGHT to read every subreddit I follow as a source again, so that r/LocalLLaMA and others fill my feed after weeks of silence.
2. As the owner, I want each Reddit post to show its author, so that I know who wrote it (the old feed never gave one).
3. As the owner, I want each Reddit post to show its points and comment count, so that I can tell what the community valued.
4. As the owner, I want to see how a post's points grew over its first hours, so that I can tell a rising post from a stale one.
5. As the owner, I want a text post's full body with its formatting (lists, code, tables, links), so that I read it in INSIGHT as well as on Reddit.
6. As the owner, I want a link post to show the linked article read in full, so that I read the news, not just a title.
7. As the owner, I want a post's flair ("News", "New Model", "Question | Help"), so that I can tell announcements from questions.
8. As the owner, I want a post's type (text, link, image, video, gallery), so that I know what I will find before opening it.
9. As the owner, I want image and gallery posts to show their images, so that image-only posts are not empty in INSIGHT.
10. As the owner, I want posts that INSIGHT already stored to be updated, not duplicated, when they are seen again, so that a post appears once.
11. As the owner, I want a newly added subreddit (e.g. r/selfhosted) to be read like the others from its first round, so that adding one needs nothing special.
12. As the owner, I want a new subreddit's first round to bring the last few days, so that it does not start empty.
13. As the owner, I want each subreddit read at its own pace (busy ones more often, quiet ones less), so that nothing is missed and no request is wasted.

**Home feed and discovery (option C)**

14. As the owner, I want my Reddit home feed read once or twice a day, so that INSIGHT sees what Reddit shows me.
15. As the owner, I want home-feed posts stored as "seen in your Reddit feed", also from subreddits I have not added, so that nothing I would have seen is lost.
16. As the owner, I want those subreddits not to become sources by themselves, so that my sources stay my choice.
17. As the owner, I want INSIGHT to suggest a subreddit as a source when its feed posts keep being good, so that my sources grow from evidence.
18. As the owner, I want subreddits I joined on Reddit but did not add to INSIGHT to be suggested, so that both lists stay aligned.
19. As the owner, I want a feed post's place in my feed and the time it was there kept, so that "Reddit put this at #3 for me" can be a signal later.
20. As the owner, I want a feed post from a subreddit I already follow to gain only the feed sighting, so that it is not stored twice.

**Discussions**

21. As the owner, I want the discussion of a Reddit post in News or a track read automatically, so that I see what people add beyond the post.
22. As the owner, I want the discussion of any Reddit post I open read on demand, so that I can ask for it.
23. As the owner, I want a Reddit discussion summarized by Haiku with cited comments, like Hacker News discussions, so that I read the gist quickly and can check it.
24. As the owner, I want the comments with the most replies opened first, so that a long thread's important branches are kept.
25. As the owner, I want a thread read to at most INSIGHT's cap (200 comments, 60 top-level), so that a big thread does not cost hundreds of requests.
26. As the owner, I want a News row to say "discussion: N points" for Reddit posts as it does for Hacker News, so that both look alike.

**Public pages**

27. As the owner, I want a post whose page needs a script to be read in full when a browser can show it, so that fewer posts say "Summary only".
28. As the owner, I want a post whose site blocked INSIGHT's fetcher to be read through the browser once, so that bot-walled news is read in full.
29. As the owner, I want a page that shows a bot challenge even to the browser marked as "challenged", so that a challenge page is never stored as an article.
30. As the owner, I want a challenged page not retried for 7 days, so that INSIGHT does not hammer a site that refuses.
31. As the owner, I want paywalled pages to stay "paywalled", so that INSIGHT never takes paid content.
32. As the owner, I want posts already read in full never rendered again, so that the browser costs nothing for them.

**Session and login**

33. As the owner, I want to log in to Reddit once, from a page inside INSIGHT behind INSIGHT's login, so that the login never needs an open port or a terminal.
34. As the owner, I want to paste a magic link or a code into that login page, so that email-based Reddit logins work (noVNC cannot paste).
35. As the owner, I want INSIGHT never to store my Reddit password, so that a leak of INSIGHT cannot leak it.
36. As the owner, I want the settings page to say "Reddit: logged in as FeiX7" or "log in again", so that I know the state without guessing.
37. As the owner, I want the login to survive server reboots, container restarts and crashes, so that I log in once for months.
38. As the owner, I want INSIGHT to stop reading Reddit and tell me as soon as the session is logged out, so that it never keeps trying on a dead session.

**Pace and account safety**

39. As the owner, I want the browser to behave like one reader (a few seconds between actions, never a burst), so that my account is not flagged.
40. As the owner, I want the browser to stop at the first rate limit or challenge and wait at least an hour (doubling on repeat), so that a warning never turns into a ban.
41. As the owner, I want a daily cap of reader actions per site, so that a bug cannot spend my account's reputation.
42. As the owner, I want the browser to click only real "more replies" buttons, never links that leave the page, so that it does not repeat the 157-click mistake.
43. As the owner, I want my logged-in session used only by fixed, rule-based reading, never by an AI agent, so that a malicious page cannot make anything post, vote or message with my account.
44. As the owner, I want new reading code to be tried on one page with its request count logged before it runs in a loop, so that mistakes cost one page.

**Operating it**

45. As the owner, I want the browser's requests, rate limits, challenges, logouts, renders, CPU and memory counted, so that the weekly hardware report shows its cost and whether the account is at risk.
46. As the owner, I want the browser to use no CPU and little memory between rounds, so that it does not weigh on the server.
47. As the owner, I want the browser container to run with no database access, so that a compromised page reaches nothing of INSIGHT.
48. As the owner, I want the browser optional (off unless enabled), so that self-hosters without it lose nothing.
49. As a self-hoster, I want to enable the browser with one setting and log in from the settings page, so that I can read my own Reddit too.
50. As a self-hoster, I want the engines pinned and their telemetry off, so that my reading is not reported anywhere.
51. As the owner, I want posts from the browser to flow through the same workers as every post (full text, entities, stories, News, Haiku questions), so that nothing needs a second pipeline.
52. As the owner, I want the browser's daily budget and pace visible and adjustable in settings, so that I can slow it down if Reddit tightens.
53. As a developer, I want INSIGHT to reach the browser through one client with the same shape as its HTTP client, so that a fake browser can replace it in tests.

## Implementation Decisions

**Two engines, each for what it does best (measured, see Further Notes)**

- Public pages: **Lightpanda 1.0.6**, pinned, telemetry off, **one process per page, never tabs** (an independent
  test saw 8 GB with 10 tabs in one process). Moli 1.1.28 (Apache-2.0) is the documented fallback engine (same results,
  2.9× CPU, 1.7× memory). Headless Chromium is not used (bot-walled on 37 of 39 pages).
- Owner's sessions: **real Chromium with a window on a virtual display, one persistent profile per site**, opened for a
  round and closed after it. Never move a session's cookies into another engine (a session must keep one fingerprint).
- Not used: Bladebro (Chromium-sized, no result gain, single maintainer, self-update), cloud browsers (sessions would
  leave the server), stealth or fingerprint-spoofing tools (they make a browser stranger, not more normal).

**The browser service (new container)**

- One image: the Lightpanda binary, Chromium, a virtual display, noVNC and a small API process. Opt-in compose
  profile. Memory limit 1.5 GB. Internal network only; no database credentials; no Docker socket; non-root.
- Volumes: one persistent profile per site (the login lives there).
- Start-up clears stale locks so that all three restart cases work: Chromium's profile lock left by a killed
  container, and the virtual display's lock left inside a stopped container (both broke a start in the lab).
- **The service owns the pace**, because only it sees every request a page makes: action spacing (3–5 s, jittered),
  the per-site daily action budget (start 300 actions; spread over the day's hours, listings first: 0303), the
  stop-and-pause rule on the first 429, 403 or challenge (≥ 1 h, doubling), and request counting per round.
- Site extractors are plain scripts run inside the page, one per site (Reddit first), reusable later by the browser
  extension of 0262. Reddit listing records come from each post element's attributes and its text-body element's HTML;
  thread records from each comment element's attributes and its comment-body element.
- API contract (shapes, not paths):
  - render(url) → {status, final_url, html, challenged}: Lightpanda, public pages only.
  - session_status(site) → {logged_in, as, checked_at, cookie_days_left}.
  - login_start(site) / login_open(site, address) / login_end(site): the login window (noVNC) is reachable only through
    INSIGHT's authenticated settings page, and only while logging in; login_open opens an address the owner pastes
    (magic links).
  - listing(site, url, known_ids, max_scrolls) → {records, stopped_at_known, actions, requests, status}.
  - thread(site, url, max_clicks, cap) → {post, comments, actions, requests, status}.
  - Every answer carries the request and action counts; a limited answer says limited and until when.
- Every address passes the same public-address check as INSIGHT's HTTP client before the browser navigates.

**Inside INSIGHT (existing modules deepened, no parallel paths)**

- **The browser client**, next to the existing HTTP client, with the same text-fetch shape. A limited answer becomes
  the same limiting error the HTTP client raises, so the existing per-host pacing and backoff apply unchanged.
- **Full-text reading** decides the fallback: a read whose outcome is "needs script", or a 403 whose body is a bot
  wall, is read once more through the browser; the post records that it was rendered. A new outcome **challenged**
  (the browser met a challenge too) is shown like the other "summary only" reasons and not retried for 7 days.
  404/402/451 and paywalled pages are never rendered.
- **The Reddit subreddit kind** keeps its name and its sources; its transport changes from the refused API to the
  session's listing. A round opens the subreddit's "new" page, reads the records, scrolls only while every post is
  new, and stops at the first post already stored. Each subreddit's interval follows its measured cadence. A record
  becomes a post with the same shape as every kind's posts (title, address = permalink, author, published time, body
  HTML through INSIGHT's sanitizer, media), deduplicated by address.
- **Reddit metadata on a post**: the latest points, comment count, flair, post type, link domain, and a list of
  sightings, each {points, comments, seen_at, seen_on: subreddit page | home feed (with rank)}. A sighting of an already
  stored post updates it; it never creates a second post.
- **The home feed** is read 1–2 times a day into one feed source per account ("Your Reddit feed"), 2 scrolls a read
  (~75 posts, measured 2026-11-30: 77 records from 58 subreddits; owner 2026-11-30: FEED_SCROLLS). Feed posts from a
  followed subreddit attach a sighting to that subreddit's post; feed posts from other subreddits are stored in the
  feed source. A feed post's **voice** is its subreddit (as a repost's voice is its author), so a feed of 22
  subreddits does not count as one voice.
- **Source suggestions**: a daily pass reads the account's subscription list; subreddits in it, or whose feed posts
  reach News or a track repeatedly (bar measured before it is set), are suggested through the existing source-adding
  path. Nothing becomes a source without the owner.
- **Discussions**: Reddit becomes a discussion host next to Hacker News, Lobsters and the forums. The existing planner
  picks threads (posts in News or a track while young, and posts the owner opens); its reads go through the browser's
  thread call with the click rule (only "more replies" buttons inside the comment tree, biggest first, then the
  bottom "more comments"; ≤ 20 clicks; stop at the cap of 200 comments / 60 top-level). Comments are kept and asked
  as for every host. A thread read also refreshes the post's points and comment count.
- **Session state** (one new table): site, logged in, as whom, checked at, cookie days left, last error, paused until.
  A round first checks the session; logged out stops the round and the site until the owner logs in again.
- **Settings**: a Connections entry per session site with its state, a log-in / log-out action, the login window
  embedded through INSIGHT's authenticated proxy, a paste box for magic links, and the daily budget and pace.
- **Counters**: requests, actions, 429s, challenges, logouts, renders and rendered-to-full per day, and the
  container's CPU and memory, into INSIGHT's metrics and the weekly hardware report.
- One migration: the session table and the new "challenged" outcome; points and sightings live in the post's
  existing metadata.

**Order of slices** (each its own commit; the merge rule: one area at a time)

1. Container + browser client + the full-text fallback (public pages). Ships ON after G2.
2. Reddit subreddits through the session + points and sightings. Ships ON after G1.
3. Settings: session state, login, pace.
4. Reddit discussions.
5. Home feed (option C) + source suggestions.

## Testing Decisions

**What a good test is here**: it drives INSIGHT or the service through the entry points they already have and
checks what the owner would see (posts stored, their fields, outcomes, pauses, counts), never internal calls. Every
test is offline and makes no request to Reddit or any real site.

**Seam 1: one fake browser client inside INSIGHT** (prior art: the kind fakes used by the kind tests; the fake HTTP
and no-sleep host limiter in the discussions tests; the full-text tests). It replays scrubbed listing, feed and
thread records modelled on the lab captures, and can answer limited, challenged or logged out. Tests:

- A subreddit round stores new posts with author, points, comments, flair, type, body HTML (lists, code, tables kept
  through the sanitizer) and media; a second round with overlapping records adds only the new post, updates points on
  the rest and stops at the first known post.
- A post seen three times has three sightings and its latest points; points never create a second post.
- A new subreddit's first round brings its first page and stops at the scroll limit.
- A feed round: followed-subreddit posts gain a sighting with their rank; other posts land in the feed source with
  their subreddit as voice; no source is created.
- Suggestions: a subreddit from the subscription list, and one whose feed posts reach News repeatedly, are suggested;
  nothing is added without the owner.
- Discussions: a Reddit thread for a News post is planned, read through the thread call, capped at 200/60, asked;
  the News row shows its points; the post's points refresh.
- Pace: a limited answer stops the round, pauses the site, and the next round does nothing until the pause ends; a
  logged-out answer stops after one call and the settings API reports "log in again".
- Full text: "needs script" → one render → full; a bot-wall 403 → one render; challenged → stored as challenged, not
  retried for 7 days; 404/402/451/paywalled → never rendered; a post already full → zero renders; a private address
  is refused before the browser is asked.
- Budget: when the day's actions are spent, no round starts until the next day.

**Seam 2: the browser service against a local test web server** (prior art: the backend test runner's disposable
containers; the lab's saved pages). Saved Reddit listing and thread pages, challenge pages and script-built pages are
served locally. Tests:

- Pace: consecutive actions are ≥ 3 s apart; the day's budget is never exceeded; a 429 page stops the round and the
  pause holds.
- Thread rule: only "more replies" buttons inside the comment tree are clicked, never permalink links; the page never
  navigates away; clicks stop at the cap.
- Extractors: the saved Reddit pages give the exact records the INSIGHT-side fixtures expect (so seams 1 and 2 agree).
- Restarts: a persistent cookie set on the local test site survives a new container on the volume, the same container
  stopped and started, and the same container killed and started.
- Resources: 100 renders stay under 400 MB peak with no growth across three runs; the service idles under 60 MB with
  no browser running.
- Isolation: no published ports outside a login, no Docker socket, non-root, no database address in its environment.

**Gates on the server** (once, the owner present for G1):

- **G1**: the owner logs in through INSIGHT's settings page; then a subreddit "new" page and the home feed are read
  as pages (≥ 25 posts each, no block), the container is restarted all three ways and still logged in, and the same
  holds 24 h later. Fail → the Reddit slices do not ship; Reddit stays with the extension of 0262.
- **G2**: every "needs script" and bot-walled 403 post of the newest server copy rendered from the server's network,
  Lightpanda against Chromium; the fallback ships only if Lightpanda gives ≥ 90% of Chromium's full articles.

**Real-data check** (the release's one run on the read-only server copy): rendered posts counted full / challenged /
still short with exact rows; every other post's outcome and text unchanged.

**Production counters instead of live probes**: no scheduled probe suite. Usefulness and long-term safety are read
from the counters in the weekly hardware report: posts a day per subreddit, feed posts stored, discussions read,
requests and actions a day, 429s, challenges, logouts, rendered-to-full a day, CPU and memory.

## Out of Scope

- An AI agent driving a browser (Haiku with Anthropic's browser tool): a later spec, public pages only, never a
  logged-in session.
- The browser extension for the owner's own browser (0262): it will reuse the site extractors; not built here.
- INSIGHT's own losses the lab found: the article extractor missing about 10 long rendered articles, and "not the
  same article" rejecting 7–9 bot-walled articles. Separate issues, generalized, from a case set.
- Sites other than Reddit through a session (X and others): the session design allows them; none is built.
- Full-size images for every post (one extra page open each); history beyond what a listing shows (Reddit stops near
  1,000 posts); passing Cloudflare challenges; paywalled content.
- A points threshold for reading discussions: added later from the measured budget.

## Further Notes

**Measured in the lab (owner's machine, 2026-11-29)**

| What | Number |
|---|---|
| Lightpanda 1.0.6, 90 real failed pages | 91 CPU-s, 218 MB peak, 9/51 "needs script" → full, 7/39 bot-walled → full, 9 paywalled told right |
| Moli 1.1.28, same pages | 263 CPU-s, 379 MB, same results |
| Chromium with a window, same pages | ~10 CPU-s a page, 1.8 GB, 9 and 4 full |
| Chromium headless | 1.1 GB, bot-walled on 37 of 39 |
| Plain HTTP today | 2/51 and 0/39 |
| Session container idle / reading Reddit | 407 MB, 5% of a core / 630–815 MB |
| Reddit listing open | ~40 requests (the page's own), 27 posts, all fields on every post |
| Each further scroll | 1–6 requests; +25 posts every 3–4 scrolls; 8 scrolls = 77 posts = 3.5 days of r/selfhosted |
| Revisit after 2.5 h | stop-at-known worked; 13 of 26 posts changed points (95→112, 295→304), comments 75→88 |
| Longest text body (7,193 chars) | listing body = thread body except table whitespace; HTML keeps tables, lists, code, links |
| Gallery post page | 3 full-size images (listing: previews only) |
| Thread, 75 comments | 74 read, no clicks needed, ~52 requests |
| Thread, 388 comments | 226 read in 19 clicks + 3 scrolls, ~85 requests, 2.5 min, all 200 |
| Login | once by magic link (pasted through the service), cookie 181 days, alive 10 h later through all three restart kinds |

**Why the browser is not the only limit**: of the 51 "needs script" pages, about 20 are really short and 3 are
Cloudflare challenges no engine passes; about 10 render a long article INSIGHT's extractor misses.

**Estimated daily cost at the planned pace (to be confirmed by the counters)**: ≈ 900–1,000 page requests and ≈ 100
reader actions a day on Reddit (r/LocalLLaMA every 3 h, r/selfhosted every 6 h, feed twice, subscriptions once, ~5
threads), ≈ 5–10 CPU-minutes and 0.6–0.8 GB only while a round runs; Lightpanda ≈ 1 CPU-s per failed page.

**Mistakes the spec guards against (from the lab)**: a reader that clicked every "more replies" match (including
permalink links) made 157 clicks in 29 s and got a 429; stale profile and display locks broke two restart kinds; JSON
listings answered 403 while pages worked (read pages, never JSON).

**Risk stated to the owner**: reading a logged-in account by automation is not sanctioned by Reddit's terms; reader
pace and one stable browser are the lowest-signal shape, not a guarantee. A secondary account is advised. Hacker
News needs no browser: its public APIs give whole threads, and every young HN thread is read already (0280, the
"hn" planner step).
