# 0300 YouTube: new videos from the channel's public feed

Status: built v10.67 (2026-12-07), not deployed.

## Problem

YouTube intake stopped on the server about 2026-12-05 00:15 UTC, for all 43 `youtube_channel` sources.

- **The cause:** YouTube shows the server's IP its bot check. yt-dlp lists a channel's videos fine, but every
  per-video details call fails ("Sign in to confirm you're not a bot").
- **Every video was dropped:** the details call was the only way a video became a post, so a refused call meant no
  post.
- **Health lied:** 3 sources said "every item was skipped (15 videos): 15 the bot check". The other 40 said "healthy"
  and stored nothing new. A fetch's warning is never kept on the source, so only the platform silence alert (43 h)
  noticed.
- **Times were wrong too:** videos were dated by yt-dlp's `upload_date`, a day alone, stored as 00:00.

The channel's public feed (`https://www.youtube.com/feeds/videos.xml?channel_id=UC…`, or `?playlist_id=` for a
playlist) is not behind the bot check. It lists the newest 15 videos with exact times.

## What was built

1. **New videos come from the feed** (`YouTubeService.fetch_live_posts`, `parse_feed`).
   - Each entry gives the video id, title, exact published time, description (`media:description`), thumbnail,
     channel id and channel name.
   - **The post is keyed as before.** It is stored at `https://www.youtube.com/watch?v=<id>` with
     `external_id = <id>`. That is the form yt-dlp's `webpage_url` always took, so already stored videos are never
     stored twice (checked: all 496 YouTube posts in the local copy have exactly this url). A short's feed link
     (`/shorts/<id>`) is stored at the watch address too.
   - **Its time is exact** (`published_precision = "exact"`).
2. **The feed address**, resolved once (`YouTubeService.feed_url`):
   - a feed address as it is;
   - `UC…` or `/channel/UC…`: that channel's feed;
   - `/playlist?list=…`: the playlist's feed;
   - `@handle` or another channel address: its id, from `settings.youtube_channel_id`.
     - When the settings don't have it, it is read from the channel page (canonical link, identifier meta,
       `externalId`). If the page doesn't say, yt-dlp's flat listing of the newest video gives it (the listing is not
       behind the bot check).
     - The id found is returned in `recognised` and merged into the source's settings. It is also kept for the
       process.
3. **yt-dlp only adds details.** Details are the transcript, chapters, language, duration and tags.
   - Videos already stored with their details are not read again. Before, every fetch ran 15 details calls.
   - The lookup is the new `PostsRepository.stored_metadata(urls, keys)`.
   - **Details fail with YouTube refusing the server** (`BLOCKED`: the bot check, or "try again later"):
     - The video is stored from the feed with `metadata.details_missing = <why>`.
     - No more details are asked in that fetch.
   - **Details fail for another reason** (age restricted, timed out, yt-dlp failed): the video is stored from the feed
     the same way.
   - **No reader can watch the video yet** (`UNWATCHABLE`: private, members only, not live yet, unavailable): it is
     left out, as before. The next fetch tries again while the feed lists it.
   - **A video stored without its details** is asked again on each fetch while the feed still lists it, and is
     completed in place: one row, `details_missing` gone. While refused, it is not written again.
4. **Health tells the truth.**
   - **Refused by YouTube, new videos stored:** the fetch's posts are saved, and the fetch fails with why
     (`FetchedPosts.failure`). Example: "YouTube refuses this server the videos' details (the bot check): 2 videos
     kept from the channel feed without transcript or chapters (2 the bot check)". The source shows as failing in
     Needs attention, with that line.
   - **Refused, nothing new to store:** `EmptyFetch` with the same line.
   - **Other details failures and left-out videos:** a warning, as before.
   - **A source with no new video** is `empty`, a success.
5. **Dates for the archive.** The archive keeps reading through yt-dlp, as before. When yt-dlp gives a video's
   `timestamp`, the post is dated to the second; otherwise by its upload day.
6. **Smaller fixes:**
   - "Sign in to confirm your age" no longer counts as the bot check (it read "confirm you").
   - A `/channel/UC…/videos` address no longer lists `…/videos/videos`.

## No data repair

None is needed. The feed lists each channel's newest 15 videos. The first fetch after deploy stores every video
since the outage began (2026-12-05) that is still in its channel's last 15.

- **Measured on the report's example channel (feed read 2026-12-07):** 4 videos are newer than its newest stored one
  (12-03), and its feed's 15 reach back to 11-27.
- **A channel with more than 15 uploads since 12-05:** it misses the oldest. The archive (yt-dlp listing) can bring
  them, but only once details work again.
- **Videos stored before the outage** keep their 00:00 dates. They are not read again (they have their details).

## Tests

`insight_core.tests.test_source_sync_and_youtube_service`, with a recorded feed fixture
(`tests/fixtures/youtube/channel_feed.atom`; structure as served on 2026-12-07, names and ids made neutral), no
network. The tests cover:

- the feed parse;
- the outage replayed: both new videos kept, details asked once, the failure line;
- details that work: the feed's exact time kept;
- a video stored without details: completed later;
- a video not live yet: left out;
- an age-restricted video: kept, with a warning;
- handle resolution: once, kept in the settings, the listing as fallback;
- every address form;
- a wrong handle's 404;
- one post key from either path;
- archive timestamps;
- the kind passing the kept id;
- on the test database, the feed post and its details are one row.

## Out of scope / later

- **The 168 h cadence floor** (`YOUTUBE_PROFILE.cadence_floor`) exists because a fetch was 15 yt-dlp runs. A fetch is
  now one feed read plus details for new videos only. Lowering the floor is the owner's call; it is unchanged here.
- **Warnings are not kept on the source** (`source_fetch_state` has no column for them). Only failures show in
  health.
- **A refused fetch's channel id is not kept in the settings**: `recognised` is merged only on a successful outcome.
  The process cache covers it until a restart.
- **The archive and `inspect_channel`** still need yt-dlp details (the oldest video's date). They fail while the bot
  check lasts.
