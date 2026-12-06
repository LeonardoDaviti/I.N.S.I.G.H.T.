"""The fetch schedule: one pure answer to "should this source be fetched now?".

Pure: no DB, no clock, no environment reads except in availability_from_env. The runner and the source health API
both build CadenceStats with cadence_stats() and ask decide_fetch(), so they cannot disagree about when a source is due.
"""
from __future__ import annotations

import os
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Iterable, Literal, Mapping

from insight_core.ingestion.kinds.base import PolitenessProfile
from insight_core.ingestion.types import OutcomeStatus
from insight_core.utils.env import env_float

if TYPE_CHECKING:
    from insight_core.db.repo_fetch_state import FetchStateRow


# Backoff ladder: 1h, 2h, 4h, ... 24h, and a 7d cap after DORMANT_AFTER failures in a row. 1h because the scheduler
# ticks hourly.
BACKOFF_BASE = timedelta(minutes=env_float("INSIGHT_BACKOFF_BASE_MINUTES", 60))
BACKOFF_MAX = timedelta(hours=env_float("INSIGHT_BACKOFF_MAX_HOURS", 24))
BACKOFF_DORMANT_AFTER = int(env_float("INSIGHT_BACKOFF_DORMANT_AFTER", 10))
BACKOFF_DORMANT_MAX = timedelta(hours=env_float("INSIGHT_BACKOFF_DORMANT_MAX_HOURS", 168))
# A 5xx or a timeout is the other server's trouble: the same ladder capped at 12h, never dormant.
BACKOFF_SERVER_MAX = timedelta(hours=env_float("INSIGHT_BACKOFF_SERVER_MAX_HOURS", 12))

# A source is fetched at its own pace: at least daily posters every usual gap, slower ones every half gap.
#   interval = clamp(min(gap, max(gap * HALF_GAP_SHARE, HALF_GAP_FROM)), TIER_INTERVAL_MIN, TIER_INTERVAL_MAX)
# where gap is the usual gap (cadence_gap: the median, stored as mean_gap_seconds). A usual gap under 7 days is thus
# fetched at least every 3.5 days (84 h); only a source whose median gap is over 7 days waits longer (0301).
# Probation is 6h: a new source's first fetches learn its cadence.
PROBATION_INTERVAL = timedelta(hours=6)
TIER_INTERVAL_MIN = timedelta(hours=1)     # the ingestion tick (run_scheduler: 60 minutes)
TIER_INTERVAL_MAX = timedelta(days=21)
HALF_GAP_FROM = timedelta(hours=24)        # a source slower than this is fetched every half gap...
HALF_GAP_SHARE = 0.5                       # ...never less often
BACKLOG_GUARD_MIN = timedelta(hours=1)
# A busy feed is polled before its window (mean_gap x the posts it exposes) is a quarter full.
BACKLOG_GUARD_SHARE = 4
# last_success_at is recorded when a fetch ends but ticks are anchored to their start: a source due this soon is
# due now, so a 1h source is due at the next tick, not the one after.
DUE_SLACK = timedelta(minutes=10)

# Tier boundaries. refresh_cadence's SQL CASE (db/repo_fetch_state.py and migration 0019)
# must stay identical to these; a parity test pins them together.
FAST_BELOW = timedelta(hours=12)
MEDIUM_UP_TO = timedelta(days=7)
MIN_CADENCE_SAMPLES = 3
CADENCE_WINDOW = 20      # the newest publication moments the usual gap is read over
# A publication time this close to the one before it is the same moment: a batch stamped when it was fetched (its
# times microseconds or seconds apart) is one sample, never gaps of ~0. Under any real feed's gap between posts.
SAME_MOMENT = timedelta(seconds=60)

DEFAULT_MAX_POSTS_PER_FETCH = 20
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class DecisionKind(str, Enum):
    FETCH_NEW_SOURCE = "fetch_new_source"    # no last_success_at and no posts
    FETCH_DUE = "fetch_due"                  # interval elapsed since last_success_at
    FETCH_RETRY = "fetch_retry"              # in error state and next_retry_at elapsed
    FETCH_FORCED = "fetch_forced"            # request.force
    FETCH_LINKED = "fetch_linked"            # a story links one of its pages not stored
    SKIP_NOT_DUE = "skip_not_due"
    SKIP_BACKOFF = "skip_backoff"
    SKIP_UNAVAILABLE = "skip_unavailable"    # yt-dlp off / no Telegram credentials or session
    SKIP_DISABLED = "skip_disabled"          # only reachable for selector 'all'/'folder' defensive path
    SKIP_HOST_BUSY = "skip_host_busy"        # due, but its host's share of this run is spent (runner only)

    @property
    def fetches(self) -> bool:
        return self.value.startswith("fetch_")


