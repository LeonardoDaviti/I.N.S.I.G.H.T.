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

    def owns(self, host: str) -> bool:
        return host.lower() in self.hosts

    def extractor(self) -> str:
        return (EXTRACTORS / self.listing_js).read_text(encoding="utf-8")


_SITES: Dict[str, Site] = {
    "reddit": Site("reddit", frozenset({"www.reddit.com", "reddit.com", "old.reddit.com", "new.reddit.com"}),
                   "reddit_session", "https://www.reddit.com/api/me.json?raw_json=1", "https://www.reddit.com/login/",
                   "reddit_listing.js", "shreddit-post"),
}


def site(name: str) -> Optional[Site]:
    found = _SITES.get((name or "").lower())
    if found is None:
        return None
    prefix = f"BROWSER_SITE_{found.name.upper()}_"
    hosts = os.getenv(prefix + "HOSTS")
    return replace(found,
                   hosts=frozenset(h.strip().lower() for h in hosts.split(",") if h.strip()) if hosts else found.hosts,
                   whoami=os.getenv(prefix + "WHOAMI", found.whoami), login=os.getenv(prefix + "LOGIN", found.login))
