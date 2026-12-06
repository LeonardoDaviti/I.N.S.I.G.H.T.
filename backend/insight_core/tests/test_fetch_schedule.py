"""The fetch schedule: one pure decision for "should this source be fetched now?" (no DB, no clock). Expected values
are worked by hand from the rules, not recomputed the way the code does.
"""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

from insight_core.db.repo_fetch_state import FetchStateRow
from insight_core.ingestion.kinds.base import PolitenessProfile
from insight_core.ingestion.schedule import (
    Availability,
    CadenceStats,
    CadenceTier,
    DecisionKind,
    TIER_INTERVAL_MAX,
    backoff_delay,
    cadence_gap,
    cadence_stats,
    decide_fetch,
    fetch_interval,
    tier_for,
)
from insight_core.ingestion.types import OutcomeStatus

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
H = timedelta(hours=1)
D = timedelta(days=1)

RSS = PolitenessProfile(concurrency_pool="host-lock")
YOUTUBE = PolitenessProfile(
    concurrency_pool="ytdlp", cadence_floor=168 * H, min_posts_per_fetch=15,
    requires="ytdlp", blocking_io=True,
)
TELEGRAM_MTPROTO = PolitenessProfile(concurrency_pool="host-lock", requires="telegram_creds")

ALL_ON = Availability(ytdlp_enabled=True, telegram_credentials=True)
YTDLP_OFF = Availability(ytdlp_enabled=False, telegram_credentials=True)


def stats(**overrides) -> CadenceStats:
    """A healthy, fast-ish source with a success an hour ago; override what the case needs."""
    base = dict(
        post_count=50,
        mean_gap=6 * H,
        sample_size=20,
        tier=CadenceTier.FAST,
        override_hours=None,
        max_posts_per_fetch=20,
        last_success_at=NOW - H,
        last_outcome=OutcomeStatus.HEALTHY,
        consecutive_failures=0,
        next_retry_at=None,
    )
    base.update(overrides)
    return CadenceStats(**base)


def decide(s: CadenceStats, profile: PolitenessProfile = RSS, **kwargs):
    kwargs.setdefault("force", False)
    kwargs.setdefault("availability", ALL_ON)
    return decide_fetch(s, profile, NOW, **kwargs)


