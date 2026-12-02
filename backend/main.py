import json
import logging
import math
import os
import asyncio
import collections
import itertools
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

import anyio
import psycopg
from fastapi import FastAPI, HTTPException, Query, BackgroundTasks, Request, Depends
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from starlette.concurrency import iterate_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from insight_core.db import database
from insight_core.db.repo_reader import FeedCursor, FeedQuery, FeedScope
from insight_core.db.repo_search import MAX_SEARCH_OFFSET, SearchQuery
from insight_core.ingestion import feed_finder, run_ingestion, where_linked
from insight_core.ingestion.http import KindHttp
from insight_core.ingestion.kinds import page_watch
from insight_core.ingestion.kinds import saved as saved_kind
from insight_core.ingestion.kinds.base import KindUnavailable
from insight_core.ingestion.kinds.parsing import web_address
from insight_core.ingestion.ports import JobProgressSink
from insight_core.ingestion.types import FetchRequest, SourceSelector, Trigger
from insight_core.services.archive_jobs import ArchiveJobs
from insight_core.services.archive_jobs import exclusive as exclusive_lane
from insight_core.services.credentials_service import LoginFailed
from insight_core.services.media_proxy_service import MediaFetchFailed, MediaNotAllowed
from insight_core.services.sources_service import subreddit_source
from insight_core.services.operations_service import (
    CADENCE_OVERRIDE_MAX_HOURS,
    CADENCE_OVERRIDE_MIN_HOURS,
    sources_failing,
)
from insight_core.services.registry import services
from insight_core.services import follow_archive
from insight_core.services.stories_service import in_own_process

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def register_stack_dump() -> Optional[Any]:
    """SIGUSR1 writes every thread's stack to <logs>/api-stacks.log (the watchdog sends it before a restart);
    faulthandler writes from C, so it works while Python is stuck. Returns the open file (it must stay open)."""
    import faulthandler
    import signal as signals
    try:
        directory = os.getenv("INSIGHT_LOG_DIR") or "logs"
        os.makedirs(directory, exist_ok=True)
        stacks = open(os.path.join(directory, "api-stacks.log"), "a", encoding="utf-8")
        faulthandler.register(signals.SIGUSR1, file=stacks, all_threads=True, chain=False)
        return stacks
    except (OSError, ValueError, AttributeError):   # no such file system or signal: stderr then
        try:
            faulthandler.register(signals.SIGUSR1, all_threads=True, chain=False)
        except (ValueError, AttributeError):
            pass
        return None


_STACKS_FILE = register_stack_dump()


def fill_search_vectors() -> None:
    """Index the posts not yet indexed (or indexed by an older rule), in the background."""
    try:
        filled = services().reader.fill_search_vectors()
        if filled:
            logger.info("Search: indexed %s posts stored before search or indexed by an older rule", filled)
    except Exception:
        logger.exception("Search: could not index the posts stored before search or indexed by an older rule")
    from insight_core.markx import search as mx_search
    if not mx_search.enabled():
        return
    try:   # Mark X's English layer, for the posts it answered
        filled = services().reader.fill_markx_search()
        if filled:
            logger.info("Search: Mark X's English layer written for %s posts", filled)
    except Exception:
        logger.exception("Search: could not write Mark X's English layer")


def recompute_stories() -> None:
    """Bring stored bodies up to the reader's rules, then ask for the story job (insight-ingestion runs it,
    markx/jobs.py). Run in its own process so the API keeps none of what the catch-up read."""
    try:
        changed = services().posts.catch_up_stored_bodies()
        if changed:
            logger.info("Stored bodies: %s posts brought up to the reader's rules", changed)
    except Exception:
        logger.exception("Stored bodies: could not bring the stored bodies up to the reader's rules")
    from insight_core.markx.jobs import want_stories
    want_stories(services().db_url)


def start_stories() -> None:
    """Ask for the story job (`recompute_stories`), then Mark X's first decisions (nothing when INSIGHT_MARKX is
    off); insight-ingestion runs both."""
    in_own_process(recompute_stories)
    markx_router_module.after_start_stories()


def start_once() -> None:
    """Start-up work when this process is the API's only one (`uvicorn main:app` by hand): close the jobs a restart
    ended, then the search refill and the story job in the background. In the container the supervisor does this
    once (scripts/api_supervisor.py): each of several processes doing it would close the others' running jobs."""
    try:   # no request has started a job yet
        closed = services().operations.close_interrupted_jobs("manual")
        if closed:
            logger.info("Jobs: %s left running by a restart marked interrupted", closed)
    except Exception:
        logger.exception("Jobs: could not close the jobs a restart interrupted")
    threading.Thread(target=fill_search_vectors, name="search-fill", daemon=True).start()
    threading.Thread(target=start_stories, name="stories", daemon=True).start()


def _statements_at_start() -> None:
    from insight_core.services import operations_service
    try:
        with database.connection(services().db_url) as conn, conn.cursor() as cur:
            operations_service.statement_base(cur, "start")
    except Exception:  # noqa: BLE001 - the page says no snapshot; the start goes on
        logger.exception("db-statements: no start snapshot")


@asynccontextmanager
async def lifespan(app: FastAPI):
    services()  # build the services at boot, so a bad configuration fails here
    freeze_start()  # the start's objects out of the GC's reach, so the idle collection is cheap
    if os.getenv("INSIGHT_API_SUPERVISED") != "1":
        start_once()
    await asyncio.to_thread(_statements_at_start)   # db-statements?since=start
    # Mark X's jobs never run here: insight-ingestion runs them (markx/jobs.py).
    yield
    database.close_all()


app = FastAPI(title="INSIGHT API", description="The INSIGHT reader's backend.", lifespan=lifespan)


def _cors_origins() -> list[str]:
    configured = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    if configured:
        return [origin.strip() for origin in configured.split(",") if origin.strip()]

    frontend_public = os.getenv("FRONTEND_PUBLIC_URL", "http://localhost:3000").strip()
    defaults = [
        frontend_public,
        "http://localhost:3000",
        "http://localhost:5173",
    ]

    origins: list[str] = []
    for origin in defaults:
        if origin and origin not in origins:
            origins.append(origin)
    return origins

# A request's statements end after 30 s (database.RequestTimeouts); added first, so it is innermost.
app.add_middleware(database.RequestTimeouts)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# The polled answers (running jobs, unread counts, the overview, source health) as conditional GETs.
from insight_core.routers.conditional import ConditionalGet  # noqa: E402
app.add_middleware(ConditionalGet)
# each route's count and time in this process (db-statements' api_routes)
from insight_core.utils.route_timings import RouteTimings  # noqa: E402
app.add_middleware(RouteTimings)
# The outermost; when the process is idle, the memory its requests freed goes back to the OS.
from insight_core.utils.idle_trim import IdleTrim, freeze_start  # noqa: E402
app.add_middleware(IdleTrim)


# ============= ERRORS =============
# Routes call the services and let errors rise. One handler turns a service error into a
# safe HTTP error {"detail": message}: the service's own message for errors the caller can
# act on (400 for a ValueError, 404 for a not-found LookupError, 400 or 429 for a failed
# Telegram sign-in), and "Could not <what>. Check the backend logs." (500) for anything
# else. That exception is logged, never echoed: driver messages can carry DSNs and SQL.
# A 4xx is logged too, as a warning. A route names its <what> with @error_detail.
#
# A path id (post_id, folder_id, source_id, job_id) that is not a uuid names no row: 404
# before the route runs. A value the database still cannot read is a 400.


DEFAULT_ERROR_WHAT = "complete the request"


def error_detail(what: str):
    def mark(endpoint):
        endpoint.error_what = what
        return endpoint
    return mark


_DATABASE_URL = re.compile(r"postgres(?:ql)?(?:\+\w+)?://\S*", re.IGNORECASE)


def _known_error(exc: Exception) -> Optional[tuple[int, str, Dict[str, str]]]:
    """(status, message, headers) for an error the caller can act on; None for anything else."""
    if isinstance(exc, LoginFailed):
        if exc.retry_after:
            return 429, exc.message, {"Retry-After": str(exc.retry_after)}
        return 400, exc.message, {}
    if isinstance(exc, LookupError) and not isinstance(exc, (KeyError, IndexError)):
        return 404, str(exc), {}
    if isinstance(exc, psycopg.errors.InvalidTextRepresentation):
        return 400, "Invalid value.", {}
    # Bad stored data (a JSON column, a file) is ours to fix, not the caller's: a 500.
    if isinstance(exc, ValueError) and not isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return 400, str(exc), {}
    return None


UUID_PATH_PARAMS = ("post_id", "folder_id", "source_id", "job_id")


def check_path_ids(path_params: Dict[str, Any]) -> None:
    """LookupError (404) when a path id is not a uuid: it names no row."""
    for name in UUID_PATH_PARAMS:
        if name in path_params:
            try:
                uuid.UUID(str(path_params[name]))
            except ValueError:
                raise LookupError("Not found.") from None


def service_error_response(request: Request, exc: Exception, what: str) -> JSONResponse:
    """The one error handler: a service error as a safe {"detail"} answer."""
    known = _known_error(exc)
    if known is None:
        logger.error("%s %s failed", request.method, request.url.path, exc_info=exc)
        status, message, headers = 500, f"Could not {what}. Check the backend logs.", {}
    else:
        status, message, headers = known
        message = _DATABASE_URL.sub("<database url>", message)
        cause = f" ({_DATABASE_URL.sub('<database url>', str(exc))})" if isinstance(exc, psycopg.Error) else ""
        logger.warning("%s %s answered %s: %s%s", request.method, request.url.path, status, message, cause)
    return JSONResponse(status_code=status, content={"detail": message}, headers=headers or None)


class ServiceRoute(APIRoute):
    """Every route answers its errors through service_error_response. HTTPException and
    request validation keep FastAPI's own handlers.

    (A route-level wrapper rather than app.exception_handler(Exception): Starlette runs an
    Exception handler outside the CORS middleware and re-raises after it.)"""

    def get_route_handler(self):
        handle = super().get_route_handler()
        what = getattr(self.endpoint, "error_what", DEFAULT_ERROR_WHAT)

        async def route_handler(request: Request):
            try:
                check_path_ids(request.path_params)
                return await handle(request)
            except (StarletteHTTPException, RequestValidationError):
                raise
            except Exception as exc:
                return service_error_response(request, exc, what)

        return route_handler


app.router.route_class = ServiceRoute

# Request models
class CorpusStatus(BaseModel):
    total_posts: int = 0
    enabled_sources: int = 0
    total_sources: int = 0
    latest_post_at: str | None = None
    oldest_post_at: str | None = None
    latest_fetch_at: str | None = None
    posts_last_24h: int = 0


class FolderStatus(BaseModel):
    id: str
    name: str
    source_count: int = 0
    post_count: int = 0


class JobStatus(BaseModel):
    id: str
    job_type: str
    status: str
    started_at: str | None = None
    finished_at: str | None = None
    message: str | None = None


