# 0284 Showcase: a view-only INSIGHT on Cloudflare

Status: **spec, build-ready (2026-12-03)**. Every open question was answered with the owner on 2026-12-03 (a wayfinder map, private). This replaces the 2026-11-26 discussion spec.

**Showcase** (GLOSSARY.md) is the view-only public copy of the owner's INSIGHT: content exported from the owner's server and read by strangers, who never reach the server. It is plan 2 of three: (1) open source, (2) free hosted demo, (3) hosted subscription.

**Purpose:** let 10–100 people read INSIGHT, and learn how they use it, to improve the reading experience.

**Owner rule:** a beta test, built **as small and simple as possible**. Leave things out instead of transforming them, and don't over-engineer.

## Decided

### Shape

| What | Decision |
|---|---|
| Hosting | **Cloudflare Workers with static assets**, free plan. One Worker named `insight-showcase` (address `insight-showcase.<account>.workers.dev`). Cloudflare advises Workers for new static sites; Pages is not used. |
| Data | **Static JSON files inside the same deploy** as the public build. No R2 bucket, no data route. Static asset requests are free and unlimited; the limit is 20,000 files per version (~7,600 today). If it nears the limit, group entities into a few hundred files. |
| Worker code | only `/go?u=` (an outbound-click counter) and `/feedback` (a form), both stored in **D1**. Both set `X-Robots-Tag: noindex` themselves. The SPA's not-found handling serves `index.html` for navigations without running the Worker, so `wrangler.toml` sets **`run_worker_first = ["/go*", "/feedback*"]`**. |
| Access | no login; an open link the owner shares. `noindex` on every response (`_headers` for assets, code for `/go` and `/feedback`) and a robots.txt disallowing everything. |
| Learning | Cloudflare Web Analytics (cookieless; its snippet in `index.html`), the click counter and the feedback form. Nothing personal is kept. |
| Server exposure | none. The owner's server only pushes; no tunnel, API or Funnel. |

### Content (what the Showcase shows)

| Item | Rule |
|---|---|
| Pages | News → story → post card → entity → track (week issue + tables). No post page (it carries full text), no settings, search, sources page, reading data, personal ranking, Mark X lab or judge details. |
| Tracks | all but **My security & privacy**; it is also removed from the parent Security & Privacy page (its `subtracks[]` entry, description and stack). |
| Local bridge posts | posts and thumbnails on `nitter.local` / `telegram.local`, and watched-page links (`feed.xml?insight_item=`), **are not shown**: left out, never rewritten. Stories show fewer posts (today ~1,659 of 5,765 story posts). |
| Saved pages | shown as normal posts; the "saved by you" mark is dropped. |
| Reddit | shown: headline plus the public reddit.com link. |
| Time | **keep everything**: the export adds and updates files, never deletes. A story that left News stays published. |
| Entities | every entity the exported stories name (6,352 today, ~55 MB public, ~20 MB gzipped). |
| Track contents | the latest 4 week issues; the newest 500 rows per table. |
| Text | one excerpt per post, at most 280 characters, and **titles cut to 200 characters**: an X or Telegram post's title is its whole text (2,314 titles over 280 characters on the copy). Entity `context` and table `quote` are dropped. Headlines, sources and links to the originals; never full text. |
| Pictures | each article's own preview image, linked from its original address (no proxy; `referrerpolicy=no-referrer`, lazy, hidden on failure). The API already sends originals. |

### Export (backend)

- **One export module and one hourly job** in the jobs process (`markx/jobs.py`, like the kept views), memory budget **≤ 300 MB**, measured like the other jobs.
- **Sources:** it reads the same functions the pages use:

  | Page | Endpoint | Function |
  |---|---|---|
  | News | `/api/news` | `NewsService.news`, **always in the global order** (never the owner's personal ranking) |
  | Story | `/api/markx/stories/{id}` | `perspective_views.story_view` |
  | Entity | `/api/markx/entities/{id}` | `entity_views.kept_full` without `behind`. **Not `kept_entity_page`**: it counts an open, which would flatten the most-opened signal and keep every page due for a rebuild |
  | Track | `/api/markx/tracks/{id}`, `brief?week=`, `things?kind=` | `tracks.kept_page`, `track_brief.kept_issue`, `track_brief.table` |

- **An allow-list per file type:** only the named fields are copied, everything else is dropped by default. Content rules are applied in that one module. An entity's `sources[]` (the owner's sources per entity) is not on its list.
- **Files:**

  | File | Count |
  |---|---|
  | `data/news.json` | 1 |
  | `data/stories/<id>.json` | one per story |
  | `data/entities/<id>.json` | one per entity |
  | `data/tracks.json` | 1 |
  | `data/tracks/<id>/issues/<week>.json` | 4 per track |
  | `data/tracks/<id>/tables/<kind>.json` | one per table |
  | `data/manifest.json` | 1 (format version, built time) |