class DecideFetchTests(unittest.TestCase):
    def test_a_story_linking_its_page_makes_it_due_once(self):
        """Due now while no fetch succeeded since the link; backoff still wins (0114)."""
        page = "https://lab.example.com/news/a-release"
        d = decide(stats(linked_wanted_at=NOW - H / 2, linked_url=page))
        self.assertEqual((d.kind, d.fetch), (DecisionKind.FETCH_LINKED, True))
        self.assertIn(page, d.detail)
        self.assertEqual(decide(stats(linked_wanted_at=NOW - 2 * H, linked_url=page)).kind, DecisionKind.SKIP_NOT_DUE,
                         "a fetch succeeded after the link")
        backoff = stats(linked_wanted_at=NOW - H / 2, consecutive_failures=2, next_retry_at=NOW + H)
        self.assertEqual(decide(backoff).kind, DecisionKind.SKIP_BACKOFF)

    def test_new_source_is_fetched(self):
        d = decide(stats(post_count=0, last_success_at=None, last_outcome=None,
                         tier=CadenceTier.UNKNOWN, mean_gap=None, sample_size=0))
        self.assertEqual(d.kind, DecisionKind.FETCH_NEW_SOURCE)
        self.assertTrue(d.fetch)

    def test_unknown_tier_is_on_6h_probation(self):
        unknown = dict(tier=CadenceTier.UNKNOWN, mean_gap=None, sample_size=2)
        not_yet = decide(stats(**unknown, last_success_at=NOW - 5 * H))
        self.assertEqual(not_yet.kind, DecisionKind.SKIP_NOT_DUE)
        self.assertFalse(not_yet.fetch)
        self.assertEqual((not_yet.interval, not_yet.interval_basis), (6 * H, "probation"))

        due = decide(stats(**unknown, last_success_at=NOW - 6 * H))
        self.assertEqual(due.kind, DecisionKind.FETCH_DUE)
        self.assertTrue(due.fetch)

    def test_a_source_is_fetched_at_its_own_pace(self):
        """A source is fetched at its own gap; a slower one at half its gap (at least daily, at most 21 days)."""
        cases = [
            (timedelta(minutes=30), CadenceTier.FAST, 1 * H),       # every 30 min: every tick
            (6 * H, CadenceTier.FAST, 6 * H),                        # its own gap
            (2 * D, CadenceTier.MEDIUM, 24 * H),                     # half of 2d, at least a day
            (30 * D, CadenceTier.SLOW, 15 * D),                      # half its gap
            (365 * D, CadenceTier.SLOW, 21 * D),                     # at most 21 days
        ]
        for gap, tier, interval in cases:
            with self.subTest(gap=gap):
                s = stats(mean_gap=gap, tier=tier, max_posts_per_fetch=100)   # a window the guard never binds
                self.assertEqual(fetch_interval(s, RSS), (interval, "tier"))

    def test_a_source_posting_daily_or_slower_is_never_fetched_less_often_than_before(self):
        for gap in (20 * H, 24 * H, 36 * H, 48 * H, 3 * D, 10 * D, 60 * D):
            with self.subTest(gap=gap):
                before = min(max(gap * 0.5, 24 * H), 21 * D)
                interval, _ = fetch_interval(stats(mean_gap=gap, tier=tier_for(gap, 20), max_posts_per_fetch=100), RSS)
                self.assertLessEqual(interval, before)

    def test_medium_source_is_half_its_gap(self):
        s = stats(mean_gap=3 * D, tier=CadenceTier.MEDIUM)
        self.assertEqual(fetch_interval(s, RSS), (36 * H, "tier"))

    def test_slow_source_is_capped_at_21_days(self):
        s = stats(mean_gap=60 * D, tier=CadenceTier.SLOW)
        self.assertEqual(fetch_interval(s, RSS), (21 * D, "tier"))

    def test_a_very_fast_source_is_fetched_every_tick(self):
        # 30m gap x 20 posts per fetch = the feed rolls over in 10h; its own pace (the tick) is sooner.
        s = stats(mean_gap=timedelta(minutes=30), max_posts_per_fetch=20)
        self.assertEqual(fetch_interval(s, RSS), (1 * H, "tier"))
        # a post every ~10 minutes, 25 in the feed = a 4.25h window: hourly
        s = stats(mean_gap=timedelta(minutes=10.2), max_posts_per_fetch=25)
        self.assertEqual(fetch_interval(s, RSS), (1 * H, "tier"))

    def test_backlog_guard_binds_once_a_quarter_of_the_window_is_under_the_interval(self):
        # 4d gap x 1 post listed = a 4d window: half its gap (2d) would let it fill past a quarter (1d)...
        s = stats(mean_gap=4 * D, tier=CadenceTier.MEDIUM, max_posts_per_fetch=1)
        self.assertEqual(fetch_interval(s, RSS), (1 * D, "backlog_guard"))
        # ...it can only make a source sooner: a guard past the interval changes nothing.
        s = stats(mean_gap=4 * H, max_posts_per_fetch=20)
        self.assertEqual(fetch_interval(s, RSS), (4 * H, "tier"))

    def test_backlog_guard_beats_the_youtube_floor(self):
        # 2h gap x max(5, 15) = a 30h window, a quarter of it well under the 168h yt-dlp floor.
        s = stats(mean_gap=2 * H, max_posts_per_fetch=5)
        self.assertEqual(fetch_interval(s, YOUTUBE), (7.5 * H, "backlog_guard"))

    def test_backlog_guard_never_goes_below_one_hour(self):
        for gap in (timedelta(minutes=1), timedelta(minutes=8)):  # windows of 20m and 2.7h
            with self.subTest(gap=gap):
                s = stats(mean_gap=gap, max_posts_per_fetch=20)
                self.assertEqual(fetch_interval(s, YOUTUBE), (1 * H, "backlog_guard"))

    def test_override_beats_tier_guard_and_floor(self):
        for profile, s in (
            (RSS, stats(override_hours=6.0, mean_gap=60 * D, tier=CadenceTier.SLOW)),
            (RSS, stats(override_hours=6.0, mean_gap=timedelta(minutes=1))),
            (YOUTUBE, stats(override_hours=6.0, mean_gap=3 * D, tier=CadenceTier.MEDIUM)),
            (RSS, stats(override_hours=6.0, tier=CadenceTier.UNKNOWN, mean_gap=None, sample_size=1)),
        ):
            with self.subTest(profile=profile.concurrency_pool, tier=s.tier):
                self.assertEqual(fetch_interval(s, profile), (6 * H, "override"))

    def test_youtube_gets_the_weekly_profile_floor(self):
        s = stats(mean_gap=3 * D, tier=CadenceTier.MEDIUM)
        self.assertEqual(fetch_interval(s, YOUTUBE), (168 * H, "profile_floor"))

    def test_backoff_window_in_the_future_skips(self):
        d = decide(stats(consecutive_failures=3, next_retry_at=NOW + 2 * H,
                         last_outcome=OutcomeStatus.ERROR, last_success_at=NOW - 30 * D))
        self.assertEqual(d.kind, DecisionKind.SKIP_BACKOFF)
        self.assertFalse(d.fetch)
        self.assertEqual(d.next_retry_at, NOW + 2 * H)

    def test_expired_backoff_retries_even_inside_the_tier_interval(self):
        d = decide(stats(consecutive_failures=3, next_retry_at=NOW - timedelta(minutes=1),
                         last_outcome=OutcomeStatus.ERROR, last_success_at=NOW - H))
        self.assertEqual(d.kind, DecisionKind.FETCH_RETRY)
        self.assertTrue(d.fetch)

    def test_force_beats_active_backoff(self):
        d = decide(stats(consecutive_failures=3, next_retry_at=NOW + 2 * H), force=True)
        self.assertEqual(d.kind, DecisionKind.FETCH_FORCED)
        self.assertTrue(d.fetch)

    def test_force_beats_freshness(self):
        d = decide(stats(last_success_at=NOW - timedelta(minutes=5)), force=True)
        self.assertEqual(d.kind, DecisionKind.FETCH_FORCED)

    def test_force_never_beats_ytdlp_off(self):
        """The manual paths obey the yt-dlp switch."""
        d = decide(stats(), YOUTUBE, force=True, availability=YTDLP_OFF)
        self.assertEqual(d.kind, DecisionKind.SKIP_UNAVAILABLE)
        self.assertFalse(d.fetch)
        self.assertIsNone(d.next_due_at)

    def test_ytdlp_off_is_unavailable_not_backoff(self):
        """yt-dlp-off sources are not counted as backoff."""
        d = decide(stats(consecutive_failures=4, next_retry_at=NOW + H), YOUTUBE,
                   availability=YTDLP_OFF)
        self.assertEqual(d.kind, DecisionKind.SKIP_UNAVAILABLE)
        self.assertIn("yt-dlp", d.detail)

    def test_ytdlp_off_does_not_touch_host_lock_kinds(self):
        d = decide(stats(last_success_at=NOW - 25 * H), RSS, availability=YTDLP_OFF)
        self.assertEqual(d.kind, DecisionKind.FETCH_DUE)

    def test_missing_telegram_credentials_are_unavailable_with_the_reason(self):
        none = Availability(ytdlp_enabled=True, telegram_credentials=False,
                            telegram_reason="no Telegram session")
        d = decide(stats(), TELEGRAM_MTPROTO, force=True, availability=none)
        self.assertEqual(d.kind, DecisionKind.SKIP_UNAVAILABLE)
        self.assertIn("no Telegram session", d.detail)

    def test_rss_platform_source_of_youtube_kind_gets_the_ytdlp_rules(self):
        """The rules read only the profile, which comes from the kind, never the platform: a /feeds/videos.xml URL
        stored as platform rss resolves to youtube_channel and gets the yt-dlp floor and switch.
        """
        s = stats(mean_gap=3 * D, tier=CadenceTier.MEDIUM, last_success_at=NOW - 48 * H)
        self.assertEqual(decide(s, YOUTUBE).kind, DecisionKind.SKIP_NOT_DUE)
        self.assertEqual(decide(s, YOUTUBE, availability=YTDLP_OFF).kind,
                         DecisionKind.SKIP_UNAVAILABLE)

    def test_post_limit(self):
        self.assertEqual(decide(stats(max_posts_per_fetch=5), YOUTUBE).post_limit, 15)
        self.assertEqual(decide(stats(), YOUTUBE, requested_limit=3).post_limit, 15)
        self.assertEqual(decide(stats(), RSS, requested_limit=50).post_limit, 50)
        self.assertEqual(decide(stats(max_posts_per_fetch=20), RSS).post_limit, 20)

    def test_next_due_is_last_success_plus_interval_when_not_due(self):
        cases = [
            (stats(last_success_at=NOW - H), RSS, 6 * H),
            (stats(mean_gap=3 * D, tier=CadenceTier.MEDIUM, last_success_at=NOW - 10 * H), RSS, 36 * H),
            (stats(mean_gap=3 * D, tier=CadenceTier.MEDIUM, last_success_at=NOW - 2 * D), YOUTUBE, 168 * H),
            (stats(tier=CadenceTier.UNKNOWN, mean_gap=None, sample_size=1,
                   last_success_at=NOW - 3 * H), RSS, 6 * H),
        ]
        for s, profile, interval in cases:
            with self.subTest(interval=interval):
                d = decide(s, profile)
                self.assertEqual(d.kind, DecisionKind.SKIP_NOT_DUE)
                self.assertEqual(d.interval, interval)
                self.assertEqual(d.next_due_at, s.last_success_at + interval)

    def test_an_hourly_source_fetched_into_a_tick_is_due_at_the_next_tick(self):
        # The tick starts at NOW - 1h, the fetch ends (last_success_at) 5 minutes into it.
        d = decide(stats(override_hours=1.0, last_success_at=NOW - 55 * timedelta(minutes=1)))
        self.assertEqual(d.kind, DecisionKind.FETCH_DUE)
        self.assertEqual(d.next_due_at, NOW + 5 * timedelta(minutes=1))

    def test_due_slack_is_ten_minutes(self):
        d = decide(stats(override_hours=1.0, last_success_at=NOW - 49 * timedelta(minutes=1)))
        self.assertEqual(d.kind, DecisionKind.SKIP_NOT_DUE)

    def test_decision_kind_knows_whether_it_fetches(self):
        fetching = {k for k in DecisionKind if k.fetches}
        self.assertEqual(fetching, {DecisionKind.FETCH_NEW_SOURCE, DecisionKind.FETCH_DUE,
                                    DecisionKind.FETCH_RETRY, DecisionKind.FETCH_FORCED, DecisionKind.FETCH_LINKED})


