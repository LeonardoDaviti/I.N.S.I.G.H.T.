# 0299 Gallery following: a page followed for its pictures

Status: built v10.63 (2026-12-02). Owner approved both parts on 2026-12-02.

## Problem

The owner pasted a WordPress portfolio (a designer's `/graphic-designs/` section) into Add a source. It has no
articles: its feed is empty, and the section has four gallery pages (logos, posters, covers) where new work is added
as new pictures on the same page. Page following found the 4 pages, read none as an article, and the dialog said
"This page's articles can't be read without a browser (it builds them with JavaScript)", which was false. The page
is plain HTML. Add stayed disabled.

## What was built

1. **The preview says why it shows no article** (`page_watch.preview` → `why`):
   - `none`: no page under the path;
   - `script`: its pages are built by a script;
   - `pages`: its pages are no articles (no date, no text);
   - `failed`: none could be read.

   The dialog says the reason as it is. It names the browser only for `script`.
2. **Gallery following.** `settings.page_watch = {"gallery": true}` selects `kinds/gallery.GalleryKind`.
   - **The reader** is `kinds/gallery_page.items`, and it is pure.
     - A gallery is MIN_ITEMS (4) or more alike sibling items under one parent, each holding exactly one picture.
     - Pictures in the page frame (header, nav, footer, aside, form) are never items, and neither are small ones (a stated side under 100 px).
   - **Each item** is the picture (srcset's largest) with its caption.
     - The caption comes from a figcaption, a title/caption/name element, a data-title, or the alt text.
     - The item opens its own page when it links one; otherwise it opens the picture itself.
   - **The first read** keeps every item (500 at most) as backlog. Each is dated by its address when the address says (a WordPress upload's month), otherwise left undated.
   - **Later reads:** an item not stored yet is new, dated now.
   - **Pages built by a script** are rendered by the browser service (0293) when it is configured.
   - **The preview** returns `gallery {found, script, items}`. When the page has no articles but has pictures, the dialog offers it: "No articles here, but N pictures: following the page keeps each new one as a post."
   - **No archive** (`archive_refused`): the first read is the whole gallery.

## Measured (lab, plan/research/gallery-lab, before wiring)

| Page | Items found |
|---|---|
| The portfolio's logo page | 109, captions right ("Wizawiz.com", "Teamori"…) |
| Its poster page | 16 |
| A Dribbble profile | 24, each linked to its shot page |
| NASA Image of the Day | 40 |
| A Wikimedia Commons category | 23 (captions are the file line) |
| Flickr | 23 (no captions) |
| xkcd's archive (a text list) | 0, correct |
| ESA's images (script-built) | 0 without the browser |
| Behance | 403 |

## Out of scope / later

- Thumbnails in the dialog's preview list (captions only, so the dialog loads nothing from another site).
- A changed picture under a new file name counts as a new item.
- Flickr and Commons captions (a link's title attribute) are left for a measured second pass.