class SystemStatus(BaseModel):
    success: bool = True
    healthy: bool = True
    generated_at: str
    corpus: CorpusStatus
    scheduler: Dict[str, Any] = {}
    folders: List[FolderStatus] = []
    recent_jobs: List[JobStatus] = []
    source_health_summary: Dict[str, int] = {}
    # what `healthy` is computed from (reasons, warnings, checks), and the biggest tables' sizes
    health: Dict[str, Any] = {}
    table_sizes: List[Dict[str, Any]] = []


class ArchiveRequest(BaseModel):
    resume: bool | None = True
    pageDelaySeconds: int | None = None
    batchSize: int | None = None
    batchCooldownSeconds: int | None = None
    # True: start an archive_source job and answer 202 at once (the source sheet polls
    # the job). False runs the archive inside the request and answers its result.
    background: bool = False
    # back to this date ("2025-11-01"): a Telegram, X or Substack archive stops once its pages pass it
    until: str | None = None


class YouTubeProgressRequest(BaseModel):
    sourceId: str | None = None
    videoUrl: str
    title: str
    durationSeconds: int | None = None
    progressSeconds: int
    notesMarkdown: str | None = None
    completed: bool | None = None


class LiveFetchRequest(BaseModel):
    limit: int | None = None


class CadenceOverrideRequest(BaseModel):
    override_hours: float | None = None   # null clears the override


class IngestionRunRequest(BaseModel):
    force: bool | None = False


class SchedulerConfigRequest(BaseModel):
    intervalHours: float | None = None
    ingestTickMinutes: float | None = None
    collectOriginals: bool | None = None   # Collect originals, default on
    lookupOriginals: bool | None = None    # Look up unlinked originals, default off
    storeClassics: bool | None = None      # Store Classics, default on


class PostReaderSessionRequest(BaseModel):
    durationSeconds: int
    metadata: Dict[str, Any] | None = None
    activeSeconds: int | None = None   # visible, focused, input or a scroll in the last minute
    depth: float | None = None         # 0-1: the farthest the article body was read to


class PostSourceOpenRequest(BaseModel):
    url: str


class SeenItem(BaseModel):
    post: str
    surface: str


class SeenRequest(BaseModel):
    items: List[SeenItem]


class PostFavoriteRequest(BaseModel):
    favorited: bool


class PostPositionRequest(BaseModel):
    """Where a long post was left: the top block in view of `blocks`. block None: finished."""
    block: int | None = None
    blocks: int | None = None


class ReadStateRequest(BaseModel):
    """PUT /api/feed/read: either `ids` (one post or many, read or unread), or a mark-through:
    `through_cursor` and `newest_cursor` in `scope` (read only)."""
    read: bool = True
    ids: List[str] | None = None
    keep_later: bool = False   # a read that is only an open: the post stays in Later
    scope: str = "all"
    through_cursor: str | None = None
    newest_cursor: str | None = None
    all_sources: bool = False   # a topic track's mark-through over every post of its sources
    news: bool = False   # mark read every post of every News row of `scope` (its `mark`'s rows)
    mark: str = "main"


class LaterRequest(BaseModel):
    """PUT /api/feed/later: put posts in Later or take them out."""
    ids: List[str] = []
    later: bool = True


class NewSourceRequest(BaseModel):
    platform: str = "rss"
    handle_or_url: str = ""
    display_name: str | None = None
    fetch_delay_seconds: int | None = None
    priority: int | None = None
    state: str | None = "enabled"
    page_watch: Dict[str, Any] | None = None     # settings.page_watch: follow a page


class FindFeedRequest(BaseModel):
    url: str = ""


class PageWatchPreviewRequest(BaseModel):
    url: str = ""
    prefix: str | None = None


class SavePageRequest(BaseModel):
    url: str = ""
    title: str | None = None     # the page's title as the bookmarklet read it
    after_fetch: bool = False    # the fetch it waited for is done; save now, fetch nothing


class SwitchSourceRequest(BaseModel):
    url: str = ""
    page_watch: Dict[str, Any] | None = None     # follow the page at url instead of a feed


class SourceEnabledRequest(BaseModel):
    enabled: bool


class MainDigestRequest(BaseModel):
    in_main_digest: bool = True


class FolderSourceRequest(BaseModel):
    source_id: str = ""


class PostOpenRequest(BaseModel):
    metadata: Dict[str, Any] | None = None


class DiscoverHideRequest(BaseModel):
    key: str = ""


class ClassicHideRequest(BaseModel):
    url: str = ""



# ============= JOBS =============
# A route that starts runs (a fetch, an archive) takes run_rate first: at most RUN_STARTS_PER_MINUTE
# starts a minute in this process, then 429 with Retry-After. A click a second is far under it; a loop is not.

RUN_STARTS_PER_MINUTE = 30


class RunRate:
    """The last `per_minute` starts' times in this process (a bounded deque: nothing grows)."""

    def __init__(self, per_minute: int = RUN_STARTS_PER_MINUTE, clock=None) -> None:
        self.per_minute = per_minute
        self.clock = clock or time.monotonic
        self.starts = collections.deque(maxlen=per_minute)
        self.lock = threading.Lock()

    def __call__(self) -> None:
        with self.lock:
            now = self.clock()
            if len(self.starts) == self.per_minute and now - self.starts[0] < 60:
                wait = max(1, math.ceil(60 - (now - self.starts[0])))
                raise HTTPException(status_code=429, headers={"Retry-After": str(wait)},
                                    detail=f"Too many runs started in the last minute: try again in {wait} s.")
            self.starts.append(now)


run_rate = RunRate()

# Work that outlives the request runs as a background task with a job_runs row the frontend
# polls. A job row that cannot be written is logged (OperationsService.try_*); an untracked
# manual fetch or archive never starts (503).


async def _run_async_job_background(task_name: str, fn, *args, **kwargs):
    try:
        await fn(*args, **kwargs)
    except Exception:
        logger.exception("Background async job failed: %s", task_name)


def _accepted_job_response(job_id: str, job_type: str, *, message: str | None = None) -> Dict[str, Any]:
    return {
        "success": True,
        "accepted": True,
        "job_id": job_id,
        "job_type": job_type,
        "status": "running",
        "message": message or f"{job_type} started",
    }


async def _run_ingestion_job(request: FetchRequest, *, job_id: str | None = None) -> Dict[str, Any]:
    """run_ingestion with job progress; the job is finished in every case. Returns the report payload."""
    ops = services().operations
    status, message, payload = "failed", "Ingestion run did not finish", {}
    try:
        report = await run_ingestion(request, progress=JobProgressSink(ops, job_id))
        status, message, payload = report.job_status, report.summary_line(), report.to_payload()
        return payload
    except Exception as e:
        logger.exception("Ingestion run failed")
        message = f"Ingestion run failed: {e}"
        payload = {"success": False, "error": str(e), "selector": request.selector.as_dict()}
        return payload
    finally:
        ops.try_finish_job(job_id, status=status, message=message, payload=payload, compact=True)


def _accept_ingestion_run(
    background_tasks: BackgroundTasks,
    request: FetchRequest,
    *,
    message: str,
    source_id: str | None = None,
) -> JSONResponse:
    """Start an ingestion_run job and run it in the background (spec §A.5).

    Async-only: when the job cannot be tracked the run does not happen (503) - a manual
    fetch must never run synchronously inside the request again.
    """
    job_id = services().operations.try_start_job(
        "ingestion_run",
        trigger="manual",
        source_id=source_id,
        message=message,
        payload={"selector": request.selector.as_dict(), "force": request.force, "limit": request.limit},
    )
    if not job_id:
        return JSONResponse(status_code=503, content={"success": False, "error": "job tracking unavailable"})
    background_tasks.add_task(_run_async_job_background, "ingestion_run", _run_ingestion_job, request, job_id=job_id)
    return JSONResponse(
        status_code=202,
        content={"success": True, "accepted": True, "job_id": job_id, "job_type": "ingestion_run",
                 "status": "running", "message": message},
    )


def _archive_jobs() -> ArchiveJobs:
    """The API's archive jobs (trigger "manual"); the scheduler continues the waiting ones."""
    return ArchiveJobs(services().operations, services().source_fetch, trigger="manual")


async def _run_archive(
    source_id: str,
    *,
    resume: bool = True,
    rate_limit_overrides: Dict[str, Any] | None = None,
    job_id: str | None = None,
    linked: bool = False,
    until: str | None = None,
) -> Dict[str, Any]:
    """Archive posts for a single source into the shared posts table (services/archive_jobs.py).

    With job_id (the route already started the job) progress lands on that job; otherwise
    the run starts its own archive_source job. An unavailable kind answers
    {success: false, unavailable: true}; any other failure fails the job and raises. A host that
    limits it leaves the job waiting, and the scheduler continues it (issue 0107).
    """
    return await _archive_jobs().run(source_id, resume=resume, rate_limit_overrides=rate_limit_overrides,
                                     job_id=job_id, linked=linked, until=until)


# Sources with an archive running in this process. With two API processes it is only this one's: the database's
# running job is the truth, and a new archive starts only through operations.start_job_unless_running (one lock).
_archiving_sources: set[str] = set()


async def _run_archive_once(source_id: str, *args, **kwargs):
    try:
        await _run_async_job_background("archive_source", _run_archive, source_id, *args, **kwargs)
    finally:
        _archiving_sources.discard(source_id)


async def _continue_archive_once(source_id: str, job_id: str):
    """Continue a waiting archive now (a Resume by hand while it waits out a host's limit)."""
    try:
        await _run_async_job_background("archive_source", _archive_jobs().continue_job, job_id)
    finally:
        _archiving_sources.discard(source_id)