- **Links between files:**
  - a News row → its story through `news.markx.story`;
  - a story → its entities through `things[].id`;
  - an entity → its stories through `stories[].story`.
- **Files are rewritten each hour and never deleted.** There is no hashing in the export: `wrangler deploy` uploads only assets whose content changed (test 6 confirms it).
- **Output** is a folder on a named volume shared with the `showcase` container.

### Leak scan

One scan of the whole output folder. It is a unit test, and it runs **before every deploy, which it refuses on any hit**. It checks **structure, not words in content** (on the copy, 377 titles contain "token", 142 "personal", 69 "stack"):
- **keys** anywhere in the JSON: `read_at`, `starred_at`, `later_at`, `personal`, `saved_by_you`, `stack`, `seen`, `unread`, `context`, `quote`, `sources`;
- **strings** containing `.local/`, `insight_item=`, `/api/`;
- the private track's id anywhere, and its name in a track or sub-track field;
- **lengths:** a title over 200 or an excerpt over 280 characters (URLs and ids are not length-checked).

### Public build (frontend)

- `vite build --mode public` uses a separate small entry (`src/public/`). A pre-order plugin points `index.html` at it, sets `publicDir`/`outDir`, and adds a noindex meta tag.
- **Its own simple row components:** the full app's `FeedItem` is not reused (it pulls in `useSeen`, the media proxy and Mark X extras).
- It reads `data/*.json` only. The private app, its routes and its `/api` clients are never imported.
- **Prototype** (branch `worktree-agent-a83be890ef49ee3ab`, 229fa8e1): 194 KB JS (61 KB gzip), with no `/api/`, `markx/lab`, `read_at`, `POST` or `token` in the bundle.
- **Tailwind** content is narrowed to `src/public` in public mode (smaller CSS).

### Publishing

- **A `showcase` container**, behind `COMPOSE_PROFILES=showcase` and off by default (self-hosters don't need it). Its image holds wrangler and the public build, made at `./update`.
- **Every hour,** after the export job, it runs the leak scan, then `wrangler deploy` (the build plus the data folder plus the Worker).
- **Token:** `INSIGHT_SHOWCASE_CF_TOKEN` and `INSIGHT_SHOWCASE_CF_ACCOUNT` in the server's `.env`, read only by that container, never in git. An account token with Workers Scripts Edit + D1 Edit (Cloudflare can't limit it to one project).
- **On failure,** including a leak-scan hit: the site keeps its last version, the failure shows on the Operations page, and the next hour retries.

### About page

> **INSIGHT Showcase (beta).** A view-only copy of one person's INSIGHT: a self-hosted reader that groups news from about 500 sources into stories, entities and tracks. Headlines, short excerpts and links to the originals; every article belongs to its publisher. Open source: github.com/LeonardoDaviti/I.N.S.I.G.H.T. We count page views (Cloudflare Web Analytics, no cookies) and which links are opened, and keep what you send through the feedback form; nothing else, nothing personal. To have a page removed, write to **<contact>**.

**The takedown contact is open**; the owner gives it before the link is shared.

## Known limit

"Keep everything" means the file count only grows toward the 20,000-file limit (~7,600 today). When it nears, entities are grouped into a few hundred files: a later change, not part of the beta.

## Review (2026-12-03)

