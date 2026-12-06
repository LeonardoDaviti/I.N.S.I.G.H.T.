"""FetchStateRepository against the real database: one transaction per test, rolled back in tearDown, so it is safe
on the live DB; every assertion is scoped to the test's own scratch rows.
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

import psycopg

from insight_core.db.repo_fetch_state import PAGE_READS_IN_HEALTH, FetchStateRepository
from insight_core.ingestion.schedule import (
    CADENCE_WINDOW,
    FAST_BELOW,
    MEDIUM_UP_TO,
    MIN_CADENCE_SAMPLES,
    SAME_MOMENT,
    DecisionKind,
    FetchDecision,
    cadence_gap,
    tier_for,
)
from insight_core.ingestion.types import FetchOutcome, OutcomeStatus, Trigger
from insight_core.tests._db import db_url, insert_scratch_source, requires_db

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
H = timedelta(hours=1)


def no_backoff(_n: int) -> timedelta:
    return timedelta(hours=1)


def outcome(source_id: str, status: OutcomeStatus, *, fetched: int = 0,
            error: str | None = None) -> FetchOutcome:
    return FetchOutcome(source_id=source_id, status=status, fetched=fetched,
                        error=error, duration_s=0.1)


@requires_db
class FetchStateRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = FetchStateRepository()
        self.conn = psycopg.connect(db_url())
        self.cur = self.conn.cursor()
        self.source = insert_scratch_source(self.cur)

    def tearDown(self):
        self.conn.rollback()
        self.cur.close()
        self.conn.close()

    def record(self, status: OutcomeStatus, *, at: datetime = NOW, backoff=no_backoff, **kw):
        return self.repo.record_outcome(self.cur, outcome(self.source, status, **kw),
                                        trigger=Trigger.SCHEDULER, now=at, backoff=backoff)

    def add_posts(self, source_id: str, published: list[datetime]) -> None:
        for i, at in enumerate(published):
            self.cur.execute(
                "INSERT INTO posts (source_id, url, published_at) VALUES (%s, %s, %s)",
                (source_id, f"https://test.invalid/mark-ix/post/{source_id}/{i}", at),
            )

    # record_outcome ----------------------------------------------------------------

    def test_errors_count_up_and_a_success_resets(self):
        self.record(OutcomeStatus.ERROR, error="first")
        row = self.record(OutcomeStatus.ERROR, error="second", at=NOW + H)
        self.assertEqual(row.consecutive_failures, 2)
        self.assertEqual(row.last_error, "second")
        self.assertEqual(row.last_error_at, NOW + H)
        self.assertEqual(row.last_outcome, "error")
        self.assertIsNotNone(row.next_retry_at)
        self.assertIsNone(row.last_success_at)

        row = self.record(OutcomeStatus.EMPTY, at=NOW + 2 * H)
        self.assertEqual(row.consecutive_failures, 0)
        self.assertEqual(row.last_success_at, NOW + 2 * H)
        self.assertIsNone(row.next_retry_at)
        self.assertEqual(row.last_outcome, "empty")
        self.assertEqual(row.last_fetched_posts, 0)

    def test_healthy_records_the_post_count_and_trigger(self):
        row = self.record(OutcomeStatus.HEALTHY, fetched=7)
        self.assertEqual(row.last_fetched_posts, 7)
        self.assertEqual(row.last_trigger, "scheduler")
        self.assertEqual(row.last_attempt_at, NOW)

    def test_retry_deadline_comes_from_the_database_count(self):
        seen: list[int] = []

        def backoff(n: int) -> timedelta:
            seen.append(n)
            return timedelta(hours=n)

        self.record(OutcomeStatus.ERROR, error="x", backoff=backoff)
        row = self.record(OutcomeStatus.ERROR, error="x", backoff=backoff)
        self.assertEqual(seen, [1, 2])
        self.assertEqual(row.next_retry_at, NOW + 2 * H)

    def test_unavailable_leaves_the_counter_alone(self):
        self.record(OutcomeStatus.ERROR, error="boom")
        before = self.record(OutcomeStatus.ERROR, error="boom")
        row = self.record(OutcomeStatus.UNAVAILABLE, error="yt-dlp disabled", at=NOW + H)
        self.assertEqual(row.consecutive_failures, 2)
        self.assertEqual(row.next_retry_at, before.next_retry_at)
        self.assertEqual(row.last_error_at, before.last_error_at)
        self.assertEqual(row.last_outcome, "unavailable")
        self.assertEqual(row.last_error, "yt-dlp disabled")
        self.assertEqual(row.last_attempt_at, NOW + H)

    def test_record_outcomes_writes_several_rows_in_one_call(self):
        other = insert_scratch_source(self.cur)
        rows = self.repo.record_outcomes(
            self.cur,
            [outcome(self.source, OutcomeStatus.ERROR, error="a"),
             outcome(other, OutcomeStatus.HEALTHY, fetched=3),
             outcome(self.source, OutcomeStatus.ERROR, error="b")],
            trigger=Trigger.MANUAL, now=NOW, backoff=lambda n: timedelta(hours=n),
        )
        self.assertEqual(len(rows), 3)
        loaded = self.repo.load(self.cur, [self.source, other])
        self.assertEqual(loaded[self.source].consecutive_failures, 2)
        self.assertEqual(loaded[self.source].next_retry_at, NOW + 2 * H)
        self.assertEqual(loaded[other].last_fetched_posts, 3)
        self.assertEqual(loaded[other].last_trigger, "manual")

    # load / record_decisions ---------------------------------------------------------

    def test_load_returns_only_the_requested_ids(self):
        other = insert_scratch_source(self.cur)
        self.record(OutcomeStatus.HEALTHY, fetched=1)
        self.repo.record_outcome(self.cur, outcome(other, OutcomeStatus.EMPTY),
                                 trigger=Trigger.CLI, now=NOW, backoff=no_backoff)
        loaded = self.repo.load(self.cur, [self.source])
        self.assertEqual(set(loaded), {self.source})
        self.assertEqual(self.repo.load(self.cur, []), {})

    def test_record_decisions_keeps_the_outcome_fields(self):
        self.record(OutcomeStatus.HEALTHY, fetched=4)
        decision = FetchDecision(
            kind=DecisionKind.SKIP_NOT_DUE, fetch=False, post_limit=20, interval=24 * H,
            interval_basis="tier", next_due_at=NOW + 23 * H, next_retry_at=None, detail="x",
        )
        self.repo.record_decisions(self.cur, [(self.source, decision)], NOW + H)
        row = self.repo.load(self.cur, [self.source])[self.source]
        self.assertEqual(row.last_decision_kind, "skip_not_due")
        self.assertEqual(row.last_decision_at, NOW + H)
        self.assertEqual(row.next_due_at, NOW + 23 * H)
        self.assertEqual(row.last_fetched_posts, 4, "a decision must not wipe the outcome")

    # refresh_cadence -------------------------------------------------------------------

    def test_refresh_cadence_uses_the_latest_20_posts(self):
        # 25 posts 6h apart, plus 5 older ones 30 days apart that must fall outside the window.
        latest = [NOW - i * 6 * H for i in range(25)]
        self.add_posts(self.source, latest)
        sparse = insert_scratch_source(self.cur)
        self.add_posts(sparse, [NOW, NOW - 5 * H])

        updated = self.repo.refresh_cadence(self.cur, source_ids=[self.source, sparse])
        self.assertEqual(updated, 2)

        view = {r["id"]: r for r in self.repo.load_schedule_view(self.cur)}
        self.assertAlmostEqual(view[self.source]["mean_gap_seconds"], 6 * 3600, places=3)
        self.assertEqual(view[self.source]["cadence_sample_size"], 20)
        self.assertEqual(view[self.source]["cadence_tier"], "fast")
        self.assertIsNotNone(view[self.source]["cadence_computed_at"])

        self.assertEqual(view[sparse]["cadence_tier"], "unknown")
        self.assertIsNone(view[sparse]["mean_gap_seconds"])
        self.assertEqual(view[sparse]["cadence_sample_size"], 2)

    def test_one_shared_timestamp_is_no_cadence_signal(self):
        """A feed that stamps a whole batch with one time must not look infinitely fast."""
        self.add_posts(self.source, [NOW] * 10)
        self.repo.refresh_cadence(self.cur, source_ids=[self.source])
        row = next(r for r in self.repo.load_schedule_view(self.cur) if r["id"] == self.source)
        self.assertEqual(row["cadence_tier"], "unknown")
        self.assertIsNone(row["mean_gap_seconds"])

    def test_sql_tier_matches_tier_for_at_the_boundaries(self):
        gaps = [
            timedelta(hours=11, minutes=59),
            timedelta(hours=12),
            timedelta(days=7),
            timedelta(days=7, seconds=1),
            timedelta(days=30),
        ]
        sources = {}
        for gap in gaps:
            sid = insert_scratch_source(self.cur)
            self.add_posts(sid, [NOW, NOW - gap, NOW - 2 * gap])
            sources[sid] = gap
        self.repo.refresh_cadence(self.cur, source_ids=list(sources))
        view = {r["id"]: r for r in self.repo.load_schedule_view(self.cur)}
        for sid, gap in sources.items():
            with self.subTest(gap=gap):
                self.assertEqual(view[sid]["cadence_tier"], tier_for(gap, 3).value)

    def gap_of(self, sid: str):
        row = next(r for r in self.repo.load_schedule_view(self.cur) if r["id"] == sid)
        return row["mean_gap_seconds"], row["cadence_sample_size"], row["cadence_tier"]

    def test_one_old_evergreen_item_does_not_make_a_daily_publisher_slow(self):
        """0301: a daily publisher whose newest posts hold one item from years ago keeps its daily gap (the mean over
        the span made it ~250 days and put it at the 21-day cap)."""
        evergreen = datetime(2016, 8, 22, tzinfo=timezone.utc)
        self.add_posts(self.source, [NOW - i * 24 * H for i in range(19)] + [evergreen])
        self.repo.refresh_cadence(self.cur, source_ids=[self.source])
        gap, samples, tier = self.gap_of(self.source)
        self.assertAlmostEqual(gap, 24 * 3600, places=3)
        self.assertEqual((samples, tier), (20, "medium"))

    def test_posts_sharing_one_time_are_one_sample_not_gaps_of_zero(self):
        """0301: ten posts stamped at each of three daily times read as daily, not as a gap of ~0 (polled hourly)."""
        self.add_posts(self.source, [NOW - day * 24 * H for day in range(3) for _ in range(10)])
        self.repo.refresh_cadence(self.cur, source_ids=[self.source])
        gap, samples, tier = self.gap_of(self.source)
        self.assertAlmostEqual(gap, 24 * 3600, places=3)
        self.assertEqual((samples, tier), (3, "medium"))
        from insight_core.db.repo_fetch_state import SAME_MOMENT_SECONDS
        self.assertEqual(SAME_MOMENT_SECONDS, SAME_MOMENT.total_seconds(), "the SQL's literal is the schedule's")

    def test_a_batch_stamped_seconds_apart_is_one_moment(self):
        """0301: posts stamped when fetched, microseconds to seconds apart, are one sample per batch: a source whose
        batches come daily reads as daily, not as a gap of ~2 s (polled hourly)."""
        batch = [timedelta(microseconds=137 * i) + timedelta(seconds=2 * i) for i in range(8)]
        self.add_posts(self.source, [NOW - day * 24 * H + step for day in range(4) for step in batch])
        self.repo.refresh_cadence(self.cur, source_ids=[self.source])
        gap, samples, tier = self.gap_of(self.source)
        self.assertAlmostEqual(gap, 24 * 3600, places=3)
        self.assertEqual((samples, tier), (4, "medium"))

    def test_sql_gap_matches_cadence_gap(self):
        """The refresh's SQL and schedule.cadence_gap are one rule: the same gap and samples on the same posts."""
        old = datetime(2020, 12, 21, tzinfo=timezone.utc)
        cases = {
            "daily + evergreen": [NOW - i * 24 * H for i in range(19)] + [old],
            "even count": [NOW, NOW - 2 * H, NOW - 5 * H, NOW - 30 * H],
            "bursty": [NOW, NOW - H, NOW - 2 * H, NOW - 9 * 24 * H, NOW - 9 * 24 * H - H, NOW - 40 * 24 * H],
            "shared times": [NOW] * 5 + [NOW - 6 * H] * 5 + [NOW - 7 * H],
            "past the window": ([NOW - i * 3 * H for i in range(CADENCE_WINDOW)]
                                + [old - i * 400 * H for i in range(30)]),
            "too few": [NOW, NOW, NOW - H],
            "near-shared": [NOW + timedelta(seconds=i) for i in range(30)] + [NOW - 5 * H, NOW - 9 * H, NOW - 30 * H],
            "at the moment's edge": [NOW, NOW - SAME_MOMENT, NOW - 2 * SAME_MOMENT - timedelta(seconds=1),
                                     NOW - 3 * H, NOW - 7 * H],
        }
        sources = {}
        for name, published in cases.items():
            sid = insert_scratch_source(self.cur)
            self.add_posts(sid, published)
            sources[sid] = name
        self.repo.refresh_cadence(self.cur, source_ids=list(sources))
        for sid, name in sources.items():
            with self.subTest(case=name):
                gap, samples, tier = self.gap_of(sid)
                expected, expected_samples = cadence_gap(cases[name])
                self.assertEqual(samples, expected_samples)
                if expected is None:
                    self.assertIsNone(gap)
                else:
                    self.assertAlmostEqual(gap, expected.total_seconds(), places=3)
                self.assertEqual(tier, tier_for(expected, expected_samples).value)

    def test_migration_0193_is_the_refresh_with_its_defaults(self):
        """0193 recomputes every source once at deploy with a literal copy of the refresh: the same statement."""
        from insight_core.db import repo_fetch_state
        folder = Path(repo_fetch_state.__file__).resolve().parent / "migrations"
        migration = (folder / "0193_cadence_median.sql").read_text()
        literal = repo_fetch_state._REFRESH_CADENCE_SQL.format(post_filter="", source_filter="")
        for name, value in {"window": CADENCE_WINDOW, "min_samples": MIN_CADENCE_SAMPLES,
                            "same_moment": int(SAME_MOMENT.total_seconds()),
                            "fast_below": int(FAST_BELOW.total_seconds()),
                            "medium_up_to": int(MEDIUM_UP_TO.total_seconds())}.items():
            literal = literal.replace(f"%({name})s", str(value))

        def words(sql: str) -> str:
            return " ".join(re.sub(r"--[^\n]*", " ", sql).replace(";", " ").split())
        self.assertEqual(words(migration), words(literal))

    # load_schedule_view ----------------------------------------------------------------

    def test_schedule_view_includes_override_cadence_and_state(self):
        self.cur.execute(
            "UPDATE sources SET fetch_interval_hours_override = 6, cadence_tier = 'medium', "
            "mean_gap_seconds = 86400, cadence_sample_size = 12 WHERE id = %s",
            (self.source,),
        )
        self.record(OutcomeStatus.HEALTHY, fetched=2)
        bare = insert_scratch_source(self.cur)

        view = {r["id"]: r for r in self.repo.load_schedule_view(self.cur)}
        row = view[self.source]
        self.assertEqual(row["fetch_interval_hours_override"], 6)
        self.assertEqual(row["cadence_tier"], "medium")
        self.assertEqual(row["mean_gap_seconds"], 86400)
        self.assertEqual(row["cadence_sample_size"], 12)
        self.assertEqual(row["post_count"], 0)
        self.assertIsNone(row["last_post_at"])
        self.assertIsNotNone(row["created_at"])
        self.assertEqual(row["folders"], [])
        self.assertEqual(row["state"].last_fetched_posts, 2)
        self.assertFalse(row["enabled"])
        self.assertIsNone(view[bare]["state"])

    def test_last_post_is_when_the_newest_post_reached_you(self):
        # a page published long ago but surfaced today (0039) keeps its source from reading as quiet in Tidy up (0046)
        self.cur.execute(
            "INSERT INTO posts (source_id, url, published_at, fetched_at, surfaced_at) VALUES (%s, %s, %s, %s, %s)",
            (self.source, f"https://test.invalid/mark-ix/surfaced/{self.source}", NOW - 400 * 24 * H, NOW, NOW),
        )
        view = {r["id"]: r for r in self.repo.load_schedule_view(self.cur)}
        self.assertEqual(view[self.source]["last_post_at"], NOW)

    def test_schedule_view_carries_the_newest_page_reads(self):
        # metadata.page_read of the newest PAGE_READS_IN_HEALTH page-read posts (0032)
        for i in range(PAGE_READS_IN_HEALTH + 2):
            self.cur.execute(
                "INSERT INTO posts (source_id, url, fetched_at, metadata) VALUES (%s, %s, %s, %s::jsonb)",
                (self.source, f"https://test.invalid/mark-ix/read/{self.source}/{i}", NOW - i * H,
                 json.dumps({"page_read": {"kept_images": i}})),
            )
        self.add_posts(self.source, [NOW])          # a post read from its feed: not counted
        (row,) = self.repo.load_schedule_view(self.cur, source_ids=[self.source])
        self.assertEqual([read["kept_images"] for read in row["page_reads"]], list(range(PAGE_READS_IN_HEALTH)))
        self.assertEqual(self.repo.load_schedule_view(self.cur, source_ids=[insert_scratch_source(self.cur)])[0]["page_reads"], [])

    def test_schedule_view_says_whether_the_newest_paid_post_is_a_teaser(self):
        # paid_preview is metadata.paywalled of the newest only_paid post (0084)
        for i, (audience, paywalled) in enumerate([("everyone", False), ("only_paid", True), ("only_paid", False)]):
            self.cur.execute(
                "INSERT INTO posts (source_id, url, fetched_at, metadata) VALUES (%s, %s, %s, %s::jsonb)",
                (self.source, f"https://test.invalid/mark-ix/paid/{self.source}/{i}", NOW - i * H,
                 json.dumps({"audience": audience, "paywalled": paywalled})),
            )
        (row,) = self.repo.load_schedule_view(self.cur, source_ids=[self.source])
        self.assertIs(row["paid_preview"], True)
        bare = insert_scratch_source(self.cur)
        self.assertIsNone(self.repo.load_schedule_view(self.cur, source_ids=[bare])[0]["paid_preview"])

    def test_schedule_view_can_be_scoped_and_merges_platform_defaults(self):
        other = insert_scratch_source(self.cur)
        view = self.repo.load_schedule_view(self.cur, source_ids=[self.source])
        self.assertEqual([r["id"] for r in view], [self.source])
        self.assertNotIn(other, [r["id"] for r in view])
        # The same merged settings the runner's catalog hands to cadence_stats.
        self.assertIn("max_posts_per_fetch", view[0]["settings"])
        self.assertIn("archive", view[0]["settings"])
        self.assertEqual(self.repo.load_schedule_view(self.cur, source_ids=[]), [])

    def test_schedule_view_counts_the_posts_opened_later_or_kept(self):
        # an open, a reading session, Later, Keep and a part-read post count; read_at alone does not (0046)
        self.add_posts(self.source, [NOW - i * H for i in range(7)])
        self.cur.execute("SELECT id FROM posts WHERE source_id = %s ORDER BY published_at DESC", (self.source,))
        opened, session, later, kept, started, read_only, untouched = [str(r[0]) for r in self.cur.fetchall()]
        for post_id, kind in ((opened, "opened"), (session, "reading_session"), (read_only, "favorited")):
            self.cur.execute("INSERT INTO post_interactions (post_id, interaction_type) VALUES (%s, %s)",
                             (post_id, kind))
        self.cur.execute(
            "INSERT INTO post_reader_state (post_id, read_at, later_at, starred_at, resume_block) VALUES "
            "(%s, NULL, now(), NULL, NULL), (%s, NULL, NULL, now(), NULL), (%s, NULL, NULL, NULL, 3), "
            "(%s, now(), NULL, NULL, NULL)",
            (later, kept, started, read_only),
        )
        (row,) = self.repo.load_schedule_view(self.cur, source_ids=[self.source])
        self.assertEqual(row["opened_posts"], 5, "opened, session, later, kept, started; not read_only or untouched")
        self.assertIsNone(row["tidy_kept_at"])

    def test_keep_source_writes_when_it_was_kept(self):
        self.assertTrue(self.repo.keep_source(self.cur, self.source, NOW))
        (row,) = self.repo.load_schedule_view(self.cur, source_ids=[self.source])
        self.assertEqual(row["tidy_kept_at"], NOW)
        self.assertEqual(row["opened_posts"], 0)
        self.assertFalse(self.repo.keep_source(self.cur, "00000000-0000-4000-8000-000000000000", NOW))

    # set_cadence_override --------------------------------------------------------------

    def test_set_cadence_override_writes_and_clears_the_column(self):
        self.assertTrue(self.repo.set_cadence_override(self.cur, self.source, 12.5))
        (row,) = self.repo.load_schedule_view(self.cur, source_ids=[self.source])
        self.assertEqual(row["fetch_interval_hours_override"], 12.5)

        self.assertTrue(self.repo.set_cadence_override(self.cur, self.source, None))
        (row,) = self.repo.load_schedule_view(self.cur, source_ids=[self.source])
        self.assertIsNone(row["fetch_interval_hours_override"])

        missing = "00000000-0000-4000-8000-000000000000"
        self.assertFalse(self.repo.set_cadence_override(self.cur, missing, 4))


if __name__ == "__main__":
    unittest.main()