async def _accept_archive_run(
    background_tasks: BackgroundTasks,
    source_id: str,
    request: "ArchiveRequest",
    rate_limit_overrides: Dict[str, Any],
) -> JSONResponse:
    """Start an archive_source job and run the archive in the background.

    A source that cannot archive (kind unavailable, a feed with nothing older) is 409
    before any job exists; an unknown source is 404; untracked jobs never run (503), like
    a manual fetch.
    """
    try:
        support = services().source_fetch.archive_support(source_id)
    except LookupError as exc:
        return JSONResponse(status_code=404, content={"success": False, "detail": str(exc), "error": str(exc)})
    if not support.get("archivable"):
        reason = support.get("reason") or "This source cannot archive"
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason,
                                                      "unavailable": bool(support.get("unavailable"))})
    latest = services().operations.latest_job_for_source("archive_source", source_id)
    # The scheduler may be the one running it (it continues waiting archives).
    if source_id in _archiving_sources or (latest or {}).get("status") in ("running", "queued"):
        reason = ("This source's archive is queued; it starts when its turn comes" if (latest or {}).get("status") == "queued"
                  else "An archive of this source is already running")
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})
    until, bad = _archive_until(request, support)
    if bad is not None:
        return bad
    resume = bool(request.resume)
    linked_waiting = bool(((latest or {}).get("result") or {}).get("linked"))
    if resume and (latest or {}).get("status") == "waiting" and not linked_waiting:
        # Resume by hand while it waits out a host's limit: the same job continues now.
        _archiving_sources.add(source_id)
        background_tasks.add_task(_continue_archive_once, source_id, latest["id"])
        return JSONResponse(status_code=202, content=_accepted_job_response(latest["id"], "archive_source",
                                                                            message="Archive continues"))
    if (latest or {}).get("status") == "waiting":
        # A new archive replaces the waiting one.
        services().operations.try_finish_job(latest["id"], status="success", message="Replaced by a new archive",
                                             payload={"waiting": False})
    jobs = _archive_jobs()
    lane = jobs.lane(source_id)
    payload = {**jobs.request_payload(resume=resume, rate_limit=rate_limit_overrides, until=until), "lane": lane}
    try:
        if exclusive_lane(lane):
            # Its lane's turn: a Telegram or Nitter archive while another runs is queued, not started.
            job_id, status = await asyncio.to_thread(jobs.queue.add, source_id, lane=lane, trigger="manual",
                                                     queue=False, payload=payload)
        else:
            job_id, status = services().operations.start_job_unless_running(
                "archive_source", trigger="manual", source_id=source_id, message="Archive", payload=payload), "running"
    except Exception:   # logged by the operations service
        logger.exception("Could not start an archive_source job")
        return JSONResponse(status_code=503, content={"success": False, "error": "job tracking unavailable"})
    if not job_id:   # the other API process started one between the check above and here
        reason = "An archive of this source is already running"
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})
    if status == "queued":
        content = _accepted_job_response(job_id, "archive_source",
                                         message="Queued: another archive of its kind is running; it starts after")
        return JSONResponse(status_code=202, content={**content, "status": "queued"})
    _archiving_sources.add(source_id)
    background_tasks.add_task(
        _run_archive_once, source_id, resume=resume, rate_limit_overrides=rate_limit_overrides, job_id=job_id,
        until=until,
    )
    return JSONResponse(status_code=202, content=_accepted_job_response(job_id, "archive_source", message="Archive started"))


def _archive_until(request: "ArchiveRequest", support: Dict[str, Any]) -> tuple:
    """(the archive's horizon as an ISO date, or None; a 400 response when it can't be read, else None)."""
    from insight_core.services.source_fetch_service import until_datetime

    if not request.until:
        return None, None
    horizon = until_datetime(request.until)
    if horizon is None:
        reason = f"Not a date: {request.until}"
        return None, JSONResponse(status_code=400, content={"success": False, "detail": reason, "error": reason})
    # A kind whose pages are not newest first can't stop at a date: it runs to the source's end.
    return (horizon.date().isoformat() if support.get("until") else None), None


def _unavailable(reason: str) -> JSONResponse:
    """409 for an archive request on a kind this process cannot fetch (E7)."""
    return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})


def _export_sources_json() -> None:
    """Write the sources' export, sources.json. A source change still succeeds when this fails: the database is
    the truth."""
    try:
        services().source_config_sync.sync_db_to_json()
    except Exception:
        logger.exception("Could not export sources.json")


@app.get("/")
def root():
    return {"message": "INSIGHT API", "status": "operational"}

# ============= POSTS =============

@app.get("/api/posts/item/{post_id}")
@error_detail("load the post")
def get_post_detail(post_id: str):
    """One post with its source metadata and reader state. 404 for an unknown post."""
    detail = services().post_detail
    post = detail.get_post_by_id(post_id)
    if not post:
        raise LookupError(f"Post {post_id} not found")
    return {"success": True, "post": post, "reader_state": detail.get_post_reader_state(post_id)}


@app.get("/api/posts/item/{post_id}/connected")
@error_detail("load the connected posts")
async def get_post_connected(post_id: str, all: bool = False):
    """Connected (issue 0125): {earlier, later, outside, more}, the author's own links read by rules, no model.
    earlier: the stored posts it links, in the text's order (10); later: the stored posts that link it, oldest
    first (the newest 10); outside: the pages it links that INSIGHT doesn't store (5). Each row: {post_id, url,
    source, source_id, date, title, same_source, reason, reason_kind}; an outside row also {address, host}, its
    link words as title. more: the rows each group leaves out; ?all=true answers every row. 404 for no such post."""
    found = await asyncio.to_thread(services().post_detail.connected, post_id, full=all)
    if found is None:
        raise LookupError(f"Post {post_id} not found")
    return {"success": True, **found}


@app.post("/api/posts/item/{post_id}/opened")
@error_detail("record the post open")
def record_post_open(post_id: str, request: PostOpenRequest | None = None):
    metadata = request.metadata if request else None
    return {"success": True, "event": services().post_detail.record_post_open(post_id, metadata=metadata)}


@app.post("/api/posts/item/{post_id}/reading-session")
@error_detail("record the reading session")
def record_post_reading_session(post_id: str, request: PostReaderSessionRequest):
    event = services().post_detail.record_reading_session(
        post_id,
        duration_seconds=int(request.durationSeconds or 0),
        metadata=request.metadata,
        active_seconds=request.activeSeconds,
        depth=request.depth,
    )
    return {"success": True, "event": event}


@app.post("/api/posts/item/{post_id}/opened-source")
@error_detail("record the original opened")
def record_post_source_open(post_id: str, request: PostSourceOpenRequest):
    """The reader opened the post's original from INSIGHT (one "opened_source" interaction with {url})."""
    return {"success": True, "event": services().post_detail.record_source_open(post_id, request.url)}


# ============= YOUR READING =============

@app.post("/api/reading/seen")
@error_detail("record what was seen")
def record_reading_seen(request: SeenRequest):
    """Rows the reader saw (half on screen for a second) in News, a track page or a feed list, batched by the
    frontend: one post_seen row a post, surface and UTC day, counted."""
    written = services().post_detail.record_seen([(i.post, i.surface) for i in request.items])
    return {"success": True, "written": written}


@app.get("/api/reading/summary")
@error_detail("load your reading")
def get_reading_summary(days: str = "7"):
    """Your reading over the last `days` (7, 30, any 1-3660, or all): the posts opened by day, totals by source,
    track and story, and per source and track the rows seen against those opened."""
    window = None if days == "all" else int(days) if days.isdigit() else -1
    return {"success": True, **services().post_detail.reading_summary(window)}


@app.post("/api/posts/item/{post_id}/favorite")
@error_detail("update the star")
def toggle_post_favorite(post_id: str, request: PostFavoriteRequest):
    return {"success": True, **services().post_detail.toggle_favorite(post_id, bool(request.favorited))}


@app.put("/api/posts/item/{post_id}/position")
@error_detail("save where you stopped")
def save_post_position(post_id: str, request: PostPositionRequest):
    services().post_detail.save_position(post_id, request.block, request.blocks)
    return {"success": True}


# ============= READER =============
# One listing (GET /api/feed), search (GET /api/search) and one read-state route
# (PUT /api/feed/read). A ValueError (a bad scope, cursor, filter, date, query or id) is the 400.

MAX_READ_BATCH = 500


def _require_post_ids(ids: List[str]) -> List[str]:
    if not ids:
        raise ValueError("ids must not be empty")
    if len(ids) > MAX_READ_BATCH:
        raise ValueError(f"at most {MAX_READ_BATCH} ids per request")
    try:
        return [str(uuid.UUID(str(pid))) for pid in ids]
    except ValueError:
        raise ValueError("ids must be post UUIDs") from None


@app.get("/api/feed")
@error_detail("load the feed")
def get_feed(scope: str = "all", filter: str = "all", view: str = "stream",
                   cursor: str | None = None, limit: int = 30, days: int | None = None,
                   date: str | None = None, all_sources: bool = False):
    """Every post list: newest first, keyset-paginated. FeedPage (stream) or FeedGroupsPage
    (by_source). scope: all | source:<uuid> | folder:<uuid>; filter: all | unread | later | starred
    (starred is Keep; later is oldest saved first);
    days: the last N days, or date: one day (YYYY-MM-DD, UTC).
    A track that is a topic (0145, Mark X on) lists only the posts in the track; all_sources=1 lists every post of
    its sources, as a plain folder does."""
    query = FeedQuery.parse(scope=scope, filter=filter, view=view, cursor=cursor, limit=limit,
                            days=days, date=date)
    if all_sources:
        return services().reader.list_posts(query, all_sources=True)
    return services().reader.list_posts(query)


@app.get("/api/search")
@error_detail("search")
def search_posts(q: str, scope: str | None = None, filter: str = "all", days: int | None = None,
                       order: str | None = None, cursor: str | None = None, limit: int = 30):
    """Search every post (issue 0040): title, source name and full text, word forms in English
    and Russian, "phrases", -word; a version word by its parts ("kimi 3.1" finds K3.1, issue 0056).
    scope: none (every post) | all (the Main feed) | source:<uuid> | folder:<uuid>;
    filter: all | later | starred | history (what you opened, last open first, issue 0139) | news (News
    stories, any date) | classics (titles and addresses);
    days: the last N days; order: newest (keyset cursor) | best (offset cursor; Classics: always); none:
    best for 2+ words, newest for one (issue 0139).
    Items carry `snippet`; a story shows once, at its best-matching post, with its `story`
    (not in one source, Later, Kept or History); under News each with `story` and `news`. Classics answer
    {classics, next_cursor}, shaped as GET /api/classics. While Mark X is on (issue 0139) a post also
    matches by Mark X's English layer (its snippet then Mark X's headline, `snippet_from: "markx"`), and
    `entities` holds up to 3 entity cards the words name ([] otherwise)."""
    query = SearchQuery.parse(q=q, scope=scope, filter=filter, days=days, order=order, cursor=cursor,
                              limit=limit)
    return services().reader.search(query)


@app.get("/api/feed/unread-counts")
@error_detail("load unread counts")
def get_feed_unread_counts():
    """{total, by_source, newest_unread, by_folder, later} (ReaderRepository.unread_counts), cached while nothing it
    reads was written."""
    return Response(services().reader.unread_counts(), media_type="application/json")


