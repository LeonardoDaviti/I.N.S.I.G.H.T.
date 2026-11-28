# 0286 Mark X: fix what is broken, then News 2.0's layers

Status: **started 2026-11-28**. Owner 2026-11-28: "first lets fix problems for Mark X and then add all layers from Mark X
2.0. no tech stack updates yet." Mark IX's story logic merges into Mark X (owner: "its time to have only Mark X");
no feature is removed (0285's rule).

## What broke (measured 2026-11-28)
- v10.47 (commit 3b8da28f, "month dates": a post dated by its month alone may be any day of it) changed the story
  rules' fingerprint (grouping 625c633fd185 -> 58da7ef1f000, news 0038db5b68ef -> 98ee073c465d; checked commit by
  commit). A changed fingerprint makes the story job regroup all ~197k posts before any new one.
- The job failed within ~2 s every run (first thought: the regroup; the real cause is below). Nothing committed: no
  new post grouped since 2026-11-24 06:19 (the copy: 0 of 2,952 posts of Nov 25-27 in Mark IX stories).
- Mark X starts from Mark IX's stories (decide.load) and leaves link pairs to them, so it starved: posts in Mark X
  stories 16% (Nov 23) -> 7% (Nov 27) -> ~5% (production, Nov 28).
- Unseen for 4 days: the job recorded only "the story job failed (its log says why)"; no attention item; News still
  got Mark X rows. The release checks never run the regroup a rule change starts (a write path; the copy is read only).

## The real cause (found 2026-11-29 on the copy, temp copies shadowing the tables the job writes)
- Not the rule change. The story job's first step reads new posts' links (fill_links, LINKS_BATCH 500 posts a
  transaction). Post 5c5c39df (RSS, fetched 2026-11-24 06:28:06, nine minutes after the last good run) holds a
  2,712-byte newsletter click-tracking link (ablink.editorial.theguardian.com/ss/c/u001.…): random, so not
  compressed, past a btree row's 2,704 bytes: `ProgramLimitExceeded ... index "post_links_pkey"`. The batch failed
  every run within ~2 s, so the job never reached its queue or the rule change (which works on the copy: its first
  step 15 s, with production's post_links triggers too).
- Fixed: a link over LINK_MAX_BYTES (2,048) is no join link (6 of 1.1M links on the copy, none shared by two
  posts; post_refs, keyed by md5, still holds the address), logged; one post's failure is its own (a savepoint a
  post). On the copy: the 240 stuck posts read in 1.3 s.
- The class, for later (schema, not stack): 10 btree indexes on raw addresses (post_links x3, post_edges x2,
  classics, classic_hidden, posts.normalized_url); post_refs' md5 unique + hash index is the safe form.

## Part 1: fix Mark X (in this order)
1. **Failures say why, in the app.** A job's error (type, message, where) is kept in mx_jobs.last; a Mark X job
   failing 2 runs in a row is an "act" item in Needs attention with its error, its last good run and next try; News
   shows "stories stopped grouping at <time>" while the story job fails.
2. **A rule change never stops new posts.** New posts are grouped by the current rules first; the regroup of old
   posts runs behind them in its own transaction, and its failure is recorded without failing the batches.
3. **The rule layer inside Mark X** (merge slice 1): Mark X's decision run reads the rule joins (link, quote, thread,
   copy, address) of the posts it groups itself (story_rules.grouping is pure), not only Mark IX's stored stories.
   Proof on the copy: up to Nov 24 identical to Mark IX's stored stories; Nov 25-27 grouped again (rate measured).
4. **Grouping health:** the day's share of posts in stories against the usual, an attention item when it falls.
5. Missed posts since Nov 24 grouped (owner: "of course they should be returned").

## Part 2: News 2.0 layers (after Part 1)
1. Certain joins (Mark IX's rules, now Mark X's first layer).
2. Event keys from the readings Mark X already makes (actor, action, object, date): one event in any language.
3. Related, not same: reactions, developments, follow-ups as their own links.
4. Candidates narrowed by entity and time (no new stack: what Postgres and the stored vectors already give).
5. Haiku judges a post against a story's card, not post pairs.
6. Placement on arrival; a rule change built alongside and swapped.
7. Grouping accuracy per release on a frozen labeled set (right / wrong / missed, exact rows).

Merge slices after Part 2's first layers: Mark X's own join records; the 27 readers of Mark IX's tables moved one at
a time (compare); News from Mark X rows only (one voice count); Classics and Discover counts; Mark IX's job stops.