An adversarial review (read-only, against the code, the copy and Cloudflare's docs) found and this spec now fixes:
- a leak scan that would have refused every deploy (common words, long titles);
- full text in long titles;
- `/go` never reaching the Worker;
- the export counting entity opens;
- the News order following the personal ranking.

It also cut weight: no hashing, one browser width, no scorecard row.

## Owner's Cloudflare checklist (at build time)

1. Create a Cloudflare account (free plan).
2. Workers & Pages: note the account id and the `workers.dev` subdomain.
3. D1: create a database `insight-showcase` and note its id.
4. API token: a custom token with Account → Workers Scripts: Edit and D1: Edit for this account only.
5. On the server: add the token and account id to `.env`, add `showcase` to `COMPOSE_PROFILES`, and run `./update`.
6. Web Analytics: add a site for the `workers.dev` address and copy its token into `.env` (the build puts the snippet in `index.html`).
7. Give the takedown contact for the About page.

## Testing plan

The bar: **no private byte leaves the server, every page and link works, and the site stays up when the server fails.** Kept proportionate (a beta), in the order the work is built.

### 1. Export: unit tests (backend suite)

- **Allow-lists:** for each file type, built from fixture rows that carry every private field, the output holds only the allowed fields.
- **Content rules**, one test each:
  - the private track is absent (and absent from the parent's `subtracks[]`);
  - bridge and watched-page posts are left out;
  - the saved mark is dropped;
  - excerpts are ≤ 280 characters;
  - `context` and `quote` are gone;
  - 4 issues and ≤ 500 rows per table.
- **Never deletes:** a story that leaves News keeps its file.
- **Leak scan:**
  - each forbidden pattern planted alone in an otherwise clean folder is caught;
  - the clean folder passes;
  - the scan's exit code stops the deploy step.

### 2. Export on real data: the read-only copy

Run the export job on the server copy (read-only; output to a temp folder) and report:
- the peak RSS (≤ 300 MB);
- the seconds;
- file counts and total size (against ~7,600 files and ~70 MB);
- **the leak scan: 0 hits**;
- no `kept_pages` open counts or rebuild marks written (the export reads only).
- **The News order equals the global order**, not the owner's personal ranking.

Then a manual review: 10 random files of each type, read in full by Claude.

### 3. Public build: bundle check (runs with the frontend build)

- `vite build --mode public`; the JS bundle contains no `/api/`, `markx/lab`, `POST`, `token` or `read_at`.
- JS ≤ 250 KB.
- The normal build is unchanged.

### 4. Local end-to-end before any deploy

- Serve the public build plus the copy's export locally (`wrangler dev`).
- **A link checker:** every internal link in every data file and page resolves to an existing file, and every external link is http(s) and not `.local`.
- **A browser walk** (Playwright, headless, one desktop walk plus a mobile screenshot of each page type): News → a story → an entity → a track week issue → a table, and back. It reports:
  - console errors (none);
  - broken images (hidden, not shown broken);
  - empty states (a story with no posts left after the bridge rule reads sensibly);
  - load time of `news.json`;
  - screenshots of every page type.
- **A journey on hard cases:** a story whose posts were mostly bridge posts; an entity with many stories; the Security & Privacy track page without its private sub-track.

### 5. First deploy: outside checks on the live address

- **From outside**, with curl from a machine that is not the server:
  - `/api/news`, `/markx/lab`, `/settings` and any `/api/*` → 404 or the SPA shell with no data;
  - every response, including `/go` and `/feedback`, carries `X-Robots-Tag: noindex`;
  - `robots.txt` disallows everything;
  - data files have Cache-Control and ETag.
- `/go?u=<url>` redirects and adds a D1 row. `/go` refuses a non-http(s) or `javascript:` target.
- `/feedback` stores a row, refuses an empty or oversized body, and doesn't echo input as HTML.
- Web Analytics shows the visit.

### 6. The hourly cycle on the server

- **Two cycles:** the second uploads only changed assets (the wrangler output counts them).
- **Failure injection:**
  - a wrong token → the deploy fails, the Operations page shows it, the live site still serves the last version, and the next hour recovers;
  - a planted leak string → the deploy is refused and shown.
- **Resources:** the export job's peak and seconds are in its `mx_jobs` record.

### 7. Reader review, then testers

- Claude runs the owner-style reader review of the live Showcase (the per-version rule): readability, what a stranger understands without the owner's context, dead ends.
- 2–3 beta testers read it for a few days. The feedback form and click counts are read after a week.

### Acceptance

All of 1–6 pass. The leak scan reports 0 hits on real output. The browser walk shows no console errors and no broken links. The live address passes the outside checks. Two hourly cycles run cleanly. The takedown contact is filled in. Only then is the link shared.

## Work (when started), in order

1. **Export module and job:** allow-lists, content rules, the manifest, unit tests and the leak scan (tests 1–2).
2. **Public build:** the entry, its own pages for News, story, entity and track, the data layer, About, feedback button and the bundle check (test 3).
3. **The Worker:** `/go` and `/feedback` into D1, `_headers`, robots.txt, `wrangler.toml` (tests 4–5).
4. **The `showcase` container:** compose profile, image, the hourly loop (scan → deploy), the failure shown on Operations (test 6). DEPLOYMENT.md section.
5. The owner's checklist, the first deploy, outside checks, reader review, testers (tests 5–7).