@app.put("/api/feed/read")
@error_detail("update read state")
def set_read_state(request: ReadStateRequest):
    """Read state, three ways, one answer {success, updated, ids} (ids: the posts changed):
    - {ids, read}: one post or many (at most 500), read or unread; marking read also takes
      them out of Later, unless keep_later (the read is only an open);
    - {scope, through_cursor, newest_cursor}: mark read every unread post in scope from
      newest down to through, bounded by the unread window. The answer's ids undo it;
    - {scope, news: true, mark}: "Mark all News read" (issue 0238): every post of every News row the
      scope lists (each row's lead and lines), read only; Later and where a post was left are kept,
      so the answer's ids undo it exactly."""
    if request.news:
        if request.ids is not None or request.through_cursor is not None or request.newest_cursor is not None:
            raise ValueError("send news or ids or through_cursor, not more than one")
        if not request.read:
            raise ValueError("mark all News read only marks read")
        if request.mark not in ("main", "ix"):
            raise ValueError("mark is main or ix")
        FeedScope.parse(request.scope)
        ids = services().news.post_ids(request.scope, request.mark)
        if not ids:
            return {"success": True, "updated": 0, "ids": []}
        return services().reader.set_read(ids, True, keep_later=True)
    if request.through_cursor is not None or request.newest_cursor is not None:
        if request.ids is not None:
            raise ValueError("send ids or through_cursor, not both")
        if not request.read:
            raise ValueError("mark-through only marks read")
        if not request.through_cursor or not request.newest_cursor:
            raise ValueError("mark-through needs through_cursor and newest_cursor")
        scope = FeedScope.parse(request.scope)
        through = FeedCursor.decode(request.through_cursor)
        newest = FeedCursor.decode(request.newest_cursor)
        if request.all_sources:
            return services().reader.mark_read_through(scope, through, newest, all_sources=True)
        return services().reader.mark_read_through(scope, through, newest)
    if request.ids is None:
        raise ValueError("send ids, or through_cursor and newest_cursor")
    return services().reader.set_read(_require_post_ids(request.ids), bool(request.read),
                                      keep_later=bool(request.keep_later))


@app.put("/api/feed/later")
@error_detail("update Later")
def set_later_state(request: LaterRequest):
    """Read later: {ids, later}, at most 500 ids; one answer {success, updated, ids}.
    Nothing clears Later on a clock; an explicit mark read (PUT /api/feed/read) does."""
    return services().reader.set_later(_require_post_ids(request.ids), bool(request.later))


# An image is served with the headers a stranger's file needs on our origin: no sniffing,
# and an SVG opened on its own can run nothing.
_MEDIA_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
}


@app.get("/api/media")
@error_detail("load the image")
async def get_media(post: str, url: str):
    """One image of one post, fetched now (issue 0006). Not stored: the frontend nginx caches
    it for 24 hours and the browser as long. 404: not an image of this post or not a host we
    fetch from; 502: the origin failed. Failures are cached for 10 minutes."""
    try:
        image = await asyncio.to_thread(services().media_proxy.fetch, post, url)
    except MediaNotAllowed:
        return Response(status_code=404, headers={**_MEDIA_HEADERS, "Cache-Control": "public, max-age=600"})
    except MediaFetchFailed as exc:
        logger.info("Media proxy: %s for post %s", exc, post)
        return Response(status_code=502, headers={**_MEDIA_HEADERS, "Cache-Control": "public, max-age=600"})
    return Response(content=image.body, media_type=image.content_type,
                    headers={**_MEDIA_HEADERS, "Cache-Control": "public, max-age=86400"})


# ============= SOURCES =============
# One route per action. A change also rewrites sources.json, the export of the sources (the
# database is the truth, issue 0071).


@app.get("/api/sources")
@error_detail("load the sources")
def list_sources():
    """Every source with its settings (platform defaults merged), post_count and in_main_digest; the
    archive's history left out (issue 0105: 98.7% of the answer; GET /api/archive/{id}/status has it), and since
    0215 the archive's whole state (settings.archive: 61% of the answer on the server; no page reads it here)."""
    sources = services().sources.list_sources()
    total_posts = sum(int(s.get("post_count") or 0) for s in sources)
    sources = [{**s, "settings": {k: v for k, v in s["settings"].items() if k != "archive"}}
               if isinstance(s.get("settings"), dict) else s for s in sources]
    return {"success": True, "sources": sources, "total": len(sources), "total_posts": total_posts}


OPML_NS = "https://insight.local/opml"
ET.register_namespace("insight", OPML_NS)


def sources_opml(sources: List[Dict[str, Any]], folders: List[Dict[str, Any]],
                 memberships: Dict[str, List[str]]) -> bytes:
    """Every source as an OPML outline: one outline per track, in track order,
    each source under its first track (category names all of them), then the sources in none.
    insight:displayName, insight:pageWatchPrefix ("" when the path is inferred) and
    insight:platform (when not rss) carry what INSIGHT needs to add it back. The built-in
    Saved source (issue 0031) is no subscription and is left out."""
    root = ET.Element("opml", version="2.0")
    ET.SubElement(ET.SubElement(root, "head"), "title").text = "INSIGHT sources"
    body = ET.SubElement(root, "body")
    ordered = sorted(folders, key=lambda f: (f.get("sort_order") or 0, f["name"]))
    names = {f["id"]: f["name"] for f in ordered}
    groups = {f["id"]: ET.SubElement(body, "outline", text=f["name"], title=f["name"]) for f in ordered}
    rank = {f["id"]: i for i, f in enumerate(ordered)}
    outlines = []
    for source in sources:
        if source.get("platform") == saved_kind.PLATFORM:
            continue
        settings = source.get("settings") or {}
        tracks = sorted((fid for fid in memberships.get(source["id"], []) if fid in names), key=rank.get)
        name = str(settings.get("display_name") or "").strip()
        address = source["handle_or_url"]
        attrs = {"type": "rss", "text": name or address, "title": name or address, "xmlUrl": address}
        if tracks:
            attrs["category"] = ",".join(names[fid] for fid in tracks)
        if name:
            attrs[f"{{{OPML_NS}}}displayName"] = name
        if isinstance(settings.get("page_watch"), dict):
            attrs["htmlUrl"] = address
            attrs[f"{{{OPML_NS}}}pageWatchPrefix"] = str(settings["page_watch"].get("prefix") or "")
        if source.get("platform") not in (None, "", "rss"):
            attrs[f"{{{OPML_NS}}}platform"] = source["platform"]
        outlines.append((groups[tracks[0]] if tracks else None, attrs))
    for parent, attrs in outlines:
        if parent is not None:
            ET.SubElement(parent, "outline", attrs)
    for parent, attrs in outlines:
        if parent is None:
            ET.SubElement(body, "outline", attrs)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@app.get("/api/sources/export.opml")
@error_detail("export the sources")
def export_sources_opml():
    """Every source as OPML 2.0, grouped by track, for another reader or an off-site copy."""
    folders_service = services().folders
    sources = services().sources.get_all_sources_with_settings()
    memberships = {s["id"]: folders_service.list_folders_for_source(s["id"]) for s in sources}
    return Response(content=sources_opml(sources, folders_service.list_folders(), memberships),
                    media_type="text/x-opml",
                    headers={"Content-Disposition": 'attachment; filename="insight-sources.opml"'})


@app.post("/api/sources")
@error_detail("add the source")
async def add_source(request: NewSourceRequest):
    """Add one source. 400 when it is already a source or handle_or_url is empty. A source only its kind can read
    (a YouTube channel, an X account) is test-read first (issue 0254, feed_finder.test_read): 400 "Not added: ..."
    when the platform says it is not there, else added with the reason as `warning`."""
    platform = (request.platform or "rss").strip()
    settings = request.model_dump(include={"display_name", "fetch_delay_seconds", "priority"}, exclude_none=True)
    if request.page_watch is not None:
        settings["page_watch"] = request.page_watch
    handle = (request.handle_or_url or "").strip()
    if request.page_watch is None:   # a subreddit in any form is the browser's Reddit source (v10.62)
        platform, handle = subreddit_source(platform, handle)
    check = await feed_finder.test_read(services().source_fetch.kinds,
                                        {"platform": platform, "handle_or_url": handle, "settings": settings}) \
        if handle and request.page_watch is None else None   # a page to follow: its preview read it
    if check is not None and check.gone:
        raise ValueError(f"Not added: {handle} can't be read: {check.reason}")
    created = await asyncio.to_thread(services().sources.add_with_settings, platform, handle,
                                      settings=settings, enabled=(request.state or "enabled") == "enabled")
    recognised = await _recognise_new_source(created["source_id"], platform, created["handle"], settings)
    named = None if str(settings.get("display_name") or "").strip() else await _name_new_source(
        created["source_id"], platform, created["handle"], settings)
    await asyncio.to_thread(_export_sources_json)
    # Following a feed fetches its archive (back to follow_archive's horizon), queued in its turn. Its first read is
    # the jobs process's within a minute (run_scheduler.read_new_sources), never this request's.
    archive = await asyncio.to_thread(follow_archive.queue_on_follow, services(), _archive_jobs, created["source_id"])
    return {"success": True, "source_id": created["source_id"], "platform": platform,
            "handle_or_url": created["handle"], **({"recognised": recognised} if recognised else {}),
            **({"display_name": named} if named else {}), "archive": archive,
            **({"warning": check.reason} if check is not None else {})}


async def _name_new_source(source_id: str, platform: str, handle: str, settings: Dict[str, Any]) -> Optional[str]:
    """Issue 0178: a source added with no name is named by what its feed or page calls itself (one request, the
    feed's start; the home page only when the feed has no name), never over a name set meanwhile. The name, or
    None; never raises."""
    from insight_core.ingestion.source_names import own_name

    try:
        name = await own_name(FEED_FINDER_HTTP, {"platform": platform, "handle_or_url": handle, "settings": settings})
        if name and await asyncio.to_thread(services().sources.name_if_unnamed, source_id, name):
            return name
    except Exception:  # noqa: BLE001 - the source is added; its first fetch or the repair names it
        logger.exception("Could not name %s", handle)
    return None


async def _recognise_new_source(source_id: str, platform: str, handle: str, settings: Dict[str, Any]) -> Optional[str]:
    """Issue 0167: a feed added that is a Substack publication on its own domain is read as one (settings.substack):
    "substack", else None. One request (the feed), and the publication's API only on Substack's sign; never raises."""
    from insight_core.ingestion.kinds import substack

    if platform != "rss" or settings.get("page_watch") is not None:
        return None
    try:
        why = await substack.recognise(FEED_FINDER_HTTP, handle)
        if not why:
            return None
        await asyncio.to_thread(services().sources.merge_source_settings, source_id, {"substack": True})
        logger.info("Added source %s is a Substack publication on its own domain (%s)", handle, why)
        return "substack"
    except Exception:  # noqa: BLE001 - the source is added; it reads as a feed
        logger.exception("Could not tell whether %s is a Substack publication", handle)
        return None


# The Add source dialog's own client (the feed finder, the page-watch preview): a short timeout,
# and its own few threads, so slow sites asked about never take ingestion's.
FEED_FINDER_HTTP = KindHttp(timeout=5, executor=ThreadPoolExecutor(max_workers=8, thread_name_prefix="add-source-http"))


