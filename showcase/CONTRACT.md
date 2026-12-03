# Showcase data contract (format 1)

**The contract** between the export (backend: `insight_core/showcase/`) and the public build (frontend: `src/public/`). Spec: `plan/issues/0284-public-showcase.md`.

- **Every file is JSON** under `data/` in the published site.
- **Allow-lists:** every field not listed here is never written.
- **Dates:** ISO 8601 UTC strings.
- **Missing values:** a missing optional field is omitted, not `null`.
- **Ids:** the server's own UUIDs. They are public in the Showcase but carry no meaning.

## Content rules (applied by the export, assumed by the pages)

| Rule | Applies to |
|---|---|
| A post whose `url` host ends in `.local`, or whose url contains `insight_item=`, is **left out** | everywhere it would appear: News rows, story posts, entity posts, table posts |
| A post whose `url` carries a token-like query parameter (a name part such as `token`, `key`, `sig`, `auth`, `session`: e.g. a subscriber's `?view_token=` share link) is **left out** | everywhere |
| A post whose `url` is not http(s), or is on a private host (no dot, an IP address, `.local`, `.internal`, `.lan`, `.home`, `.ts.net`), is left out | everywhere |
| A track field value that is such an address, or carries a token-like parameter, is left out of its row | issues, tables |
| A page the owner saved by hand (source "Saved") is named by its site (`example.com`) | every `source` |
| A picture on a `.local` host is left out | `thumb`, `image` |
| `title` ≤ 200 characters (cut at a word boundary, `…` appended) | everywhere |
| `excerpt` ≤ 280 characters, same cut | everywhere |
| A Saved page is a normal post: no saved mark | everywhere; `platform` `saved` is written as `web` |
| The private track ("My security & privacy") and anything of it are never written | everywhere, including the parent's sub-track list |
| A News row whose lead post is left out is left out | News |
| A story or entity that has no post left still gets its file (headline and names only) | stories, entities |

## `data/manifest.json`

```json
{"format": 1, "built_at": "2026-12-03T12:00:00Z", "counts": {"news": 1208, "stories": 1188, "entities": 6352, "tracks": 6}}
```

## `data/news.json`

The rows are in the **global** News order (never the owner's personal ranking).

```json
{
  "built_at": "…",
  "sections": [{"title": "This week", "rows": ["<row id>", "…"]}],
  "rows": [{
    "id": "<row id>",
    "story": "<story id>",
    "title": "…",
    "excerpt": "…",
    "url": "https://…",
    "source": "Publisher name",
    "platform": "rss|web|reddit|youtube|x|telegram|…",
    "published_at": "…",
    "thumb": "https://…",
    "voices": 3,
    "first_at": "…",
    "posts": [{"title": "…", "source": "…", "at": "…", "url": "https://…"}]
  }]
}
```

- `story` is the Mark X story id: it opens `data/stories/<story>.json`. It is absent when the row has no story page.
- `posts` holds the row's other posts (at most 5), shown folded.

## `data/stories/<story id>.json`

```json
{
  "id": "<story id>",
  "headline": "…",
  "first_at": "…",
  "event_type": "release|deal|…",
  "things": [{"id": "<entity id>", "name": "…", "type": "…", "role": "…"}],
  "posts": [{"id": "<post id>", "title": "…", "source": "…", "at": "…", "url": "https://…", "byline": "…", "label": "…"}],
  "original": {"title": "…", "source": "…", "at": "…", "url": "https://…", "excerpt": "…"},
  "facts": ["…"],
  "claims": ["…"],
  "opinions": ["…"],
  "before": [{"story": "<story id>", "headline": "…", "at": "…"}],
  "after": [{"story": "<story id>", "headline": "…", "at": "…"}]
}
```

`posts` is in the story's own member order. `label` is the member label the story page shows (e.g. "original", "reaction"), when there is one.

## `data/entities/<entity id>.json`

```json
{
  "id": "<entity id>",
  "name": "…",
  "type": "…",
  "maker": {"id": "<entity id>", "name": "…"},
  "aliases": ["…"],
  "addresses": ["https://…"],
  "brief": [{"text": "…", "note": "…"}],
  "stories": [{"story": "<story id>", "headline": "…", "first_at": "…", "voices": 2, "posts_total": 5,
               "posts": [{"title": "…", "source": "…", "at": "…", "url": "https://…"}]}],
  "mentions": [{"title": "…", "source": "…", "at": "…", "url": "https://…"}],
  "timeline": [{"at": "…", "name": "…", "kind": "…"}]
}
```

| Field | Limit |
|---|---|
| `stories` | at most 20, each with at most 3 posts |
| `mentions` | at most 10 (posts naming it outside its stories) |
| `maker` | only when it has an exported page |

No article sentences (`context`) and no source list.

## `data/tracks.json`

```json
{"tracks": [{"id": "<track id>", "name": "…", "description": "…", "parent": "<track id>",
             "weeks": ["2026-11-30", "…"], "tables": [{"kind": "…", "label": "…", "count": 1234}]}]}
```

- `weeks` are the latest 4 week starts, newest first.
- `tables` lists the track's tables.
- `parent` is present only on a sub-track that is exported.

## `data/tracks/<track id>/issues/<week start>.json`

```json
{"track": "<track id>", "week": {"start": "…", "end": "…"},
 "points": [{"text": "…"}],
 "sections": [{"kind": "…", "header": "…", "about": "…",
               "things": [{"name": "…", "fields": {"<field>": "shown text"},
                           "posts": [{"title": "…", "url": "https://…", "at": "…"}]}]}]}
```

## `data/tracks/<track id>/tables/<kind>.json`

```json
{"track": "<track id>", "kind": "…", "count": 3458, "fields": [{"name": "…", "label": "…"}],
 "rows": [{"name": "…", "fields": {"<field>": "shown text"}, "image": "https://…",
           "first_at": "…", "last_at": "…", "posts": [{"title": "…", "url": "https://…", "at": "…"}]}]}
```

`rows` holds the newest 500. `count` is the full total. `fields[].label` and `tracks.json` `tables[].label` are omitted: no page function gives a label, so pages derive one from the name.

## Leak scan (refuses a deploy on any hit)

**Forbidden keys** anywhere: `read_at`, `starred_at`, `later_at`, `personal`, `saved_by_you`, `stack`, `seen`, `unread`, `context`, `quote`, `sources`, `source_id`, `token`.

**Forbidden strings** in any value: `.local/`, `insight_item=`, and `/api/` as a path that starts with `/api/` or sits on a host with no dot. Public addresses such as `image.cnbcfm.com/api/v1/...` are allowed.

**An address with a token-like parameter, or on a private host** (the export's own rules) is a hit. The scan also knows the private tracks' sub-tracks. A track made private later has its folder removed by the next export: the one deletion.

**Keys directly inside a `fields` object** are a track's own field names (e.g. `title`, `summary`). They are not checked as forbidden keys; their values are.

**The private track:**
- its id is forbidden anywhere;
- its name is forbidden in any `name`, `description` or `header` field.

**Lengths:** a `title` over 200 or an `excerpt` over 280 characters.

URLs and ids are not length-checked.

## Freshness (the export's budget)

- `news.json`, `tracks.json`, the issues and the tables are rebuilt every hourly run.
- A story file is rebuilt once older than 12 h; an entity file once older than 7 days.
- Files with no copy yet come first, within 120 s of build time per run (the jobs run one at a time).
- **Nothing is published until the export has completed once** (every story and entity has its file): ~2 days of hourly runs on today's data. After that every clean run publishes.
- Links from an entity's `stories[]` or a story's `before`/`after` can point at a story with no file (only News stories are exported). Pages must show such a link without breaking when the file is missing.
