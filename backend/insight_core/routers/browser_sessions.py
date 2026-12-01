"""The browser sessions' routes (0293 slice 3: services/browser_sessions.py): an APIRouter included by main.py, under
/api as Connections is (the API answers only its own machine and the frontend's nginx, DEPLOYMENT.md "Networking").
Every route is 404 while the browser service is not configured. The login routes and the window (files and stream)
answer only the owner's own devices (and so do log out, the pace and the feed switch): the server itself or the Tailscale network by default
(INSIGHT_LOGIN_ALLOWED_NETS; the client as INSIGHT's frontend proxy saw it, utils/client_address), else 403.

GET  /api/browser                              {sites [...], pace, today, service_error}
POST /api/browser/{site}/check                 the session asked now -> its row
POST /api/browser/{site}/login/start           the login window opened -> its row (login.vnc: the window's page)
POST /api/browser/{site}/login/open {address}  a pasted magic link opened in the window -> its row
POST /api/browser/{site}/login/end             the window closed -> its row
POST /api/browser/{site}/logout                the site's cookies cleared -> its row
PUT  /api/browser/pace {gap_min, gap_max, budget} -> the pace in force (bounded)
PUT  /api/browser/{site}/feed {on}             the home feed's source made / switched on or off -> {feed}
GET  /api/discover/reddit                      {rows [{key, subreddit, address, why, reasons, posts}]} (Discover)
GET  /api/browser/vnc/{token}/{path}           the login window's files (noVNC), only with an open window's token
WS   /api/browser/vnc/{token}/websockify       the login window's VNC stream, the same rule
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import Response
from pydantic import BaseModel

from insight_core.services.browser_sessions import BrowserSessions, NotConfigured

router = APIRouter(tags=["browser"])
logger = logging.getLogger(__name__)
_sessions: Optional[BrowserSessions] = None
PASSED_HEADERS = ("content-type", "cache-control", "last-modified", "etag")


def _own_device(client, headers) -> bool:
    from insight_core.utils.client_address import from_own_device
    return from_own_device(client.host if client else None, {k.lower(): v for k, v in headers.items()})


def own_device(request: Request) -> None:
    """The login routes and the window answer only the owner's own devices (utils/client_address: loopback and
    Tailscale by default, INSIGHT_LOGIN_ALLOWED_NETS); anything else is 403, before any token is looked at."""
    if not _own_device(request.client, request.headers):
        raise HTTPException(status_code=403, detail="The login window opens only from your own devices "
                                                    "(this server or your Tailscale network).")


def sessions() -> BrowserSessions:
    global _sessions
    if _sessions is None:
        from insight_core.services.registry import services
        _sessions = BrowserSessions(services().db_url)
    return _sessions


def use(found: Optional[BrowserSessions] = None) -> None:
    """Tests: answer from this (None: build it again)."""
    global _sessions
    _sessions = found


async def _answer(work):
    try:
        return await work
    except NotConfigured as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


class AddressRequest(BaseModel):
    address: Any = None


class PaceRequest(BaseModel):
    gap_min: Any = None
    gap_max: Any = None
    budget: Any = None


@router.get("/api/browser")
async def get_browser():
    return await _answer(sessions().view())


@router.post("/api/browser/{site}/check")
async def check(site: str):
    return await _answer(sessions().check(site))


@router.post("/api/browser/{site}/login/start", dependencies=[Depends(own_device)])
async def login_start(site: str):
    return await _answer(sessions().login_start(site))


@router.post("/api/browser/{site}/login/open", dependencies=[Depends(own_device)])
async def login_open(site: str, request: AddressRequest):
    return await _answer(sessions().login_open(site, request.address))


@router.post("/api/browser/{site}/login/end", dependencies=[Depends(own_device)])
async def login_end(site: str):
    return await _answer(sessions().login_end(site))


@router.post("/api/browser/{site}/logout", dependencies=[Depends(own_device)])
async def logout(site: str):
    return await _answer(sessions().logout(site))


class FeedRequest(BaseModel):
    on: Any = None


@router.put("/api/browser/{site}/feed", dependencies=[Depends(own_device)])
async def put_feed(site: str, request: FeedRequest):
    return await _answer(sessions().feed(site, bool(request.on)))


@router.get("/api/discover/reddit")
def get_reddit_suggestions():
    """Discover's subreddits from your Reddit (slice 5): joined on Reddit but not followed, or whose home-feed posts
    keep reaching News or a track. Follow opens Add source; nothing is added here."""
    from insight_core.db import database
    from insight_core.services import reddit_suggestions
    from insight_core.services.registry import services
    with database.transaction(services().db_url) as cur:
        return reddit_suggestions.suggestions(cur)


@router.put("/api/browser/pace", dependencies=[Depends(own_device)])
async def put_pace(request: PaceRequest):
    given = {k: v for k, v in request.model_dump().items() if v is not None}
    return await _answer(sessions().set_pace(given))


def _window(token: str) -> BrowserSessions:
    try:
        found = sessions()
        found.browser   # noqa: B018 - NotConfigured when there is none
    except NotConfigured:
        raise HTTPException(status_code=404) from None
    if not found.window(token):
        raise HTTPException(status_code=404)
    return found


@router.get("/api/browser/vnc/{token}/{path:path}", dependencies=[Depends(own_device)])
async def vnc_file(token: str, path: str):
    """noVNC's own files, as the service serves them during a login; nothing else, never outside one."""
    found = await asyncio.to_thread(_window, token)
    if ".." in path.split("/"):
        raise HTTPException(status_code=404)
    status, headers, body = await found.browser.vnc_get(path or "vnc.html")
    return Response(content=body, status_code=status,
                    headers={k: v for k, v in headers.items() if k in PASSED_HEADERS and k != "content-type"},
                    media_type=headers.get("content-type"))


@router.websocket("/api/browser/vnc/{token}/websockify")
async def vnc_stream(websocket: WebSocket, token: str):
    """The VNC stream both ways between the owner's page and the service's websockify, during a login only."""
    import websockets

    if not await asyncio.to_thread(_own_device, websocket.client, websocket.headers):
        await websocket.close(code=4403)
        return
    try:
        found = await asyncio.to_thread(_window, token)
    except HTTPException:
        await websocket.close(code=4404)
        return
    wanted = [p.strip() for p in (websocket.headers.get("sec-websocket-protocol") or "").split(",") if p.strip()]
    target = found.browser.vnc_url("websockify").replace("http://", "ws://", 1)
    from starlette.websockets import WebSocketDisconnect
    closed = (websockets.ConnectionClosed, WebSocketDisconnect, RuntimeError, OSError)

    async def down(upstream) -> None:
        async for message in upstream:
            if isinstance(message, bytes):
                await websocket.send_bytes(message)
            else:
                await websocket.send_text(message)

    async def up(upstream) -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            await upstream.send(data if data is not None else message.get("text") or "")

    async def quietly(work) -> None:
        """A side that closed (the window shut, the page left) ends the stream: no traceback, a debug line."""
        try:
            await work
        except closed as exc:
            logger.debug("Login window stream closed: %s", type(exc).__name__)

    try:
        async with websockets.connect(target, subprotocols=wanted or None, max_size=None,
                                      open_timeout=10) as upstream:
            await websocket.accept(subprotocol=upstream.subprotocol)
            tasks = [asyncio.create_task(quietly(down(upstream))), asyncio.create_task(quietly(up(upstream)))]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
    except closed as exc:
        logger.debug("Login window stream ended: %s", type(exc).__name__)
    with contextlib.suppress(Exception):
        await websocket.close()