@app.post("/api/sources/find-feed")
@error_detail("look for the feed")
async def find_feed(request: FindFeedRequest):
    """The feeds for any page address (issue 0026): status feed (it is one), found, direct (a
    kind reads the site itself) or none, with feeds [{url, title}]. 400 when url is empty.
    None for a site's home page (issue 0041): homepage true, and pages, the site's own blog or
    news pages the finder read that can be followed instead, each with its page-watch preview
    ({url, prefix, found, sitemap, items}), the most articles first; with none, its menu links
    that read as an article list (issue 0047).
    When your sources linked the site's articles (issue 0060): linked is how many, a home page
    starts at the section most of them are under (start, else null), and every feed and page
    carries holds, how many of them it holds, the most first."""
    address = web_address(request.url, "An address is needed to look for its feed")
    try:
        linked = await asyncio.to_thread(services().stories.linked_articles, address)
    except Exception:  # noqa: BLE001 - no links read: Follow as before
        logger.exception("Find feed: the linked articles of %s could not be read", address)
        linked = []
    try:
        known = await asyncio.to_thread(_known_feeds, address)
    except Exception:  # noqa: BLE001 - no shapes learned: the finder as before
        logger.exception("Find feed: your sources at %s could not be read", address)
        known = []
    return {"success": True, **await where_linked.follow(FEED_FINDER_HTTP, services().source_fetch.kinds, address,
                                                         linked, known)}


def _known_feeds(address: str) -> List[str]:
    """Your sources' addresses at the address's publisher (a blocked page tries their shapes)."""
    from insight_core.utils.addresses import host_of, publication_of

    publication = publication_of(host_of(address))
    if not publication:
        return []
    with database.connection(services().db_url) as conn:
        rows = conn.execute("SELECT handle_or_url FROM sources WHERE handle_or_url ILIKE %s LIMIT 200",
                            (f"%{publication}%",)).fetchall()
    return [row[0] for row in rows if publication_of(host_of(row[0])) == publication]


@app.get("/api/sources/telegram-bridge")
@error_detail("read the Telegram bridge")
def get_telegram_bridge():
    """The Telegram RSS bridge a channel's address is built on (issue 0135): {bridge: "https://host"},
    the first of TELEGRAM_RSS_HOSTS ("https://telegram.local" when unset), or null when it is set empty:
    the Add-source dialog then says so instead of building a dead address."""
    from insight_core.ingestion.kinds.telegram_rss import bridge_origin

    return {"success": True, "bridge": bridge_origin()}


@app.post("/api/sources/page-watch/preview")
@error_detail("preview the page")
async def preview_page_watch(request: PageWatchPreviewRequest):
    """Following a page without a feed (issue 0028): {prefix, found (article URLs discovered),
    sitemap (some came from the sitemap), items [{url, title, published_at}]}, the first 5 read.
    No items: `why` says why (none: no page under the path; script: its pages are built by a script; pages: its
    pages are no articles; failed). `gallery` (0299): the page's own pictures {found, script, items [{url, image,
    caption}]}, offered as a gallery to follow when it has some. 400 when url is empty or the page cannot be read."""
    from insight_core.ingestion import browser as browser_mod
    from insight_core.ingestion.kinds import gallery

    pages, pictures = await asyncio.gather(page_watch.preview(FEED_FINDER_HTTP, request.url, request.prefix),
                                           gallery.preview(FEED_FINDER_HTTP, web_address(request.url, "An address "
                                                           "is needed to follow a page"), browser_mod.configured()))
    return {"success": True, **pages, "gallery": pictures}


@app.get("/api/saved/source")
@error_detail("find the page's source")
async def get_saved_page_source(url: str = Query("", max_length=4000)):
    """Whose page this is (issue 0122): {source: {id, name}} of the followed source whose post page
    the address is (0084 B's rule), else {source: null}. The save page says "Fetch <source>". Read
    only; nothing is fetched."""
    address = web_address(url, "An address is needed")
    return {"success": True, "source": await asyncio.to_thread(services().saved.page_source, address)}


@app.post("/api/saved")
@error_detail("save the page")
async def save_page(request: SavePageRequest, background_tasks: BackgroundTasks):
    """Save any page (issue 0031) as an unread post of the Saved source, created by the first
    save. {status: saved, post_id, title, source_id, source, readable, reason, feed} or, for a page
    already stored, {status: already, post_id, title, source_id, source}. readable false: the page
    could not be read as an article and was saved with its title and address (reason says why, never
    the site's answer). feed: a feed of the site that is not a source yet ({url, title}), or null.
    400 when url is empty or not http(s). A POST from INSIGHT's own save page: a website cannot
    save silently.

    A page of a source you follow (issue 0122): {status: fetching, job_id, source {id, name}, title}
    first, the source's live fetch (an ingestion_run job, as Fetch now; one already running is that
    one; none when the source was tried in the last 15 minutes or is in backoff). Wait for the job,
    then POST again with after_fetch: "already" when the fetch brought the page, else saved as the
    source's post (source {id, name}, metadata.saved_by_owner). Only this click fetches."""
    async def fetch(source_id: str) -> Optional[str]:
        run = FetchRequest(SourceSelector.source(source_id), Trigger.MANUAL, force=True)
        job_id = await asyncio.to_thread(
            services().operations.start_job_unless_running, "ingestion_run", trigger="manual", source_id=source_id,
            message=f"Fetch source {source_id} before saving its page",
            payload={"selector": run.selector.as_dict(), "force": True, "limit": None, "for_save": True})
        if job_id:
            background_tasks.add_task(_run_async_job_background, "ingestion_run", _run_ingestion_job, run, job_id=job_id)
        return job_id

    return await services().saved.save(FEED_FINDER_HTTP, request.url, request.title, fetch=fetch,
                                       after_fetch=request.after_fetch)


NEWS_PAGE, CLASSICS_PAGE = 50, 100   # the first page is the top rows the whole list began with


@app.get("/api/news")
@error_detail("load News")
async def get_news(scope: str = "all", limit: int = Query(NEWS_PAGE, ge=1, le=1000), cursor: str | None = None,
                   mark: str = Query("main", pattern="^(main|ix)$"),
                   order: str | None = Query(None, pattern="^(personal|ranked|coverage)$"),
                   unread: bool = False):
    """News (issue 0051): the stories 2+ of your voices covered whose first post is in the last 30
    days, with a post from the scope's sources (all | folder:<uuid> | source:<uuid>; the score
    counts every source). A FeedPage (no next page): each item is a story's lead with its `story`
    and `news` {part: recent (the last 48 hours) | earlier, first_at, reports, shares, mentions,
    score}, recent first, then by score, then the newest. On one source (issue 0077) also the
    stories its roundups mention, and `news.scope_role`: origin | report | share | mention.
    Issue 0195: `limit` rows a page (50) from `cursor`; `next_cursor` names the next page, null at the end.
    Issue 0205: Mark X's rows are the main News (`mark` "x"), Mark IX's when Mark X has none (`fallback`, `note`);
    `mark=ix` asks for the older News (Mark IX's rows).
    Issue 0208: Mark X's rows are ranked for the reader (significance, coverage) with a "Notable for you" lane first
    (`news.notable`), as the switch says (`order` in the answer); `order=coverage` asks for the old order by score.
    v10.42: `order=personal` (the default) is that order times the reader's interest (`news.personal`: its factor,
    why and what can be taught), `order=ranked` the global order only.
    Issue 0238: each row's `news.unread` (its posts unread), `rows` and `unread_rows` over the scope; `unread=true`
    lists only the rows with an unread post (News's Unread view)."""
    from insight_core.services.news_service import reader_view   # the fields the page reads
    return reader_view(await asyncio.to_thread(services().news.news, scope, limit=limit, cursor=cursor, mark=mark,
                                               order=order, unread=unread))


@app.get("/api/news/since")
@error_detail("load Since you looked")
async def get_news_since(at: str | None = None):
    """Issue 0271, "Since you looked": since the reader's one look (or `at`, an ISO time with its zone): {look, first,
    news {counts {new, changed}, new, changed (each row with `since` {voices, lines})}, tracks [{id, name, since, new,
    also, lines}]}. Read only: opening the view sets the look (POST /api/news/since/look)."""
    from insight_core.services.news_service import reader_view
    when = None
    if at:
        try:
            when = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail="at: an ISO time")
        if when.tzinfo is None:
            raise HTTPException(status_code=400, detail="at: an ISO time with its zone")
    answer = await asyncio.to_thread(services().news.since, when)
    news = answer["news"]
    answer["news"] = {**news, "new": reader_view({"items": news["new"]})["items"],
                      "changed": reader_view({"items": news["changed"]})["items"]}
    return answer


@app.post("/api/news/since/look")
@error_detail("record the look")
def post_news_since_look():
    """The reader opened "Since you looked": {before, now}."""
    return services().news.look()


@app.get("/api/classics")
@error_detail("load Classics")
async def get_classics(scope: str = "all", limit: int = Query(CLASSICS_PAGE, ge=1, le=1000),
                       cursor: str | None = None):
    """Classics (issue 0051): pages 2+ of your voices linked 30+ days apart, a source of the scope
    among them, that you did not hide. Cited again this week first, then most voices, then cited
    longest. {classics: [{url, post_id, title, voices, days, first_at, last_at, cited_again,
    citers [{name, at}], read_at, later_at}]}; on one source also its own pages, each with
    `scope_role`: origin (its own post) | report (it cites it), issue 0077. Nothing is fetched: an outside page is read
    through Save any page (POST /api/saved), on click. Issue 0195: `limit` a page (100) from `cursor`; `next_cursor`
    names the next page, null at the end."""
    return await asyncio.to_thread(services().news.classics, scope, limit=limit, cursor=cursor)


@app.post("/api/classics/hide")
@error_detail("hide the classic")
def hide_classic(request: ClassicHideRequest):
    """Hide a classic ({url}): "I know it" and "not for me" in one; it never comes back."""
    return services().news.hide(request.url)


@app.get("/api/sources/suggested")
@error_detail("load the suggested sources")
async def get_suggested_sources(offset: int = Query(0, ge=0, le=MAX_SEARCH_OFFSET),
                                limit: int = Query(30, ge=1, le=200),
                                q: Optional[str] = Query(None, max_length=300)):
    """Discover (issue 0050): the sites and accounts 3+ of your sources link in article-like
    pages, that you don't follow, one page of them (issue 0080: `offset`, `limit`, the first 30;
    `q`: those whose words match). Each {key, url, voices (the sources linking it), voice_names,
    article_count, link_count, articles [{url, title, linked_by}], classics, origins, opened, score,
    origin_stories [{url, title, voices, stored}], follow_test? {label: feed | page | headlines |
    blocked, at}}, ranked by the stories started there, classics, opens, sources and recency, the
    ones tested followable first, then those that can't be followed as a feed (section: unfollowable),
    then the untested (issue 0109); total, more; archives [{source_id, name, places, origins, since,
    older, origin_stories}]: followed sources whose own pages started stories they don't hold
    (sections of a site you follow too); unnamed [{place, origins}]; references [{key, voices}]: help
    and docs sites your sources link. Opening the first page tests its suggestions and reads its
    untitled articles' titles in the jobs process (issue 0206), at most once in 30 days (services/discover_reads.py).
    built_at: when the answer served was built (issue 0172: built in the background, never on the request but the
    first); refreshing: a newer one is being built."""
    # The last answer built, never made on the request (too slow); the jobs process rebuilds one due again (the job
    # "discover", wanted here); `refreshing` says it is at work.
    return await asyncio.to_thread(services().stories.discover_served, offset=offset, limit=limit, q=q)


