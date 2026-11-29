"""The sites read through the owner's own session: one persistent Chromium profile each (0293). Reddit first.

A session's cookies are only ever used on its own site's hosts: a listing or a login address on any other host is
refused. BROWSER_SITE_<NAME>_{HOSTS,WHOAMI,LOGIN} replace a site's addresses (the service's tests: a local test site).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, FrozenSet, Optional

EXTRACTORS = Path(os.getenv("BROWSER_EXTRACTORS", str(Path(__file__).resolve().parent.parent / "extractors")))


@dataclass(frozen=True)
class Site:
    name: str
    hosts: FrozenSet[str]
    session_cookie: str          # the login cookie: present and unexpired = logged in
    whoami: str                  # an address that names the logged-in account
    login: str                   # where a login starts
    listing_js: str              # the extractor file run inside a listing page
    record_selector: str         # what a listing page shows once it has posts
    thread_js: str = ""          # the extractor file run inside a thread page
    comment_selector: str = ""   # one comment of a thread
    loader_selector: str = ""    # the only things a thread read clicks: a loader's own button inside the comment tree
    subscriptions: str = ""      # the page listing the account's subscriptions
    subscriptions_js: str = ""

    def owns(self, host: str) -> bool:
        return host.lower() in self.hosts

    def extractor(self, name: Optional[str] = None) -> str:
        return (EXTRACTORS / (name or self.listing_js)).read_text(encoding="utf-8")


_SITES: Dict[str, Site] = {
    "reddit": Site("reddit", frozenset({"www.reddit.com", "reddit.com", "old.reddit.com", "new.reddit.com"}),
                   "reddit_session", "https://www.reddit.com/api/me.json?raw_json=1", "https://www.reddit.com/login/",
                   "reddit_listing.js", "shreddit-post", thread_js="reddit_thread.js", comment_selector="shreddit-comment",
                   # measured (lab 2026-11-29): each "N more replies" is in the page 3 times; only the loader's button
                   # opens replies in place; the more-comments-permalink link leaves the page (157 clicks -> a 429)
                   loader_selector="shreddit-comment-tree faceplate-partial[loading=action] button",
                   subscriptions="https://old.reddit.com/subreddits/mine/", subscriptions_js="reddit_subscriptions.js"),
}


def site(name: str) -> Optional[Site]:
    found = _SITES.get((name or "").lower())
    if found is None:
        return None
    prefix = f"BROWSER_SITE_{found.name.upper()}_"
    hosts = os.getenv(prefix + "HOSTS")
    return replace(found,
                   hosts=frozenset(h.strip().lower() for h in hosts.split(",") if h.strip()) if hosts else found.hosts,
                   whoami=os.getenv(prefix + "WHOAMI", found.whoami), login=os.getenv(prefix + "LOGIN", found.login),
                   subscriptions=os.getenv(prefix + "SUBSCRIPTIONS", found.subscriptions))