class CadenceStatsTests(unittest.TestCase):
    SOURCE = {
        "id": "src-1",
        "platform": "rss",
        "handle_or_url": "https://a.example.com/rss",
        "post_count": 42,
        "mean_gap_seconds": 6 * 3600.0,
        "cadence_sample_size": 20,
        "cadence_tier": "fast",
        "fetch_interval_hours_override": 12.0,
        "settings": {"max_posts_per_fetch": 30},
    }

    def test_no_state_row(self):
        s = cadence_stats(self.SOURCE, None)
        self.assertEqual(s.consecutive_failures, 0)
        self.assertIsNone(s.last_success_at)
        self.assertIsNone(s.last_outcome)
        self.assertIsNone(s.next_retry_at)
        self.assertEqual(s.post_count, 42)
        self.assertEqual(s.mean_gap, 6 * H)
        self.assertEqual(s.sample_size, 20)
        self.assertEqual(s.tier, CadenceTier.FAST)
        self.assertEqual(s.override_hours, 12.0)
        self.assertEqual(s.max_posts_per_fetch, 30)

    def test_state_row_fields_are_copied(self):
        row = FetchStateRow(
            source_id="src-1",
            last_attempt_at=NOW - H,
            last_success_at=NOW - 5 * H,
            last_outcome="error",
            last_trigger="scheduler",
            last_fetched_posts=None,
            last_error="boom",
            last_error_at=NOW - H,
            consecutive_failures=3,
            next_retry_at=NOW + 3 * H,
        )
        s = cadence_stats(self.SOURCE, row)
        self.assertEqual(s.last_success_at, NOW - 5 * H)
        self.assertEqual(s.last_outcome, OutcomeStatus.ERROR)
        self.assertEqual(s.consecutive_failures, 3)
        self.assertEqual(s.next_retry_at, NOW + 3 * H)

    def test_missing_cadence_columns_mean_unknown(self):
        bare = {"id": "x", "platform": "rss", "handle_or_url": "u", "settings": {}}
        s = cadence_stats(bare, None)
        self.assertEqual(s.tier, CadenceTier.UNKNOWN)
        self.assertIsNone(s.mean_gap)
        self.assertEqual(s.post_count, 0)
        self.assertEqual(s.max_posts_per_fetch, 20)
        self.assertIsNone(s.override_hours)


