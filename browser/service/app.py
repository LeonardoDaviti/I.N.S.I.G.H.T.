"""INSIGHT's browser service (0293): reads what plain HTTP cannot, at a reader's pace, with no database access.

A small JSON API on the compose network (no published port). Every answer carries `requests` (what the pages made)
and `actions` (what the reader did) for this call, and `state`: ok, limited (with `until`, epoch seconds, and
`reason`: 429, 403, challenge or budget), challenged, refused or error.

  GET  /health                                   -> {ok, today}
  GET  /stats                                    -> {today, sites}
  POST /render {url}                             -> {status, final_url, html, challenged, marker, ...}   Lightpanda

Stdlib only, so the idle service is one small Python process (the image also holds Chromium, a virtual display and
noVNC for the owner's sessions: the session calls come with the Reddit slice).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Awaitable, Callable, Dict

from . import guard, pace as pace_mod, render as render_mod

logger = logging.getLogger("browser")
PORT = int(os.getenv("BROWSER_PORT", "8790"))
STATE = os.getenv("BROWSER_STATE", "/state/pace.json")
MAX_BODY = 1024 * 1024

pace = pace_mod.Pace(STATE if os.path.isdir(os.path.dirname(STATE) or ".") else None)


class Call:
    """What one call cost: the reader's actions and the requests its pages made."""

    def __init__(self) -> None:
        self.actions = 0
        self.requests = 0

    async def act(self, site: str) -> None:
        await pace.act(site)
        self.actions += 1

    def answer(self, state: str, **fields: Any) -> Dict[str, Any]:
        if self.requests:
            pace.count("requests", self.requests)
        return {"state": state, "actions": self.actions, "requests": self.requests, **fields}


def _limited(call: Call, exc: pace_mod.Limited, **fields: Any) -> Dict[str, Any]:
    return call.answer("limited", until=exc.until, reason=exc.reason, **fields)


def _site_of_host(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


# --------------------------------------------------------------------------- public pages

async def do_render(body: Dict[str, Any]) -> Dict[str, Any]:
    call, url = Call(), str(body.get("url") or "")
    try:
        host = guard.check(url)
    except guard.Refused as exc:
        pace.count("refused")
        return call.answer("refused", error=str(exc), status=0, final_url=url, html="", challenged=False)
    site = _site_of_host(host)
    try:
        await call.act(site)
    except pace_mod.Limited as exc:
        return _limited(call, exc, status=0, final_url=url, html="", challenged=False)
    got = await render_mod.render(url)
    pace.count("renders")
    call.requests += got["requests"]
    fields = {k: got[k] for k in ("status", "final_url", "html", "challenged", "marker")}
    if got["status"] == 429:
        until = pace.limit(site, "429")
        return call.answer("limited", until=until, reason="429", **{**fields, "html": ""})
    if got["challenged"] or got["status"] == 403:
        until = pace.limit(site, "challenge" if got["challenged"] else "403")
        return call.answer("challenged" if got["challenged"] else "ok", until=until, **fields)
    if got.get("error") and not got["html"]:
        return call.answer("error", error=got["error"], **fields)
    return call.answer("ok", **fields)


# --------------------------------------------------------------------------- the server

async def do_health(_: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": True, "today": pace.today()}


async def do_stats(_: Dict[str, Any]) -> Dict[str, Any]:
    return {"today": pace.today(), "sites": {name: pace.state(name) for name in sorted(pace.sites)},
            "recent_actions": {name: times[-20:] for name, times in pace.recent.items()}}


ROUTES: Dict[tuple, Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = {
    ("GET", "/health"): do_health, ("GET", "/stats"): do_stats, ("POST", "/render"): do_render,
}


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    status, answer = 200, {}
    try:
        line = (await reader.readline()).decode("latin-1").split()
        headers: Dict[str, str] = {}
        while True:
            raw = await reader.readline()
            if raw in (b"\r\n", b"\n", b""):
                break
            name, _, value = raw.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        length = min(int(headers.get("content-length") or 0), MAX_BODY)
        data = json.loads(await reader.readexactly(length)) if length else {}
        route = ROUTES.get((line[0], line[1].split("?", 1)[0])) if len(line) >= 2 else None
        if route is None:
            status, answer = 404, {"state": "error", "error": "no such call"}
        else:
            answer = await route(data if isinstance(data, dict) else {})
    except Exception as exc:  # noqa: BLE001 - one bad call never stops the service
        logger.exception("call failed")
        status, answer = 500, {"state": "error", "error": type(exc).__name__}
    payload = json.dumps(answer).encode("utf-8")
    writer.write(f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
                 f"Connection: close\r\n\r\n".encode("latin-1") + payload)
    try:
        await writer.drain()
    finally:
        writer.close()


async def main() -> None:
    logging.basicConfig(level=os.getenv("BROWSER_LOG_LEVEL", "WARNING"))
    server = await asyncio.start_server(_handle, "0.0.0.0", PORT, limit=MAX_BODY)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
