# 0285 Derived data: one change tracking, content stamps, proven determinism

Status: **started 2026-11-28** (owner: "start your experiments and redesigning and try the better architectural
solutions over the whole platform"; and: optimize, never remove features). Follows 0283 (job memory).

## Why
Production 2026-11-27 (13 h after v10.54): insight-db ~0.33 core on statements, insight-ingestion ~0.30 core, almost all
the Mark X jobs. Nearly every waste found was one bug in several places: **derived data is rebuilt because something
might have changed, not because something it reads changed.**
- track pages rebuilt every ~5 min: their stamp held `placed_at` (a time), not what the page shows (fixed v10.55:
  `moved_at`); 7 tracks re-placed each time though each gets answers in only 16-48 of 288 five-minute slots a day;
- the `check` planner's skip never fires: it stamps whole `posts` / `mx_readings`, which change every minute, while
  it reads ~10k story members (8.96 s a pass to rebuild 2,526 questions, all asked);
- the 20 hot entity pages rebuilt after every decision run (66 a day, ~55 s each time): keyed by the run, not by
  what changed for the entity;
- the entity pool's index (434k entities) rebuilt in Python every run (8.2 s CPU after v10.55's regex fix);
- the jobs' "is it stale?" look every 30 s re-read 12 weeks of brief inputs per track (11.6% of insight-db).
Behind it: **at least 7 separate change-detection mechanisms**, each feature its own (kept_pages stamps with
strict/loose/until/run/code, unchanged.py table stamps, kept_input_changes, mx_track_changes, mx_table_changes,
plan_marks, decide's incremental memo). Inventory: below.

## Principles
1. **A stamp is content, never time.** It hashes (or sequences) what the output reads; never now(), placed_at, a run
   id, an `until` unless the output itself shows the clock.
2. **Change is tracked per key, not per table.** A write logs which keys changed (post, entity, track, story); a
   derived view declares its inputs as (table, key function) and rebuilds only the keys whose inputs moved.
3. **Build twice, same bytes.** Every kept page and stored output is deterministic: total ORDER BYs, no set order
   into output. Tested; it is also what makes every optimization provable.
4. **Indexes live in Postgres.** What Postgres can index (trigram, squash keys) is not rebuilt in Python each run.
5. **Every optimization is proven on the real copy** (`scripts/realdata-compare.py`): base vs working tree,
   deterministic, equal (or the differences named and explained), timed.
6. **Budgets are tests.** Query counts on hot paths, CPU and memory per job (checks/resources.py), compared with
   production after each deploy (scripts/compare-statements.py).

## Phases
| Phase | What | Gate |
|---|---|---|
| 1 | realdata-compare tool and probes; determinism test harness; nondeterminism fixes; query-count tests | each page deterministic on the copy |
| 2 | one key-level change log + view declarations; migrate tracks, then entity pages, then planners; retire the old mechanisms one by one | each migrated view equal on the copy, rebuilds counted before/after |
| 3 | the entity pool's candidate search in Postgres (pg_trgm / squash indexes), no per-run Python index | candidates equal on the copy; CPU and memory measured |
| 4 | split the big modules (identity, entity_views, tracks, decide) along the seams 2-3 make | no behaviour change (compare) |

## Done (v10.55, proven on the 2026-11-27 copy)
- jobs.Missing: a kept view's staleness is asked only when the scheduler reaches it and it may start.
- track_brief.inputs_weeks: all weeks of a track in 3 reads: 84/84 stamps identical, due() 2.80 -> 0.36 s.
- mx_track_places_state.moved_at (0188): a placement that changed nothing keeps the page stamp.
- names: patterns compiled once, makers' patterns memoized (16,384; 4.6 MB measured): 11.8M calls identical, entity
  index build 10.6 -> 8.2 s CPU.
- entity pages: published ends read in one go and once a page (30 reads -> 1-2 in the test); determinism fixes
  (context term order, highlight order, `_examples` DISTINCT ON order): 20/20 pages identical build to build.
- url_normalization: bounded cache (8,192; 3.66 MB measured).
Measured and rejected: full-scan table stamps (posts 3.3 GB stamps in 0.09 s); batching `check`'s add() (the cost
is building the questions, not adding them).