class CadenceGapTests(unittest.TestCase):
    """0301: the usual gap is the median of the gaps between the newest distinct publication times."""

    def test_one_old_evergreen_item_moves_no_median(self):
        published = [NOW - i * D for i in range(19)] + [datetime(2016, 8, 22, tzinfo=timezone.utc)]
        self.assertEqual(cadence_gap(published), (D, 20))

    def test_a_daily_publisher_with_an_evergreen_item_is_fetched_daily(self):
        """End to end, the pure half: the gap, its tier and the interval (the mean made this the 21-day cap)."""
        published = [NOW - i * D for i in range(19)] + [datetime(2020, 12, 21, tzinfo=timezone.utc)]
        gap, samples = cadence_gap(published)
        tier = tier_for(gap, samples)
        self.assertEqual(tier, CadenceTier.MEDIUM)
        self.assertEqual(fetch_interval(stats(mean_gap=gap, sample_size=samples, tier=tier), RSS), (D, "tier"))

    def test_shared_timestamps_are_one_sample_not_gaps_of_zero(self):
        published = [NOW] * 8 + [NOW - D] * 8 + [NOW - 2 * D] * 4
        self.assertEqual(cadence_gap(published), (D, 3))

    def test_a_batch_stamped_seconds_apart_is_one_moment(self):
        """Posts stamped when fetched (microseconds to seconds apart) are one sample per batch, never gaps of ~0."""
        batch = [timedelta(microseconds=11 * i, seconds=i) for i in range(10)]
        published = [NOW - day * D + step for day in range(5) for step in batch]
        self.assertEqual(cadence_gap(published), (D, 5))

    def test_a_chain_of_close_times_is_one_moment_and_a_real_minute_apart_is_two(self):
        chain = [NOW + i * timedelta(seconds=50) for i in range(10)]   # each within a minute of the one before
        self.assertEqual(cadence_gap(chain + [NOW - 6 * H, NOW - 12 * H]), (6 * H, 3))
        apart = [NOW, NOW - timedelta(seconds=61), NOW - timedelta(seconds=122)]
        self.assertEqual(cadence_gap(apart), (timedelta(seconds=61), 3))

    def test_one_shared_timestamp_is_no_cadence(self):
        self.assertEqual(cadence_gap([NOW] * 10), (None, 1))
        self.assertEqual(cadence_gap([NOW, NOW - H, None]), (None, 2))

    def test_even_number_of_gaps_takes_the_middle_two(self):
        self.assertEqual(cadence_gap([NOW, NOW - 2 * H, NOW - 5 * H, NOW - 30 * H]), (3 * H, 4))

    def test_only_the_newest_window_counts(self):
        recent = [NOW - i * 3 * H for i in range(20)]
        old = [NOW - 100 * D - i * 50 * D for i in range(30)]
        self.assertEqual(cadence_gap(old + recent), (3 * H, 20))
        self.assertEqual(cadence_gap(recent, window=5), (3 * H, 5))

    def test_naive_times_read_as_utc(self):
        naive = [datetime(2026, 10, 9, 12), datetime(2026, 10, 9, 6)]
        self.assertEqual(cadence_gap(naive + [NOW - 12 * H]), (6 * H, 3))

    def test_a_usual_gap_under_seven_days_is_fetched_at_least_every_84_hours(self):
        """The rule 0301 states instead of a separate recency cap: the interval formula already bounds it."""
        for gap in (H, 6 * H, D, 3 * D, 6 * D, 7 * D):
            with self.subTest(gap=gap):
                interval, _ = fetch_interval(stats(mean_gap=gap, tier=tier_for(gap, 20)), RSS)
                self.assertLessEqual(interval, 84 * H)
        interval, _ = fetch_interval(stats(mean_gap=200 * D, tier=CadenceTier.SLOW), RSS)
        self.assertEqual(interval, TIER_INTERVAL_MAX, "a source that truly posts twice a year keeps the cap")