@app.post("/api/sources/suggested/hide")
@error_detail("hide the suggestion")
def hide_suggested_source(request: DiscoverHideRequest):
    """Not interested: {key} is never suggested again."""
    return services().stories.hide(request.key)


@app.put("/api/sources/{source_id}/settings")
@error_detail("update the source settings")
def update_source_settings(source_id: str, settings: dict):
    """Body: any of {display_name, fetch_delay_seconds, priority}; posts per fetch is the kind's own."""
    result = services().sources.update_source_settings(source_id, settings)
    return {"success": True, "source_id": source_id, "settings": result.get("settings", {})}


@app.put("/api/sources/{source_id}/enabled")
@error_detail("update the source")
def set_source_enabled(source_id: str, request: SourceEnabledRequest):
    services().sources.update_source_status(source_id, request.enabled)
    _export_sources_json()
    return {"success": True, "source_id": source_id, "enabled": request.enabled}


@app.put("/api/sources/{source_id}/main-digest")
@error_detail("update the main-digest setting")
def set_source_main_digest(source_id: str, request: MainDigestRequest):
    """Include (true) or exclude (false) one source from the "all" feed."""
    result = services().sources.set_in_main_digest(source_id, request.in_main_digest)
    _export_sources_json()
    return {"success": True, **result}


@app.delete("/api/sources/{source_id}")
@error_detail("delete the source")
def delete_source(source_id: str):
    """Delete one source and its posts."""
    if not services().sources.delete_source(source_id):
        raise LookupError(f"Source {source_id} not found")
    _export_sources_json()
    return {"success": True, "deleted": True, "source_id": source_id}


@app.post("/api/sources/{source_id}/switch")
@error_detail("switch the source")
async def switch_source(source_id: str, request: SwitchSourceRequest):
    """Point a source at its replacement (issue 0036): a feed, or with page_watch ({} or
    {prefix}) a page to follow. Its id, name, tracks, read state and posts stay; its failures
    clear; sources.json is rewritten after it. Nothing is re-fetched now. 404 for no such
    source; 400 for a bad address or one already a source."""
    old = await asyncio.to_thread(services().source_config_sync.switch_source, source_id, request.url,
                                  request.page_watch)
    source = await asyncio.to_thread(services().sources.get_source_by_id, source_id) or {}
    return {"success": True, "source_id": source_id, "handle_or_url": source.get("handle_or_url"),
            "previous": old["handle_or_url"]}


@app.post("/api/sources/{source_id}/replacement/dismiss")
@error_detail("dismiss the replacement")
def dismiss_replacement(source_id: str):
    """Hide the source doctor's finding until the next failure streak; the fresh health row.
    404 when the source has no finding."""
    return {"success": True, "row": services().operations.dismiss_replacement(source_id)}


@app.post("/api/sources/{source_id}/silence/stopped")
@error_detail("record that the source stopped")
async def source_stopped(source_id: str):
    """The owner says a silent source stopped (issue 0178): its silence is not shown again until it posts.
    Nothing is switched, switched off or deleted. The fresh health row; 404 for no such source."""
    return {"success": True, "row": await asyncio.to_thread(services().operations.source_stopped, source_id)}


@app.post("/api/sources/{source_id}/tidy/keep")
@error_detail("keep the source")
def keep_source(source_id: str):
    """Keep a source marked quiet or never opened (issue 0046): its marks hide for 90 days
    and come back then only if still true. The fresh health row; 404 for no such source."""
    return {"success": True, "row": services().operations.keep_source(source_id)}


@app.get("/api/sources/{source_id}/folders")
@error_detail("load the source's folders")
def get_source_folders(source_id: str):
    """The folder ids a source belongs to."""
    return {"success": True, "folder_ids": services().folders.list_folders_for_source(source_id)}


# ============= FOLDERS (tracks) =============


@app.get("/api/folders")
@error_detail("load the folders")
def get_folders():
    """Folders with source and post counts."""
    folders = services().folders.list_folders()
    return {"success": True, "folders": folders, "total": len(folders)}


@app.post("/api/folders")
@error_detail("create the folder")
def create_folder(config: dict):
    """Create a folder or track.

    Body: {name, description?, sort_order?, kind?, exclude_from_main_digest?, match_keywords?}
    kind is "folder" (default) or "track".
    """
    name = str(config.get("name") or "").strip()
    if not name:
        raise ValueError("Folder name is required")
    folder = services().folders.create_folder(
        name=name,
        description=config.get("description"),
        sort_order=int(config.get("sort_order", 999)),
        kind=str(config.get("kind") or "folder"),
        exclude_from_main_digest=bool(config.get("exclude_from_main_digest", False)),
        match_keywords=config.get("match_keywords") or [],
    )
    return {"success": True, "folder": folder}


@app.put("/api/folders/{folder_id}")
@error_detail("update the folder")
def update_folder(folder_id: str, fields: dict):
    """Body: any of {name, description, sort_order, kind, exclude_from_main_digest, match_keywords}"""
    return {"success": True, "folder": services().folders.update_folder(folder_id, fields)}


@app.delete("/api/folders/{folder_id}")
@error_detail("delete the folder")
def delete_folder(folder_id: str):
    if not services().folders.delete_folder(folder_id):
        raise LookupError(f"Folder {folder_id} not found")
    return {"success": True, "deleted": True, "folder_id": folder_id}


@app.post("/api/folders/{folder_id}/sources")
@error_detail("add the source to the folder")
def add_folder_source(folder_id: str, request: FolderSourceRequest):
    """Attach a source to a folder. Body: {source_id}"""
    source_id = request.source_id.strip()
    if not source_id:
        raise ValueError("source_id is required")
    added = services().folders.add_source(folder_id, source_id)
    return {"success": True, "added": added, "folder_id": folder_id, "source_id": source_id}


@app.delete("/api/folders/{folder_id}/sources/{source_id}")
@error_detail("remove the source from the folder")
def remove_folder_source(folder_id: str, source_id: str):
    removed = services().folders.remove_source(folder_id, source_id)
    return {"success": True, "removed": removed, "folder_id": folder_id, "source_id": source_id}


@app.put("/api/folders/{folder_id}/main-digest")
@error_detail("update the main-digest setting")
def set_folder_main_digest(folder_id: str, request: MainDigestRequest):
    """Apply the digest switch to every source in a folder/track. Sending false keeps a
    track's sources out of the "all" feed while they are still ingested. The sources hold the
    answer; the track shows what its sources say (issue 0027)."""
    result = services().sources.set_folder_in_main_digest(folder_id, request.in_main_digest)
    _export_sources_json()
    return {"success": True, **result}


@app.post("/api/folders/{folder_id}/ingest", dependencies=[Depends(run_rate)])
def ingest_folder(folder_id: str, background_tasks: BackgroundTasks, body: dict | None = None):
    """Fetch every enabled source in a folder/track now (forced). Body: {limit?: int}.

    Returns 202 with the ingestion_run job; poll /api/operations/jobs/{id} for the run report.
    Politeness comes from the source kinds' profiles and the host floors, not a delay knob.
    """
    limit = (body or {}).get("limit")
    request = FetchRequest(SourceSelector.folder(folder_id), Trigger.MANUAL, force=True, limit=limit)
    return _accept_ingestion_run(background_tasks, request, message=f"Fetch track {folder_id}")


# ============= ARCHIVE =============


@app.get("/api/archive/{source_id}/status")
@error_detail("load the archive status")
def get_archive_status(source_id: str):
    """Persisted archive metadata plus current storage stats, what the source can archive, and
    the newest archive job (a running one the sheet attaches to, or the last result)."""
    svc = services()
    source = svc.sources.get_source_with_settings(source_id)
    post_stats = svc.posts.get_source_post_stats(source_id)
    oldest, latest = post_stats.get("oldest_published_at"), post_stats.get("latest_published_at")
    try:
        support = svc.source_fetch.archive_support(source_id)
    except Exception:
        logger.exception("Archive support check failed for %s", source_id)
        support = None
    try:
        latest_job = svc.operations.latest_job_for_source("archive_source", source_id)
    except Exception:
        logger.exception("Could not read the latest archive job for %s", source_id)
        latest_job = None
    from insight_core.services.source_fetch_service import coverage_of

    return {
        "success": True,
        "source_id": source_id,
        "archive": {
            **source.get("settings", {}).get("archive", {}),
            # A feed's coverage (issue 0143): stored of the site's estimate, its platform, why the rest is not.
            "coverage": coverage_of(source.get("settings", {}).get("archive", {}) or {}, int(post_stats["post_count"])),
            "stored_posts": post_stats["post_count"],
            "oldest_published_at": oldest.isoformat() if oldest else None,
            "latest_published_at": latest.isoformat() if latest else None,
        },
        "source": source,
        "support": support,
        "latest_job": latest_job,
    }

@app.get("/api/archive/{source_id}/linked")
@error_detail("count the linked pages")
async def get_linked_pages(source_id: str):
    """Linked, not stored (issue 0084 B): the source's own pages that stored posts link and no post is,
    whether they can be fetched one by one, how long that takes, and whether the archive holds them."""
    try:
        summary = await asyncio.to_thread(services().source_fetch.linked_summary, source_id)
    except LookupError as exc:
        return JSONResponse(status_code=404, content={"success": False, "detail": str(exc), "error": str(exc)})
    return {"success": True, "source_id": source_id, "linked": summary}


@app.post("/api/archive/{source_id}/linked", dependencies=[Depends(run_rate)])
@error_detail("fetch the linked pages")
async def fetch_linked_pages(source_id: str, background_tasks: BackgroundTasks):
    """Fetch them (issue 0084 B): an archive_source job that reads each linked, not stored page of the
    source once with its own reader (202). One archive job per source at a time; a waiting one is
    continued (it is the same list), anything else running is 409."""
    try:
        summary = await asyncio.to_thread(services().source_fetch.linked_summary, source_id)
    except LookupError as exc:
        return JSONResponse(status_code=404, content={"success": False, "detail": str(exc), "error": str(exc)})
    if not summary["readable"]:
        return _unavailable("This source's pages can't be read one page at a time")
    latest = await asyncio.to_thread(services().operations.latest_job_for_source, "archive_source", source_id)
    if source_id in _archiving_sources or (latest or {}).get("status") == "running":
        reason = "An archive of this source is already running"
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})
    if (latest or {}).get("status") == "waiting" and ((latest or {}).get("result") or {}).get("linked"):
        _archiving_sources.add(source_id)
        background_tasks.add_task(_continue_archive_once, source_id, latest["id"])
        return JSONResponse(status_code=202, content=_accepted_job_response(latest["id"], "archive_source",
                                                                            message="Fetching linked pages continues"))
    if (latest or {}).get("status") == "waiting":
        reason = "This source's archive is waiting for its host; it continues by itself"
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})
    try:   # under the start lock, as an archive (two API processes)
        job_id = await asyncio.to_thread(services().operations.start_job_unless_running, "archive_source",
                                         trigger="manual", source_id=source_id, message="Fetch linked pages",
                                         payload={"linked": True})
    except Exception:   # logged by the operations service
        return JSONResponse(status_code=503, content={"success": False, "error": "job tracking unavailable"})
    if not job_id:   # the other API process started one between the check above and here
        reason = "An archive of this source is already running"
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})
    _archiving_sources.add(source_id)
    background_tasks.add_task(_run_archive_once, source_id, job_id=job_id, linked=True)
    return JSONResponse(status_code=202, content=_accepted_job_response(job_id, "archive_source",
                                                                        message="Fetching linked pages"))