## Where the current architecture fails, and why (learned 2026-11-28, each from a measurement)
1. **Freshness is decided by clocks and polls, not by changes.** Nine mechanisms; only `mx_post_stamps` and
   `mx_track_changes` (and `mx_word_days_dirty`) know *which key* changed. The rest are whole-table aggregates,
   global hashes or times (`placed_at`, `until`, run ids, `computed_at`, an hour bucket). A whole-table signal on a
   table that changes every minute is the same as no signal: the `check` planner never skipped; `posts` moving made
   `unread` and the entity list rebuild on every ingestion transaction. *Why it happened:* each feature added its
   own cache with the inputs it could name cheaply at the time; nothing made "what does this read, by key" a
   declaration.
2. **Global parts in per-key stamps.** The entity page's stamp holds the story job's `computed_at`, the global
   `owner_marks` and samples: every story run invalidates all ~300 kept entity pages; the jobs then rebuild the 20
   most opened after every decision run (~55 s, 66 runs a day). One global part makes a per-key cache a global one.
3. **"Is it stale?" costs as much as building.** Each view's `missing()` recomputes its full stamp on every 30 s look
   (the briefs' 12 weeks x tracks were 11.6% of insight-db). A change log read by sequence would make the look O(changes).
4. **Process-per-job with no memory of its own work.** Isolation is right (memory, kills), but everything a job
   derived is thrown away: the 434k-entity index is rebuilt every decision run (8.2 s CPU); planners re-render every
   question to find they were all asked. What lasts between runs must live in Postgres (indexes, per-key stamps),
   not in a Python process.
5. **Hidden order.** 17+ places let row order or Python set order reach output (no ORDER BY, ties on time or length,
   DISTINCT ON without a deciding order). The deployed code built 4 of 89 kept pages differently on two builds of
   the same data, and decide's tie-breaks pick story ids and question sides by input order. Non-determinism makes
   every cache look stale and every optimization unprovable.
6. **Implicit invariants, no budgets.** Nothing failed when a page went to 2,800 reads, or a planner to 10k renders,
   or a cached function stopped seeing a rule change (the URL cache; caught only by test_stamps).
7. **Big modules, many paths.** identity.py ~4,400 lines; entity pages reachable by three paths (kept, behind, live);
   kept_pages with strict/loose/until/run/code/behind/any_code. Each knob was right locally; together nobody can
   say what a page depends on.

## Practices (what to do instead)
- **Declare inputs by key; log changes by key.** `mx_changes(seq, tbl, key, origin)` by statement triggers with a key
  per table; a view = (inputs as (tbl, key function), code modules, clock); its stamp = the inputs' max seqs. The
  existing per-key logs (`mx_post_stamps`, `mx_track_changes`) are the model; fold the rest into it view by view.
- **No time in a stamp.** Time goes in an explicit `clock(key, now) -> next change` only when the output shows the
  clock (a "2 h ago", a window edge); everything else is content.
- **No global part in a per-key stamp.** A global input (owner marks, samples) becomes keyed (which entity the mark
  is on) or leaves the page.
- **Dispatch from the log, don't poll the views.** A cursor per view: keys changed since its last seq -> rebuild those.
- **Total order everywhere output is made.** Every ORDER BY ends in a unique key; Python sorts end in an id; never
  iterate a set into output. A build-twice test per page (realdata-compare checks it on real data).
- **Memoize only pure functions of fixed rules,** bounded, memory measured, with a `cache_clear` for tests.
- **Batch by default.** Lazy reads expose `want(keys)`; a loop that asks per key is a bug (query-count tests).
- **Prove on real data, every time.** `scripts/realdata-compare.py PROBE` (base vs working tree, deterministic, equal,
  timed; `--temp` for probes that need temp tables); differences must be named and explained, never waved through.
- **Budgets are tests;** production is the final check (compare-statements after each deploy).

## Phase 2 design (from the entity-page experiment, 2026-11-28)
Measured on the copy, the last 66 decision runs (one day):
- the 20 hot entity pages are rebuilt after every run: 1,320 builds a day, ~55 s each time, 1-4 MB each written
  (~2.6 GB a day of kept-page writes);
- what really moved for them: story memberships of their posts in 0-8 runs each (41 in all), new mentions in 0-27
  minutes each (187 in all); 5 of the 20 (Arch Linux, Brave, GrapheneOS, SUSE Linux, Signal) never changed;
  so at most ~230 builds were needed, ~80% fewer;
- one entity page reads **36 tables** (mx_entities 902 reads, mentions, readings, story posts, connections, surges,
  roundups, addresses, track things, samples, settings, ...).
Lesson: **dependencies can't be listed by hand.** Today's entity stamp shows what happens when they are: the parts
that were hard to key became global (story job computed_at, owner marks, samples) and the run id stands in for
"anything the run wrote", so every page is stale every run.

Design: **read sets, captured, not declared.**
1. *Keyed accessors.* Reads of the high-churn tables (posts, mentions, readings, story posts, connections, surges,
   news rows, track places) go through accessor functions that know their keys (`mentions_of(entity_ids)`,
   `memberships_of(post_ids)`, ...). Each records (input, keys) into the active build's read set. This is also the
   maintainability win: one place per table that knows how it is read, instead of SQL spread over 30 modules.
2. *Change log by key.* Statement triggers on those tables append (input, key, seq) to one log (`mx_changes`); the
   slow tables (settings, guides, sources) log at table level. The existing per-key logs (mx_post_stamps,
   mx_track_changes, mx_word_days_dirty) fold into it.
3. *A view row keeps its read set's high-water seq.* Stale iff a logged change after it touches a key it read
   (one indexed EXISTS). No run ids, no clocks, no global parts; `until` only for what the page shows of the clock.
4. *Dispatch from the log.* The jobs read the log since their cursor and rebuild the views whose read sets it
   touches, most opened first; nothing polls a view's full stamp.
5. *Proof per view:* during migration each view keeps both stamps for a while and the jobs log every disagreement
   (old says stale, new says fresh -> a missed dependency) before the old one is removed.
First slice: entity pages (the measured 80%). Second: track pages and briefs (per track x week).

## Inventory of change mechanisms (code study 2026-11-28)
| view | mechanism | real inputs (table: key) | time parts |
|---|---|---|---|
| news | kept_pages, run_id | mx_news: run; news_stories/posts: window; sections; headline tasks; owner tables (global); reads | run id, 48 h window, reads' hour, NEWS_DAYS |
| track page | kept_pages + mx_track_changes | mx_tracks, labels, probes, source_folders, mx_track_places, subtopics: track family | KEPT_LAG, REFRESH_GAP, moved_at |
| track_brief | kept_pages | thing reports/things: track x week; brief asks: track x week | week end, KEPT_LAG; loose borrowed from the track page |
| entity | kept_pages, run_id, behind | mentions: entity members; owner_marks, samples, story computed_at: **global** | run id, `_until`, computed_at |
| entities / queue | kept_pages | mention sets, queue (global); posts, reads (whole input) | midnight, KEPT_LAG |
| unread | kept_input_changes | posts, reads, stories, parts, folders: whole input | none, churns constantly |
| main_source / anatomy | kept_pages | sources (full md5) / folders | KEPT_FOR, code key |
| planners check/cite | unchanged.py | posts... (whole), mx_tasks[kind] | window days |
| planner marks | mx_post_stamps | per post | none |
| decide | incremental memo | posts per post; mx_tasks/mx_calls (full scan); NEWS_TABLES | nightly, run id |
| track placements | mx_track_changes | per track | 300 s gap |
| subtopics | subtopics_hash | per track (after a full in_track) | none |
Also: kept_pages.code_stamp hashes every .py file (any deploy invalidates every page); mx_table_changes (mx_tasks
only); news_rank.stamp's hour bucket; handles' per-post scan stamps; mx_counts_delta (a delta log).

## Open
- Temp tables on the read-only copy: decide's "questions and decisions" stage (54 s a run) can't be profiled without
  them (load() makes one). Owner's call (the copy rule says no temp tables).
