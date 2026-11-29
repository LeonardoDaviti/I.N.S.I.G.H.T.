"""A page that is a bot wall, not the page asked for: a challenge or a block a person's browser gets past (0293).

Read from the wall vendors' own markers (never a site's name): a challenge's title (Cloudflare's "Just a moment..."
and "Attention Required!", Akamai's "Access Denied", Imperva's "Pardon Our Interruption", "are you a robot" and its
kin) is decisive; a body marker (Cloudflare's challenge-platform, cf-chl, Turnstile; DataDome's captcha-delivery.com;
PerimeterX; Akamai's reference number; "enable JavaScript and cookies") counts only on a challenge-sized page, since
normal pages load those scripts too (v10.59: 5 of 25 good pages were called challenges by challenge-platform alone).
full_text renders a 403 whose body is one through the browser once. The browser service judges its rendered pages
by the same rule, kept identical in browser/service/challenge.py; tests/fixtures/bot_walls.json holds the cases both
are tested on.
"""
# ---- the rule: one definition, kept identical in kinds/bot_wall.py and browser/service/challenge.py (a test says so)
from __future__ import annotations

import html as html_lib
import re
from typing import Optional

# A challenge or block page has little readable text. Measured on the lab's saved DOMs (Lightpanda 1.0.6 and
# headful Chromium, 2026-11-29): the pages caught only by a body marker had 7-13 visible characters (DataDome),
# Cloudflare's challenge bodies 75-676; every normal page carrying a marker (a site that loads Cloudflare's
# challenge-platform script on every page) had 677 or more, the 25 read in full or paywalled 1,606 or more.
CHALLENGE_TEXT_CHARS = 500
_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
# decisive alone: a challenge's own title
TITLE_MARKERS = re.compile(
    r"(?i)^\s*(?:just a moment|attention required|access denied|are you a robot|are you human|"
    r"verify you are human|security check|prove your humanity|human verification|pardon our interruption|"
    r"one more step|please wait|press & hold|robot or human)\b")
# evidence only on a challenge-sized page: normal pages load these vendors' scripts too
BODY_MARKERS = re.compile(
    r"(?i)challenge-platform|cf-chl|_cf_chl_opt|cf-turnstile|cf-error-details|captcha-delivery\.com|px-captcha|"
    r"perimeterx|_incapsula_resource|reference #\d+\.[0-9a-f]+|blocked by network security|prove your humanity|"
    r"whoa there, pardner|enable javascript and cookies to continue|"
    r"checking (?:if the site connection is secure|your browser)|are you a robot|verify you are (?:a )?human")
_HIDDEN_RE = re.compile(r"(?is)<(script|style|noscript|template|svg)\b.*?</\1>|<!--.*?-->")
_TAG_RE = re.compile(r"(?s)<[^>]+>")
SCAN_CHARS = 200000           # where the markers are looked for
MAX_PAGE_CHARS = 8 * 1024 * 1024


def visible_chars(page: Optional[str]) -> int:
    """How much readable text the page has: its text without scripts, styles, tags and runs of space."""
    text = _TAG_RE.sub(" ", _HIDDEN_RE.sub(" ", page or ""))   # the whole page: an article can follow 1 MB of script
    return len(" ".join(html_lib.unescape(text).split()))


def marker(page: Optional[str]) -> Optional[str]:
    """Why the page is a challenge or a block (the marker found), or None: a challenge's title, or a body marker on
    a page with under CHALLENGE_TEXT_CHARS of readable text."""
    text = page or ""
    title = _TITLE_RE.search(text[:20000])
    if title and TITLE_MARKERS.search(" ".join(title.group(1).split())):
        return "title:" + " ".join(title.group(1).split())[:60]
    found = BODY_MARKERS.search(text[:SCAN_CHARS])
    if found and visible_chars(text[:MAX_PAGE_CHARS]) < CHALLENGE_TEXT_CHARS:
        return f"body:{found.group(0).lower()}"
    return None