@app.get("/api/archive/catalog")
@error_detail("load the archive catalog")
async def get_archive_catalog():
    """List enabled sources with their persisted archive status; the sources whose last archive a restart
    interrupted and the queued ones (issue 0130: Resume interrupted archives)."""
    catalog = await asyncio.to_thread(services().source_fetch.archive_catalog)
    queue = _archive_jobs().queue
    try:
        interrupted = [row["source_id"] for row in await asyncio.to_thread(queue.interrupted)]
        queued = await asyncio.to_thread(queue.queued)
    except Exception:
        logger.exception("Could not read the archive queue")
        interrupted, queued = [], []
    return {"success": True, "sources": catalog, "total": len(catalog), "interrupted": interrupted, "queued": queued}


@app.post("/api/archive/resume-interrupted", dependencies=[Depends(run_rate)])
@error_detail("resume the interrupted archives")
async def resume_interrupted_archives():
    """Queue every source whose last archive a restart interrupted (issue 0130 B5): each resumes from its
    checkpoint, with its horizon, one per lane at a time (never two Telegram or two Nitter archives at once); the
    ingestion process starts them in turn."""
    queued = await asyncio.to_thread(_archive_jobs().resume_interrupted)
    count = sum(1 for row in queued if row["job_id"])
    return {"success": True, "queued": queued, "count": count}


@app.post("/api/archive/{source_id}/queue", dependencies=[Depends(run_rate)])
@error_detail("queue the archive")
async def queue_archive(source_id: str, request: ArchiveRequest):
    """Queue an archive of the source (issue 0130 C): it runs in its turn, one per lane at a time. 409 when the
    source cannot archive or already has one running, waiting or queued."""
    try:
        support = await asyncio.to_thread(services().source_fetch.archive_support, source_id)
    except LookupError as exc:
        return JSONResponse(status_code=404, content={"success": False, "detail": str(exc), "error": str(exc)})
    if not support.get("archivable"):
        reason = support.get("reason") or "This source cannot archive"
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})
    until, bad = _archive_until(request, support)
    if bad is not None:
        return bad
    await asyncio.to_thread(services().source_fetch.clear_stop, source_id)   # a new archive starts afresh
    rate = {"page_delay_seconds": request.pageDelaySeconds, "batch_size": request.batchSize,
            "batch_cooldown_seconds": request.batchCooldownSeconds}
    job_id, status = await asyncio.to_thread(_archive_jobs().enqueue, source_id, resume=bool(request.resume),
                                             until=until, rate_limit=rate)
    if not job_id:
        reason = f"This source's archive is {status} already"
        return JSONResponse(status_code=409, content={"success": False, "detail": reason, "error": reason})
    content = _accepted_job_response(job_id, "archive_source", message="Queued")
    return JSONResponse(status_code=202, content={**content, "status": "queued"})


@app.post("/api/archive/{source_id}/stop")
@error_detail("stop the archive")
async def stop_archive(source_id: str):
    """Stop the source's running archive after its current page, whichever process runs it: what it
    stored is kept, and its checkpoint says "stopped_by_owner" (never resumed by itself; queue it again to restart).
    202 {stopping: true}."""
    await asyncio.to_thread(services().source_fetch.request_stop, source_id)
    return JSONResponse(status_code=202, content={"success": True, "stopping": True})


@app.post("/api/archive/{source_id}/plan")
@error_detail("plan the archive")
async def plan_archive(source_id: str, request: ArchiveRequest):
    """Measure a source and say where its archive continues from and how much is older."""
    logger.info(f"🧭 Planning archive for source: {source_id}")
    try:
        plan = await services().source_fetch.plan_archive(
            source_id,
            resume=bool(request.resume),
            rate_limit_overrides={
                "page_delay_seconds": request.pageDelaySeconds,
                "batch_size": request.batchSize,
                "batch_cooldown_seconds": request.batchCooldownSeconds,
            },
        )
    except KindUnavailable as e:
        return _unavailable(e.reason)
    return {"success": True, "archive": plan}


@app.post("/api/archive/{source_id}/run", dependencies=[Depends(run_rate)])
@error_detail("run the archive")
async def run_archive(source_id: str, request: ArchiveRequest, background_tasks: BackgroundTasks):
    """Run an archive job for a single source (202 + archive_source job when background)."""
    rate_limit_overrides = {
        "page_delay_seconds": request.pageDelaySeconds,
        "batch_size": request.batchSize,
        "batch_cooldown_seconds": request.batchCooldownSeconds,
    }
    if request.background:
        return await _accept_archive_run(background_tasks, source_id, request, rate_limit_overrides)
    logger.info(f"📦 Running archive for source: {source_id}")
    result = await _run_archive(
        source_id,
        resume=bool(request.resume),
        rate_limit_overrides=rate_limit_overrides,
        until=request.until,
    )
    if result.get("unavailable"):
        return _unavailable(result.get("error"))
    return result


@app.post("/api/sources/{source_id}/fetch-now", dependencies=[Depends(run_rate)])
def fetch_source_now(source_id: str, request: LiveFetchRequest, background_tasks: BackgroundTasks):
    """Fetch one source now (forced, even when disabled). 202 + ingestion_run job."""
    fetch = FetchRequest(SourceSelector.source(source_id), Trigger.MANUAL, force=True, limit=request.limit)
    return _accept_ingestion_run(background_tasks, fetch, message=f"Fetch source {source_id}", source_id=source_id)


@app.get("/api/sources/health")
@error_detail("load source health")
def get_sources_health():
    """SourcesHealthResponse: every source's schedule (decide_fetch preview) + a summary."""
    return services().operations.get_source_health()


@app.get("/api/sources/anatomy")
@error_detail("load the sources' anatomy")
async def get_sources_anatomy():
    """Source anatomy (issue 0054): every source, how it is read and what it gives. {window_days,
    generated_at, rows: [{source_id, display_name (its own name, or null), address, platform,
    enabled, kind (feed | page_watch | site_reader | telegram | x | reddit | youtube | saved),
    full_text (on | off | feed), watch_changes (null: its kind cannot), watched_pages, validators
    (null: its kind fetches unconditionally), status, interval_hours, interval_basis, next_due_at,
    last_attempt_at, last_outcome, last_error, last_error_at, recent and all: {posts, read,
    stories, first, classics, links}}]}, most posts in the window first. Nothing is fetched. Issue 0206: kept at
    most 10 minutes (generated_at says when it was made) while no source was added or removed."""
    return Response(await asyncio.to_thread(services().anatomy.anatomy_page), media_type="application/json")


@app.put("/api/sources/{source_id}/cadence")
@error_detail("set the cadence override")
def set_source_cadence(source_id: str, request: CadenceOverrideRequest):
    """Set (or clear, with null) a source's fetch interval override, in hours [1, 2160].
    404 for an unknown source."""
    hours = request.override_hours
    if hours is not None and not (
        math.isfinite(hours) and CADENCE_OVERRIDE_MIN_HOURS <= hours <= CADENCE_OVERRIDE_MAX_HOURS
    ):
        raise HTTPException(
            status_code=400,
            detail=f"override_hours must be null or between {CADENCE_OVERRIDE_MIN_HOURS:g} "
                   f"and {CADENCE_OVERRIDE_MAX_HOURS:g}",
        )
    return {"success": True, "row": services().operations.set_cadence_override(source_id, hours)}


# ============= CONNECTIONS (credentials, Mark IX §10.1) =============
# Write-only: no route returns a stored value, a ciphertext or a Telegram session, and none
# logs a request body. Request fields are typed Any so a malformed body is rejected by the
# service with a message that never echoes it (a 422 would). Unknown provider or field: 404;
# invalid value: 400; failed sign-in: 400, or 429 with Retry-After.


class CredentialValueRequest(BaseModel):
    value: Any = None


class TelegramLoginStartRequest(BaseModel):
    phone: Any = None


class TelegramLoginCodeRequest(BaseModel):
    code: Any = None


class TelegramLoginPasswordRequest(BaseModel):
    password: Any = None


@app.get("/api/credentials")
@error_detail("load the connections")
def get_credentials():
    """Every connection: per field {set, last4, updated_at, source}, the last test, sign-in stage."""
    return services().credentials.list()


@app.put("/api/credentials/{provider}/{key}")
@error_detail("save the connection")
def put_credential(provider: str, key: str, request: CredentialValueRequest):
    return services().credentials.put(provider, key, request.value)


@app.delete("/api/credentials/{provider}/{key}")
@error_detail("remove the connection")
def delete_credential(provider: str, key: str):
    return services().credentials.delete(provider, key)


@app.post("/api/credentials/{provider}/test")
@error_detail("test the connection")
async def test_credential(provider: str):
    return await services().credentials.test(provider)


@app.post("/api/credentials/telegram/login/start")
@error_detail("start the Telegram sign-in")
async def telegram_login_start(request: TelegramLoginStartRequest):
    """Send the login code to the phone. -> {stage: "code"}"""
    return await services().credentials.login_start(request.phone)


@app.post("/api/credentials/telegram/login/code")
@error_detail("check the Telegram code")
async def telegram_login_code(request: TelegramLoginCodeRequest):
    """-> {stage: "password"} (two-step verification) or {stage: "done", account}"""
    return await services().credentials.login_code(request.code)


@app.post("/api/credentials/telegram/login/password")
@error_detail("check the Telegram password")
async def telegram_login_password(request: TelegramLoginPasswordRequest):
    """-> {stage: "done", account}"""
    return await services().credentials.login_password(request.password)


@app.post("/api/credentials/telegram/login/cancel")
@error_detail("cancel the Telegram sign-in")
def telegram_login_cancel():
    return services().credentials.login_cancel()


# ============= DATA (export everything, issue 0079) =============

@app.get("/api/export")
@error_detail("read the database's size")
def export_info():
    """Before the click: the database's size and the zip's estimated size and time."""
    return services().export.info()


async def _closing(chunks, generator):
    """Stream a sync generator and close it however the response ends: a download the browser
    stops cancels the response, and the export's connection and snapshot must end with it.
    (The cancelled wait lets the piece being read finish first, so the close never races it.)"""
    try:
        async for chunk in iterate_in_threadpool(chunks):
            yield chunk
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(generator.close)