class TierForTests(unittest.TestCase):
    def test_boundaries(self):
        cases = [
            (timedelta(hours=11, minutes=59), 20, CadenceTier.FAST),
            (12 * H, 20, CadenceTier.MEDIUM),
            (7 * D, 20, CadenceTier.MEDIUM),
            (7 * D + timedelta(seconds=1), 20, CadenceTier.SLOW),
            (H, 2, CadenceTier.UNKNOWN),
            (H, 3, CadenceTier.FAST),
            (None, 20, CadenceTier.UNKNOWN),
        ]
        for gap, n, tier in cases:
            with self.subTest(gap=gap, n=n):
                self.assertEqual(tier_for(gap, n), tier)


class BackoffDelayTests(unittest.TestCase):
    def band(self, n: int) -> tuple[timedelta, timedelta]:
        return backoff_delay(n, rand=lambda: 0.0), backoff_delay(n, rand=lambda: 1.0)

    def test_first_failure_waits_about_an_hour(self):
        self.assertEqual(self.band(1), (timedelta(minutes=51), timedelta(minutes=60)))

    def test_fifth_failure_is_the_16h_band(self):
        self.assertEqual(self.band(5), (16 * H * 0.85, 16 * H))

    def test_sixth_failure_hits_the_24h_cap(self):
        self.assertEqual(self.band(6), (24 * H * 0.85, 24 * H))

    def test_dormant_sources_wait_up_to_a_week(self):
        self.assertEqual(self.band(10), (7 * D * 0.85, 7 * D))

    def test_the_other_servers_trouble_waits_at_most_12h_however_many_failures(self):
        # a 5xx or a timeout is never days; the ladder below the cap is the same (0088)
        trouble = lambda n, r: backoff_delay(n, rand=lambda: r, their_trouble=True)  # noqa: E731
        self.assertEqual((trouble(4, 0.0), trouble(4, 1.0)), self.band(4))
        for n in (5, 6, 10, 11, 500):
            with self.subTest(n=n):
                self.assertEqual((trouble(n, 0.0), trouble(n, 1.0)), (12 * H * 0.85, 12 * H))

    def test_no_failures_no_wait(self):
        self.assertEqual(backoff_delay(0), timedelta(0))
        self.assertEqual(backoff_delay(-1), timedelta(0))

    def test_jitter_only_goes_down(self):
        for n in (1, 6, 12, 500):
            with self.subTest(n=n):
                low, high = self.band(n)
                self.assertLessEqual(low, high)
                self.assertLessEqual(backoff_delay(n), high)


if __name__ == "__main__":
    unittest.main()
