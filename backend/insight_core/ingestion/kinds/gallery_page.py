"""A page's gallery: the pictures it shows as a grid of like items (0299). Pure: markup in, items out, no requests.

A gallery is a run of sibling elements under one parent, at least MIN_ITEMS of them, each holding exactly one
picture and alike in shape (the same tag). Pictures in the page's frame (header, nav, footer, aside, forms) and
small ones (icons, avatars, spacers: a stated width or height under MIN_SIDE) are never items. Each item is
{key, url, image, caption, link}: `image` the largest picture its srcset offers (else its lazy or plain src),
`caption` its words (a figcaption, an element named title/caption/name, a data-title, else the picture's alt or
title), `link` the page it opens when that is a page and not the picture itself, `url` the link else the picture,
`key` the url without its query and fragment (an item is the same item when its picture's size or query changes).
"""
from __future__ import annotations

import html as html_lib
import re
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

MIN_ITEMS = 4
MIN_SIDE = 100
CAPTION_CHARS = 200
FRAME = frozenset({"header", "nav", "footer", "aside", "form"})
SKIPPED = frozenset({"script", "style", "noscript", "template", "svg", "iframe", "head", "select", "button"})
VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                  "track", "wbr"})
IMAGE_FILE = re.compile(r"\.(?:jpe?g|png|gif|webp|avif|bmp|tiff?)(?:$|[?#])", re.I)
CAPTION_CLASS = re.compile(r"(?:^|[-_ ])(?:title|caption|name|heading)(?:$|[-_ ])", re.I)
LAZY = ("data-src", "data-lazy-src", "data-original", "data-lazy", "data-url", "src")


@dataclass(eq=False)
class _El:
    tag: str
    attrs: Dict[str, str]
    parent: Optional["_El"]
    children: List["_El"] = field(default_factory=list)
    text: List[str] = field(default_factory=list)
    framed: bool = False
    images: int = 0       # pictures in this element's subtree (counted after parsing)


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _El("#root", {}, None)
        self.cur = self.root
        self.skip = 0
        self.imgs: List[_El] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if self.skip:
            if tag in SKIPPED and tag not in VOID:
                self.skip += 1
            return
        if tag in SKIPPED:
            self.skip = 1
            return
        el = _El(tag, {k: (v or "") for k, v in attrs}, self.cur, framed=self.cur.framed or tag in FRAME
                 or self.cur.attrs.get("role") in ("navigation", "banner", "contentinfo"))
        self.cur.children.append(el)
        if tag == "img":
            self.imgs.append(el)
        if tag not in VOID:
            self.cur = el

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID and not self.skip and self.cur.tag == tag:
            self.cur = self.cur.parent or self.root

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag in SKIPPED:
                self.skip -= 1
            return
        el = self.cur
        while el is not self.root and el.tag != tag:   # close what the markup left open
            el = el.parent or self.root
        if el is not self.root:
            self.cur = el.parent or self.root

    def handle_data(self, data: str) -> None:
        if not self.skip and data.strip():
            self.cur.text.append(data)


def _words(el: _El) -> str:
    out: List[str] = []

    def walk(e: _El) -> None:
        out.extend(e.text)
        for c in e.children:
            walk(c)
    walk(el)
    return re.sub(r"\s+", " ", html_lib.unescape(" ".join(out))).strip()


def _walk(el: _El):
    yield el
    for c in el.children:
        yield from _walk(c)


def _size(value: str) -> Optional[int]:
    m = re.match(r"\s*(\d+)", value or "")
    return int(m.group(1)) if m else None


def _picture(img: _El, base: str) -> Optional[str]:
    """The largest picture the img offers (srcset by width), else its lazy or plain src; None for none, inline
    data or a vector."""
    best: Optional[Tuple[int, str]] = None
    for name in ("srcset", "data-srcset", "data-lazy-srcset"):
        for part in (img.attrs.get(name) or "").split(","):
            bits = part.strip().split()
            if not bits:
                continue
            w = _size(bits[1][:-1]) if len(bits) > 1 and bits[1].endswith("w") else 0
            if best is None or (w or 0) > best[0]:
                best = (w or 0, bits[0])
    src = best[1] if best else next((img.attrs[a] for a in LAZY if img.attrs.get(a, "").strip()), "")
    src = src.strip()
    if not src or src.startswith("data:"):
        return None
    url = urllib.parse.urljoin(base, html_lib.unescape(src))
    if urllib.parse.urlsplit(url).path.lower().endswith(".svg"):
        return None
    return url


