"""Test adapters for the source-kind seam: FakeHttp answers from a dict and records every request; RecordingSleeper
records the politeness delays a kind asked for instead of waiting them out; FakeKind is a scripted SourceKind;
FakeBrowser is the browser service's client (ingestion/browser.py) answering from scripts, recording every call.
"""
from __future__ import annotations

import inspect
from typing import Any, Callable, Mapping

from insight_core.ingestion.browser import BrowserClient
from insight_core.ingestion.http import Conditional, KindHttp, Validators
from insight_core.ingestion.kinds.base import (
    ArchivePage,
    BaseKind,
    Inspection,
    KindSession,
    KindUnavailable,
    NullKindSession,
    PolitenessProfile,
)


class RecordingKindSession:
    """A KindSession that records open/close; open_raises makes open() fail."""

    def __init__(self, open_raises: BaseException | None = None) -> None:
        self.open_raises = open_raises
        self.events: list[str] = []

    async def open(self) -> None:
        self.events.append("open")
        if self.open_raises is not None:
            raise self.open_raises

    async def close(self) -> None:
        self.events.append("close")


class RecordingSleeper:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


# str | (str, headers) | Exception | dict (JSON) | Conditional (get_conditional's answer as is)
# | callable(url) -> one of these (or awaits one)
Response = Any