@app.get("/api/export/everything")
@error_detail("start the export")
def export_everything(logins: bool = False, token: Optional[str] = None):
    """The whole database as one zip, streamed as it is written (services/export_service.py).
    The first piece is read here, so a database that can't be read is an error, not a broken file."""
    service = services().export
    name = service.file_name()
    pieces = service.stream(include_logins=logins, token=token, name=name)
    first = next(pieces)
    return StreamingResponse(_closing(itertools.chain([first], pieces), pieces), media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{name}"',
                                      "Cache-Control": "no-store"})


@app.get("/api/export/progress/{token}")
def export_progress(token: str):
    """How far the export started with this token got: bytes written, done, or why it stopped."""
    state = services().export.progress(token)
    if state is None:
        raise LookupError("No export with that token.")
    return state


@app.get("/api/export/sources.json")
@error_detail("export the sources")
def export_sources_json():
    """The sources in the shape sources.json imports (scripts/sync_sources_json.py json-to-db)."""
    return JSONResponse(services().source_config_sync.sources_document(),
                        headers={"Content-Disposition": 'attachment; filename="sources.json"'})


def _ping_database() -> None:
    with database.connection(services().db_url) as conn:
        conn.execute("SELECT 1")


@app.get("/health")
async def health_check():
    """Healthy when the database answers one quick query through the pool (issue 0071); 503
    when it doesn't, so the healthcheck and a monitor see an API that can't read."""
    import time
    try:
        await asyncio.to_thread(_ping_database)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Health check: the database did not answer (%s)", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "unhealthy", "database": False})
    return {"status": "healthy", "database": True, "timestamp": str(time.time())}


@app.post("/api/debug/spin")
async def debug_spin(seconds: float = Query(default=300, ge=1, le=900)):
    """Measuring the watchdog (issue 0117) only, behind INSIGHT_DEBUG_SPIN=on (404 otherwise): busy-loops this API
    process's event loop for `seconds`, so it answers nothing meanwhile (the 5 Nov shape: one thread at 100% CPU)."""
    if os.getenv("INSIGHT_DEBUG_SPIN", "off").strip().lower() != "on":
        raise HTTPException(status_code=404, detail="Not Found")
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass
    return {"spun": seconds}


@app.get("/api/version")
def get_version():
    """The build this image was stamped with (INSIGHT_VERSION, INSIGHT_COMMIT,
    INSIGHT_COMMIT_DATE; issue 0020). Each is null when unset, as in local dev."""
    return {key: os.getenv(f"INSIGHT_{key.upper()}") or None for key in ("version", "commit", "commit_date")}


@app.get("/api/status", response_model=SystemStatus)
@error_detail("build the system status")
def get_status():
    """Unified machine-readable system state: corpus freshness, sources, folders,
    scheduler config, and recent jobs.
    Designed as the single read an agent makes to understand the whole system."""
    svc = services()
    ops = svc.operations
    health_summary = ops.get_source_health()["summary"]
    health = ops.system_health(failing_sources=sources_failing(health_summary))
    return {
        "success": True,
        "healthy": health["healthy"],
        "health": health,
        "table_sizes": ops.table_sizes(),
        "generated_at": datetime.now().isoformat(),
        "corpus": {**ops.get_database_counts(), "total_sources": len(svc.sources.get_all_sources()),
                   **ops.get_corpus_freshness()},
        "scheduler": ops.get_scheduler_config(),
        "folders": [
            {"id": f["id"], "name": f["name"],
             "source_count": f.get("source_count", 0), "post_count": f.get("post_count", 0)}
            for f in svc.folders.list_folders()
        ],
        "recent_jobs": [
            {"id": j["id"], "job_type": j.get("job_type", ""), "status": j.get("status", ""),
             "started_at": j.get("started_at"), "finished_at": j.get("finished_at"),
             "message": j.get("message")}
            for j in ops.list_recent_jobs(20)
        ],
        "source_health_summary": {
            "monitored": sum(health_summary.values()),
            # Failing sources: retrying now or waiting in backoff.
            "errors": sources_failing(health_summary),
        },
    }


# ============= INGESTION ENDPOINTS =============

@app.post("/api/ingestion/run", dependencies=[Depends(run_rate)])
def run_ingestion_cycle(background_tasks: BackgroundTasks, request: IngestionRunRequest | None = None):
    """The manual "Run cycle": every enabled source; due ones only unless force. 202 + job."""
    force = bool(request.force) if request else False
    fetch = FetchRequest(SourceSelector.all(), Trigger.MANUAL, force=force)
    return _accept_ingestion_run(background_tasks, fetch,
                                 message="Forced ingestion cycle" if force else "Ingestion cycle")


@app.get("/api/ingestion/logs")
@error_detail("read the log")
def get_ingestion_logs(
    log: str = Query(default="application"),
    lines: int = Query(default=200, ge=1, le=1000),
):
    """Return recent shared backend/ingestion log lines."""
    return services().system_logs.get_log_tail(log, lines)


@app.get("/api/operations/overview")
@error_detail("load the operations overview")
def get_operations_overview():
    """The Ingestion tab's overview: recent jobs, alerts, source health's worst rows and summary, counts."""
    return services().operations.get_operations_overview()


@app.get("/api/operations/running")
@error_detail("load the running jobs")
def get_running_jobs():
    """What runs now, for the top bar on every page (issue 0195): {success, jobs}, the overview's recent jobs
    without its source health and counts."""
    return services().operations.running()


@app.get("/api/operations/background")
@error_detail("load the background work")
async def get_background_work():
    """What runs on its own (issue 0062): stories, the search index, link reading. Read only."""
    return await asyncio.to_thread(services().operations.background_work)


@app.get("/api/operations/attention")
@error_detail("load what needs attention")
async def get_attention():
    """What needs attention (0280 I; services/attention.py): the answer the jobs process kept after its last scheduled
    run, never computed here. {computed_at, count, items, line}; computed_at null before the first check."""
    from insight_core.services import attention

    kept = await asyncio.to_thread(attention.kept, services().operations.db_url)
    return kept or {"computed_at": None, "count": 0, "items": [], "line": None}


@app.get("/api/operations/db-statements")
@error_detail("load the database's top statements")
async def get_db_statements(since: Optional[str] = Query(default=None, pattern="^(start|snapshot)$"),
                            snapshot: bool = False):
    """Issue 0215: the database's top 20 statements by total time (pg_stat_statements, normalized: no values). Read
    only; {"enabled": false, "reason"} while Postgres runs without the library (DEPLOYMENT.md).
    v10.42: ?since=start|snapshot: since this API process's start or its last ?snapshot=1 (kept in the process, no
    reset); `api_routes`: this process's routes by total time since its start (utils/route_timings.py).
    v10.47: `load_posts`: this process's callers of Mark X's post loader since its start (markx/tasks.load_tally)."""
    from insight_core.markx import tasks as mx_tasks
    from insight_core.utils import route_timings
    out = await asyncio.to_thread(services().operations.top_statements, since=since, snapshot=snapshot)
    return {**out, "api_routes": route_timings.snapshot(), "load_posts": mx_tasks.load_tally(top=20)}


def _metrics_page() -> str:
    from insight_core.services import metrics
    from insight_core.utils import peak
    return metrics.exposition(services().db_url, own=(os.getpid(), peak.own()))


@app.get("/metrics", include_in_schema=False)
async def get_metrics():
    """Issue 0216: Prometheus' scrape (text format, services/metrics.py): each process's own memory and CPU, each job's
    runs, the decision run, the rebuild, the worker's queue, Postgres' statement time, the newest ingestion run. Read
    from the heartbeats and the database only. Outside /api: the frontend's nginx never proxies it, so only the compose
    network and this host reach it (DEPLOYMENT.md, "Monitoring")."""
    from insight_core.services.metrics import CONTENT_TYPE
    body = await asyncio.to_thread(_metrics_page)
    return Response(content=body, media_type=CONTENT_TYPE)


@app.get("/api/operations/jobs/{job_id}")
@error_detail("load the job")
def get_operation_job(job_id: str):
    job = services().operations.get_job(job_id)
    if not job:
        raise LookupError(f"Job {job_id} not found")
    return {"success": True, "job": job}


@app.get("/api/operations/scheduler")
@error_detail("load the scheduler settings")
def get_scheduler_config():
    ops = services().operations
    scheduler = ops.get_scheduler_config()
    try:
        scheduler["state"] = ops.get_scheduler_state()
    except Exception:
        logger.exception("Could not read the scheduler state")
        scheduler["state"] = {}
    scheduler["process"] = ops.scheduler_process()
    return {"success": True, "scheduler": scheduler}


@app.put("/api/operations/scheduler")
@error_detail("save the scheduler settings")
def update_scheduler_config(request: SchedulerConfigRequest):
    logger.info("⏱️ Updating scheduler config")
    payload = {}
    if request.intervalHours is not None:
        payload["interval_hours"] = request.intervalHours
    if request.ingestTickMinutes is not None:
        if request.ingestTickMinutes < 15:
            raise HTTPException(status_code=400, detail="ingestTickMinutes must be at least 15")
        payload["ingest_tick_minutes"] = request.ingestTickMinutes
    if request.collectOriginals is not None:
        payload["collect_originals"] = request.collectOriginals
    if request.lookupOriginals is not None:
        payload["lookup_originals"] = request.lookupOriginals
    if request.storeClassics is not None:
        payload["store_classics"] = request.storeClassics
    return {"success": True, "scheduler": services().operations.update_scheduler_config(payload)}


# ============= YOUTUBE ENDPOINTS =============

@app.get("/api/youtube/progress/{video_id}")
@error_detail("load the watch progress")
def get_youtube_watch_progress(video_id: str):
    return {"success": True, "progress": services().youtube.get_watch_progress(video_id)}


@app.put("/api/youtube/progress/{video_id}")
@error_detail("save the watch progress")
def save_youtube_watch_progress(video_id: str, request: YouTubeProgressRequest):
    progress = services().youtube.save_watch_progress(
        video_id=video_id,
        video_url=request.videoUrl,
        title=request.title,
        duration_seconds=request.durationSeconds,
        progress_seconds=request.progressSeconds,
        source_id=request.sourceId,
        notes_markdown=request.notesMarkdown,
        completed=request.completed,
    )
    return {"success": True, "progress": progress}


# ============= MARK X (the worker API; INSIGHT_MARKX off answers 404) ==============
from insight_core.markx import api as markx_router_module  # noqa: E402
from insight_core.markx.api import router as markx_router  # noqa: E402
app.include_router(markx_router)
from insight_core.routers.voices import router as voices_router  # noqa: E402
app.include_router(voices_router)
from insight_core.routers.source_discoveries import router as source_discoveries_router  # noqa: E402
app.include_router(source_discoveries_router)
from insight_core.routers.discover_main_source import router as discover_main_source_router  # noqa: E402
app.include_router(discover_main_source_router)
from insight_core.routers.browser_sessions import router as browser_sessions_router  # noqa: E402
app.include_router(browser_sessions_router)
from insight_core.routers.official import router as official_router  # noqa: E402
app.include_router(official_router)
from insight_core.routers.data_repairs import router as data_repairs_router  # noqa: E402
app.include_router(data_repairs_router)