class CadenceTier(str, Enum):
    FAST = "fast"
    MEDIUM = "medium"
    SLOW = "slow"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CadenceStats:
    """Read model for one source: sources cadence columns + source_fetch_state + post count."""

    post_count: int
    mean_gap: timedelta | None
    sample_size: int
    tier: CadenceTier
    override_hours: float | None
    max_posts_per_fetch: int
    last_success_at: datetime | None
    last_outcome: OutcomeStatus | None
    consecutive_failures: int
    next_retry_at: datetime | None
    # a story linked one of its pages not stored at this time; due until a fetch succeeds after it
    linked_wanted_at: datetime | None = None
    linked_url: str | None = None


@dataclass(frozen=True)
class Availability:
    """What this process can fetch at all. Unavailable is never backoff."""

    ytdlp_enabled: bool
    # Telegram API id + hash and a session stored in Connections; an unauthorised session shows only once it opens
    telegram_credentials: bool
    telegram_reason: str | None = None   # why telegram_credentials is False (the skip reason)
    # Reddit's registered app (client id, secret, username) stored in Connections; None: all set
    reddit_reason: str | None = None


IntervalBasis = Literal["override", "tier", "probation", "backlog_guard", "profile_floor", "profile_ceiling"]


@dataclass(frozen=True)
class FetchDecision:
    kind: DecisionKind
    fetch: bool
    post_limit: int
    interval: timedelta              # the cadence interval in force (for display)
    interval_basis: IntervalBasis
    next_due_at: datetime | None     # when it would next be fetched (None if unavailable)
    next_retry_at: datetime | None   # backoff deadline if in error state
    detail: str                      # human text for logs/UI, never parsed


_TRUTHY_OFF = {"0", "false", "no", "off"}