def _small(img: _El) -> bool:
    sides = [_size(img.attrs.get("width", "")), _size(img.attrs.get("height", ""))]
    return any(s is not None and s < MIN_SIDE for s in sides)


def _item_of(img: _El) -> _El:
    """The largest ancestor holding this one picture only: the gallery's item."""
    el = img
    while el.parent is not None and el.parent.tag != "#root" and el.parent.images == 1:
        el = el.parent
    return el


def _caption(item: _El, img: _El) -> str:
    for el in _walk(item):
        if el.tag == "figcaption":
            text = _words(el)
            if text:
                return text
    for el in _walk(item):
        if el is not img and CAPTION_CLASS.search(el.attrs.get("class", "")):
            text = _words(el)
            if text:
                return text
    for el in _walk(item):
        for name in ("data-title", "data-caption", "aria-label"):
            if el.attrs.get(name, "").strip():
                return html_lib.unescape(el.attrs[name]).strip()
    for name in ("alt", "title"):
        if img.attrs.get(name, "").strip():
            return html_lib.unescape(img.attrs[name]).strip()
    return _words(item)


def _link(item: _El, image: str, base: str) -> Optional[str]:
    """The page the item opens: an <a> in it (or around it) that is not a picture, another fragment of this page,
    or the image itself."""
    anchors = [el for el in _walk(item) if el.tag == "a"]
    up = item.parent
    while up is not None and not anchors:
        if up.tag == "a":
            anchors = [up]
        up = up.parent if up.tag != "#root" else None
    here = urllib.parse.urldefrag(base)[0]
    for a in anchors:
        href = (a.attrs.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        url = urllib.parse.urljoin(base, html_lib.unescape(href))
        if urllib.parse.urlsplit(url).scheme not in ("http", "https") or IMAGE_FILE.search(url):
            continue
        if urllib.parse.urldefrag(url)[0] in (here, image):
            continue
        return url
    return None


def key_of(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))


def items(page: str, base: str) -> List[Dict[str, Optional[str]]]:
    """The page's gallery items in page order (every gallery on it, each of MIN_ITEMS or more alike items); []
    when it has none."""
    tree = _Tree()
    tree.feed(page or "")
    tree.close()
    pictures: Dict[int, Tuple[_El, str]] = {}
    for img in tree.imgs:
        if img.framed or _small(img):
            continue
        url = _picture(img, base)
        if url:
            pictures[id(img)] = (img, url)
            el = img
            while el is not None:
                el.images += 1
                el = el.parent
    groups: Dict[int, List[Tuple[_El, _El, str]]] = {}
    for img, url in pictures.values():
        item = _item_of(img)
        if item.parent is not None:
            groups.setdefault(id(item.parent), []).append((item, img, url))
    out: List[Dict[str, Optional[str]]] = []
    seen = set()
    for group in groups.values():
        tags: Dict[str, int] = {}
        for item, _, _ in group:
            tags[item.tag] = tags.get(item.tag, 0) + 1
        tag, alike = max(tags.items(), key=lambda kv: kv[1])
        if alike < MIN_ITEMS:
            continue
        for item, img, image in group:
            if item.tag != tag:
                continue
            link = _link(item, image, base)
            url = link or image
            key = key_of(url)
            if key in seen:
                continue
            seen.add(key)
            out.append({"key": key, "url": url, "image": image, "caption": _caption(item, img)[:CAPTION_CHARS],
                        "link": link})
    order = {id(img): n for n, img in enumerate(tree.imgs)}
    by_image = {url: id(img) for img, url in pictures.values()}
    out.sort(key=lambda it: order.get(by_image.get(it["image"] or "", 0), 0))
    return out


__all__ = ["MIN_ITEMS", "items", "key_of"]