class FakeHttp(KindHttp):
    """KindHttp answering from {url: response}. Unknown URLs fail like a 404."""

    def __init__(
        self,
        responses: Mapping[str, Response] | Callable[[str], Response] | None = None,
        *,
        sleep: RecordingSleeper | None = None,
        redirects: Mapping[str, str] | None = None,
    ) -> None:
        self.sleeper = sleep or RecordingSleeper()
        super().__init__(sleep=self.sleeper, timeout=1, user_agent="test-agent")
        self.responses = responses if responses is not None else {}
        self.requests: list[str] = []
        self.request_headers: list[tuple[str, dict[str, str]]] = []
        self.user_agents: list[tuple[str, str | None]] = []   # get_text's (url, user_agent)
        self.posts: list[tuple[str, dict]] = []
        self.redirects = dict(redirects or {})   # url -> the final URL get_start reports
        self.byte_caps: dict[str, int] = {}      # url -> the max_bytes get_start was asked for
        self.validators_sent: list[tuple[str, Validators | None]] = []   # get_conditional's

    def _answer(self, url: str) -> Response:
        if callable(self.responses):
            answer = self.responses(url)
        elif url in self.responses:
            answer = self.responses[url]
        else:
            raise ValueError(f"HTTP 404 while fetching {url}: (FakeHttp has no response)")
        if callable(answer):
            answer = answer(url)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def get_text(
        self, url: str, *, user_agent: str | None = None, headers: dict[str, str] | None = None
    ) -> tuple[str, dict[str, str]]:
        self.requests.append(url)
        self.request_headers.append((url, dict(headers or {})))
        self.user_agents.append((url, user_agent))
        answer = self._answer(url)
        if isinstance(answer, tuple):
            return answer
        return str(answer), {}

    async def get_start(self, url: str, max_bytes: int) -> tuple[bytes, str]:
        self.requests.append(url)
        self.byte_caps[url] = max_bytes
        answer = self._answer(url)
        if inspect.isawaitable(answer):
            answer = await answer
        body = answer[0] if isinstance(answer, tuple) else answer
        return str(body).encode("utf-8")[:max_bytes], self.redirects.get(url, url)

    async def get_conditional(self, url: str, validators: Validators | None = None, *,
                              max_bytes: int | None = None) -> Conditional:
        """A Conditional answer as is; anything else a 200, its headers giving the validators."""
        self.requests.append(url)
        self.validators_sent.append((url, validators))
        if max_bytes is not None:
            self.byte_caps[url] = max_bytes
        answer = self._answer(url)
        if inspect.isawaitable(answer):
            answer = await answer
        if isinstance(answer, Conditional):
            return answer
        body, headers = answer if isinstance(answer, tuple) else (answer, {})
        headers = {key.lower(): value for key, value in headers.items()}
        data = str(body).encode("utf-8")
        return Conditional(data[:max_bytes] if max_bytes is not None else data, self.redirects.get(url, url),
                           headers, Validators.of(headers))

    def headers_for(self, url: str) -> dict[str, str]:
        """The extra headers of the last GET of url."""
        return next((h for u, h in reversed(self.request_headers) if u == url), {})

    async def post_json(
        self,
        url: str,
        payload: dict,
        *,
        user_agent: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict:
        self.requests.append(url)
        self.posts.append((url, payload))
        answer = self._answer(url)
        return answer(payload) if callable(answer) else answer

    async def post_form(
        self,
        url: str,
        fields: dict,
        *,
        user_agent: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict:
        """As post_json; the headers and the User-Agent are kept in request_headers."""
        self.requests.append(url)
        self.posts.append((url, dict(fields)))
        self.request_headers.append((url, {**(extra_headers or {}), "User-Agent": user_agent or ""}))
        answer = self._answer(url)
        return answer(fields) if callable(answer) else answer


class FakeKind(BaseKind):
    """A scripted SourceKind: returns posts, raises, or raises KindUnavailable."""

    def __init__(
        self,
        name: str = "fake",
        profile: PolitenessProfile | None = None,
        behaviour: Callable[[Mapping[str, Any], int], list[dict]] | None = None,
        *,
        matches: Callable[[Mapping[str, Any]], bool] | None = None,
        inspection: Inspection | None = None,
        pages: list[ArchivePage] | None = None,
        session: KindSession | None = None,
    ) -> None:
        self.name = name
        self.profile = profile or PolitenessProfile(concurrency_pool="host-lock")
        self._behaviour = behaviour or (lambda _source, _limit: [])
        self._matches = matches or (lambda _source: True)
        self._inspection = inspection or Inspection(None, None, None, {})
        self._pages = list(pages or [])
        self._session = session
        self.events: list[str] = []      # "fetch" / "inspect" / "page", interleaved with session events
        self.fetch_calls: list[tuple[str, int]] = []
        self.resumable_calls: list[Any] = []
        self.estimate_calls: list[tuple[int, int | None]] = []

    def matches(self, source: Mapping[str, Any]) -> bool:
        return self._matches(source)

    def session(self) -> KindSession:
        return self._session if self._session is not None else NullKindSession()

    def _event(self, name: str) -> None:
        self.events.append(name)
        if isinstance(self._session, RecordingKindSession):
            self._session.events.append(name)

    async def fetch_latest(self, source: Mapping[str, Any], limit: int) -> list[dict]:
        self.fetch_calls.append((str(source.get("handle_or_url")), limit))
        self._event("fetch")
        return self._behaviour(source, limit)

    async def inspect(self, source: Mapping[str, Any]) -> Inspection:
        self._event("inspect")
        return self._inspection

    async def archive_pages(self, source, target, checkpoint, rate):
        for page in self._pages:
            self._event("page")
            yield page

    def checkpoint_resumable(self, checkpoint: Any) -> bool:
        self.resumable_calls.append(checkpoint)
        return isinstance(checkpoint, dict) and checkpoint.get("mode") == "fake"

    def estimate_pages(self, remaining: int, page_size: int | None) -> int:
        self.estimate_calls.append((remaining, page_size))
        return super().estimate_pages(remaining, page_size)


def unavailable(reason: str) -> Callable[[Mapping[str, Any], int], list[dict]]:
    def raise_unavailable(_source, _limit):
        raise KindUnavailable(reason)

    return raise_unavailable


class FakeBrowser(BrowserClient):
    """The browser service's client with no service: renders answer from {url: html | answer dict | Exception}
    (an answer dict is the service's own: {"state": "challenged"}, {"state": "limited", "until", "reason"}...), the
    session calls from a list of answers each (the last one repeats). Every call is recorded in `calls`; the
    public-address rule is BrowserClient's own (a guard resolving through `resolve`, default every host public)."""

    def __init__(self, renders: Mapping[str, Any] | None = None, *, statuses: list | None = None,
                 listings: list | None = None, logins: list | None = None, resolve=None, clock=None) -> None:
        from insight_core.ingestion.http import AddressGuard

        super().__init__("http://browser.test:8790", http=FakeHttp(),
                         guard=AddressGuard(bridges=[], resolve=resolve or (lambda host, port: ["93.184.216.34"])),
                         **({"clock": clock} if clock else {}))
        self.renders = dict(renders or {})
        self.statuses = list(statuses or [])
        self.listings = list(listings or [])
        self.logins = list(logins or [])
        self.calls: list[tuple] = []

    @staticmethod
    def _next(answers: list) -> dict:
        if not answers:
            raise AssertionError("FakeBrowser: no answer scripted")
        answer = answers[0] if len(answers) == 1 else answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer(answers) if callable(answer) else answer

    async def render(self, url: str) -> dict:
        self.check(url)
        self.calls.append(("render", url))
        answer = self.renders.get(url)
        if answer is None:
            return {"state": "ok", "status": 404, "html": "", "final_url": url, "requests": 1, "actions": 1}
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, str):
            return {"state": "ok", "status": 200, "html": answer, "final_url": url, "challenged": False,
                    "requests": 3, "actions": 1}
        return {"status": 200, "html": "", "final_url": url, "requests": 1, "actions": 1, **answer}

    @property
    def rendered(self) -> list[str]:
        return [call[1] for call in self.calls if call[0] == "render"]

    async def session_status(self, site: str) -> dict:
        self.calls.append(("status", site))
        return self._next(self.statuses)

    async def listing(self, site: str, url: str, known_ids, max_scrolls: int) -> dict:
        self.check(url)
        self.calls.append(("listing", site, url, list(known_ids), max_scrolls))
        return self._next(self.listings)

    async def login_open(self, site: str, address: str) -> dict:
        self.check(address)
        self.calls.append(("login_open", site, address))
        return self._next(self.logins)

    # the settings page's calls (slice 3): `scripted` {name: answer}, default {"state": "ok"}
    def _scripted(self, name: str, *args) -> dict:
        self.calls.append((name, *args))
        answer = getattr(self, "scripted", {}).get(name, {"state": "ok"})
        if isinstance(answer, BaseException):
            raise answer
        return answer(*args) if callable(answer) else answer

    async def login_start(self, site: str) -> dict:
        return self._scripted("login_start", site)

    async def login_end(self, site: str) -> dict:
        return self._scripted("login_end", site)

    async def logout(self, site: str) -> dict:
        return self._scripted("logout", site)

    async def pace(self, settings=None) -> dict:
        if settings:
            self.pace_set = dict(settings)
        return self._scripted("pace", dict(settings or {})) if settings else {
            "state": "ok", **getattr(self, "pace_set", {"gap_min": 3.0, "gap_max": 5.0, "budget": 300})}

    async def stats(self) -> dict:
        return self._scripted("stats")

    async def vnc_get(self, path: str):
        self.calls.append(("vnc_get", path))
        return 200, {"content-type": "text/html"}, f"<html>noVNC {path}</html>".encode()

    async def thread(self, site: str, url: str, max_clicks: int, cap: int, top_level: int) -> dict:
        self.check(url)
        self.calls.append(("thread", site, url, max_clicks, cap, top_level))
        return self._next(getattr(self, "threads", []))

    async def subscriptions(self, site: str) -> dict:
        self.calls.append(("subscriptions", site))
        return self._next(getattr(self, "subs", None) or [{"state": "ok", "names": [], "pages": 1}])