def availability_from_env(
    env: Mapping[str, str] | None = None,
    *,
    credentials: Any = None,
) -> Availability:
    """What this process can fetch. Injected into callers as a callable, so the runner and
    its tests never read env or credentials themselves.

    - INSIGHT_YTDLP_ENABLED (default on)
    - telegram_mtproto: an API id (an int), a hash and the session saved by the browser
      sign-in; telegram_reason names what is missing. Credentials come from `credentials`
      (a CredentialProvider), default the Connections store; never from the environment.
    - reddit_subreddit: the browser service (INSIGHT_BROWSER_URL), else the registered app's credentials;
      reddit_reason says what to add.
    """
    from insight_core.ingestion.browser import configured as browser_configured
    from insight_core.ingestion.kinds.reddit import reddit_credentials
    from insight_core.ingestion.kinds.telegram_session import (
        LOGIN_HINT,
        telegram_credentials,
        telegram_session_string,
    )

    if credentials is None:
        from insight_core.ingestion.credentials import default_credentials

        credentials = default_credentials()
    env = os.environ if env is None else env
    ytdlp = str(env.get("INSIGHT_YTDLP_ENABLED", "1")).strip().lower() not in _TRUTHY_OFF
    _api_id, _api_hash, reason = telegram_credentials(credentials=credentials)
    if reason is None and not telegram_session_string(credentials):
        reason = f"no Telegram session; {LOGIN_HINT}"
    return Availability(
        ytdlp_enabled=ytdlp,
        telegram_credentials=reason is None,
        telegram_reason=reason,
        # the owner's browser session reads Reddit when the browser service is configured (0293): no app needed
        reddit_reason=None if browser_configured(env) else reddit_credentials(credentials)[3],
    )


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _float_or_none(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def cadence_stats(source: Mapping[str, Any], state: "FetchStateRow | None") -> CadenceStats:
    """The ONLY CadenceStats constructor.

    `source` is a source mapping as SourcesRepository returns it (post_count, the cadence
    columns, merged settings). `state` is the source's fetch state row, or None when the
    source has never been decided or fetched.
    """
    settings = source.get("settings") or {}
    gap_seconds = _float_or_none(source.get("mean_gap_seconds"))
    try:
        tier = CadenceTier(source.get("cadence_tier") or "unknown")
    except ValueError:
        tier = CadenceTier.UNKNOWN
    try:
        max_posts = int(settings.get("max_posts_per_fetch") or DEFAULT_MAX_POSTS_PER_FETCH)
    except (TypeError, ValueError):
        max_posts = DEFAULT_MAX_POSTS_PER_FETCH

    last_outcome = None
    if state is not None and state.last_outcome:
        try:
            last_outcome = OutcomeStatus(state.last_outcome)
        except ValueError:
            last_outcome = None

    return CadenceStats(
        post_count=int(source.get("post_count") or 0),
        mean_gap=timedelta(seconds=gap_seconds) if gap_seconds is not None else None,
        sample_size=int(source.get("cadence_sample_size") or 0),
        tier=tier,
        override_hours=_float_or_none(source.get("fetch_interval_hours_override")),
        max_posts_per_fetch=max_posts,
        last_success_at=_aware(state.last_success_at) if state else None,
        last_outcome=last_outcome,
        consecutive_failures=max(0, int(state.consecutive_failures or 0)) if state else 0,
        next_retry_at=_aware(state.next_retry_at) if state else None,
        linked_wanted_at=_aware(getattr(state, "linked_wanted_at", None)) if state else None,
        linked_url=getattr(state, "linked_url", None) if state else None,
    )


def cadence_gap(published: Iterable[datetime | None],
                window: int = CADENCE_WINDOW) -> tuple[timedelta | None, int]:
    """A source's usual gap between posts and the samples it rests on: the MEDIAN of the gaps between its newest
    `window` publication moments (0301). A moment is a distinct publication time; a time within SAME_MOMENT of the
    one before it (the previous distinct time) is the same moment. (None, n) under MIN_CADENCE_SAMPLES moments.

    The median, not the mean over the span: one old evergreen or back-filled item among the newest posts is one long
    gap, which moves no median, and a batch stamped with one time (or a few seconds apart) is one sample, never gaps
    of ~0. The cadence refresh (db/repo_fetch_state.py _REFRESH_CADENCE_SQL) is this rule in SQL; a parity test pins
    them together.
    """
    stamps = sorted({_aware(at) for at in published if at is not None})
    moments = [at for before, at in zip([None, *stamps], stamps) if before is None or at - before > SAME_MOMENT]
    newest = moments[::-1][:max(int(window), 0)]
    if len(newest) < MIN_CADENCE_SAMPLES:
        return None, len(newest)
    steps = sorted((newer - older).total_seconds() for newer, older in zip(newest, newest[1:]))
    middle = len(steps) // 2
    seconds = steps[middle] if len(steps) % 2 else (steps[middle - 1] + steps[middle]) / 2
    return timedelta(seconds=seconds), len(newest)


def tier_for(mean_gap: timedelta | None, sample_size: int) -> CadenceTier:
    if mean_gap is None or sample_size < MIN_CADENCE_SAMPLES:
        return CadenceTier.UNKNOWN
    if mean_gap < FAST_BELOW:
        return CadenceTier.FAST
    if mean_gap <= MEDIUM_UP_TO:
        return CadenceTier.MEDIUM
    return CadenceTier.SLOW


def fetch_interval(stats: CadenceStats, profile: PolitenessProfile) -> tuple[timedelta, IntervalBasis]:
    """How long a successfully fetched source waits before it is due again."""
    if stats.override_hours is not None and stats.override_hours > 0:
        # Manual override wins: no floor, no guard.
        return timedelta(hours=stats.override_hours), "override"

    basis: IntervalBasis
    if stats.tier == CadenceTier.UNKNOWN or stats.mean_gap is None:
        base, basis = PROBATION_INTERVAL, "probation"
    else:
        own = min(stats.mean_gap, max(stats.mean_gap * HALF_GAP_SHARE, HALF_GAP_FROM))
        base = min(max(own, TIER_INTERVAL_MIN), TIER_INTERVAL_MAX)
        basis = "tier"

    # The profile floor applies to probation too: an unknown YouTube channel is still
    # a yt-dlp run, the most expensive fetch there is.
    if profile.cadence_floor > base:
        base, basis = profile.cadence_floor, "profile_floor"

    # A kind's longest wait (0293: a subreddit read through the owner's session, 1-12 h by its own post rate).
    if profile.cadence_ceiling is not None and base > profile.cadence_ceiling:
        base, basis = profile.cadence_ceiling, "profile_ceiling"

    # Backlog guard, applied last and allowed to go below the floor: poll a feed that exposes
    # N items while it is a quarter full, long before it can push out posts we never saw.
    if stats.mean_gap is not None and stats.tier != CadenceTier.UNKNOWN:
        window = stats.mean_gap * max(stats.max_posts_per_fetch, profile.min_posts_per_fetch)
        cap = window / BACKLOG_GUARD_SHARE
        if base > cap:
            base, basis = max(cap, BACKLOG_GUARD_MIN), "backlog_guard"

    return base, basis


def backoff_delay(consecutive_failures: int, *, rand: Callable[[], float] = random.random,
                  their_trouble: bool = False) -> timedelta:
    """min(base * 2^(n-1), cap) * U(0.85, 1.0); the cap is 7d for dormant sources and 12h for the other server's
    trouble. Jitter is applied to the capped delay and only downward, so the cap is a real bound.
    """
    n = int(consecutive_failures or 0)
    if n <= 0:
        return timedelta(0)
    if their_trouble:
        cap = min(BACKOFF_SERVER_MAX, BACKOFF_MAX)
    else:
        cap = BACKOFF_DORMANT_MAX if n >= BACKOFF_DORMANT_AFTER else BACKOFF_MAX
    # Exponent clamped so a counter in the hundreds cannot overflow timedelta.
    raw = BACKOFF_BASE * (2 ** min(n - 1, 30))
    return min(raw, cap) * (0.85 + 0.15 * rand())


def unavailable_reason(profile: PolitenessProfile, availability: Availability) -> str | None:
    if profile.requires == "ytdlp" and not availability.ytdlp_enabled:
        return "yt-dlp disabled (INSIGHT_YTDLP_ENABLED=0)"
    if profile.requires == "telegram_creds" and not availability.telegram_credentials:
        return availability.telegram_reason or "no Telegram credentials or session"
    if profile.requires == "reddit_creds" and availability.reddit_reason:
        return availability.reddit_reason
    return None


def _hours(value: timedelta) -> str:
    return f"{value.total_seconds() / 3600:.1f}h"


def decide_fetch(
    stats: CadenceStats,
    profile: PolitenessProfile,
    now: datetime,
    *,
    force: bool,
    availability: Availability,
    requested_limit: int | None = None,
) -> FetchDecision:
    """Rules, in order: unavailable, never fetches, force, error state, new source, due check (§C.2)."""
    interval, basis = fetch_interval(stats, profile)
    post_limit = max(requested_limit or stats.max_posts_per_fetch, profile.min_posts_per_fetch)
    retry_at = stats.next_retry_at

    def decision(kind: DecisionKind, next_due_at: datetime | None, detail: str) -> FetchDecision:
        return FetchDecision(
            kind=kind,
            fetch=kind.fetches,
            post_limit=post_limit,
            interval=interval,
            interval_basis=basis,
            next_due_at=next_due_at,
            next_retry_at=retry_at,
            detail=detail,
        )

    # 1. Unavailable - even when forced, and never counted as backoff.
    reason = unavailable_reason(profile, availability)
    if reason is not None:
        return decision(DecisionKind.SKIP_UNAVAILABLE, None, f"Unavailable: {reason}")

    # 1b. A kind that never fetches (the Saved pages): nothing is ever due, even forced.
    if not profile.fetches:
        return decision(DecisionKind.SKIP_NOT_DUE, None, "Pages saved by hand; never fetched")

    # 2. Force ignores cadence and backoff.
    if force:
        return decision(DecisionKind.FETCH_FORCED, now, "Forced fetch")

    # 3. Error state: the ladder applies regardless of tier.
    if stats.consecutive_failures > 0 and retry_at is not None:
        if now < retry_at:
            return decision(
                DecisionKind.SKIP_BACKOFF,
                retry_at,
                f"Backoff until {retry_at.isoformat()} ({stats.consecutive_failures} consecutive failures)",
            )
        return decision(
            DecisionKind.FETCH_RETRY,
            retry_at,
            f"Retry after {stats.consecutive_failures} consecutive failures",
        )

    # 4. New source.
    if stats.last_success_at is None and stats.post_count == 0:
        return decision(DecisionKind.FETCH_NEW_SOURCE, now, "New source (0 posts)")

    # 5. Due check, counted from the last successful fetch (empty fetches count), DUE_SLACK early.
    due = (stats.last_success_at or _EPOCH) + interval
    # 4b. A story links one of its pages not stored: due now, until a fetch succeeds after it (the planner,
    # services/originals_service.py, rate-limits the asking).
    if (stats.linked_wanted_at is not None and now < due - DUE_SLACK
            and (stats.last_success_at is None or stats.last_success_at < stats.linked_wanted_at)):
        return decision(DecisionKind.FETCH_LINKED, now, f"A story links its page {stats.linked_url or ''}".rstrip())
    if now >= due - DUE_SLACK:
        if stats.last_success_at is None:
            detail = f"No recorded successful fetch ({stats.post_count} posts, {_hours(interval)} {basis})"
        else:
            detail = (
                f"Due: last success {_hours(now - stats.last_success_at)} ago "
                f"({_hours(interval)} {basis})"
            )
        return decision(DecisionKind.FETCH_DUE, due, detail)
    return decision(
        DecisionKind.SKIP_NOT_DUE,
        due,
        f"Fetched {_hours(now - stats.last_success_at)} ago; next due in {_hours(due - now)} "
        f"({_hours(interval)} {basis})",
    )
