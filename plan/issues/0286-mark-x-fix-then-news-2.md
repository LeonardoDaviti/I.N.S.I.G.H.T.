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

## Owner 2026-11-29
- "Mark X pages news tab will be moved in our main feeds news tab": one News, Mark X's, in the reader's News tab
  (scopes, unread, read marking, Later kept); the Mark X page keeps no second News.
- "lets do it": build and merge News 2.0 (Part 1 rest + Part 2) on main.
- Reader bugs to fix (owner: "I have same issues as you had as reader"), seen 2026-11-29 on production:
  1. one story in two rows: "OpenAI countersues Apple…" (Daring Fireball, 9to5Mac, Engadget, TechCrunch) and
     "…alleging it stole trade secrets" (The Information, Guardian);
  2. one post in two rows: badlogicgames in both "Michael Nielsen takes down his neural nets book" rows;
  3. old rows above today's in the personal order (Nov 23-25 on top; the first Nov 28 row 10th);
  4. a post's title as the row's headline ("GLM-5.4 is now available to all GLM Coding Plan users.");
  5. "2 voices" with one post listed (the second voice a repost): "AMD publishes two new kernels…";
  6. one story split: "Claude did worse on kernel task when told no one was watching" apart from the
     Anthropic hidden-safeguards ("sabotage") row;
  7. a saved page leading a row ("Saved" as the source);
  8. a source shown as its address ("https://www.anthro…");
  9. a release headline over follow-up developments ("…Fable 5.2 and Mythos 5.2 with faster, cheaper generation").
- Sources added 2026-11-29: the three "Unprompted" YouTube channels (@UnpromptedPod, @truly_unprompted,
  @unpromptedExplained) and Unbounce's "Unprompted: AI, Marketing and You" playlist feed (the YouTube reader warns
  "Invalid YouTube RSS URL" for a playlist feed but read 2 posts: check). madrodot.blog skipped (no such host).

## v10.57 (built 2026-11-29, each step proven on the 2026-11-27 copy)
- Notable lane after the last 48 hours (was above every part); a saved page named by its publisher (@user for a
  tweet), still leading when it is the origin (50 of 537 rows renamed; order and leads unchanged).
- Voices (owner: "of course it is b"): a tweet another source wrote is its author's one voice; a reposter is no
  voice, named on the row ("↻ reposted by @…") and with its author's voice. Mark IX's rules now count as Mark X's.
  Copy: 120 of 1,088 News rows change, 86 leave News (one tweet passed around, e.g. Clément Delangue's tweet
  retweeted by 4 accounts was "4 voices"; an owner's blog plus its own tweet is one). The grouping stamp moves:
  a regroup runs behind new posts after deploy.
- Event keys (News 2.0 layer 2): main specific subject (a named thing as it is, a model/product/software only as
  one release; half the story's posts) + kind of happening, begun within 3 days: a merge question in both passes
  (the second pass never compared two Mark IX-made stories: Inkling 2 Mini's launch in rows of 31 and 7). Copy:
  +111 merge questions (94 new, about $0.20), 2 merges from answers already given (Gemini 3.5 Flash GA 3+13,
  a TurboQuant study 3+5), every other story the same.
- Related layer (layer 3): one specific subject of any kind within the connect window is a connect question (77 in
  10 days on the copy: GTA VI's revenue and biggest launch, FISA's renewal, GPT-6.2 Astra's sketchbook result).
  Built, OFF (Config.related_keys): with it on, test_markx_units' rule "the decision run is the same without any
  unit or attach row" fails 4 of 6 runs (its connect questions differ); next: find why, then on.
- One News: the reader's News rows carry Mark X's parts (chains, came true, sources differ, retold, surging), "In
  sections" and "How Mark X built it" (the old Mark X News in place); the Mark X page's News tab points there and
  keeps back-in-the-news and the roundups. Copy: 1,088 of 1,088 rows with Mark X's parts, +0.1 s a load.
- Feed: 3+ old finds of one source in a row fold into one line ("Found 20 older posts from Stripe Newsroom ·
  published 2023 · Show").
- YouTube: a playlist's feed is read as the playlist (Unbounce's "Unprompted").
Not yet: the sabotage-kernel split (its subject "Claude" is a family: no key); placement on arrival; story-card
judging; the accuracy set.

## v10.58 (2026-11-29)
- The related layer on: test_markx_units' rule failed because main subjects were grouped by entity id, and a run
  makes its entities anew (new ids, so other stories paired each run); grouped by the entity's type and key now:
  8 of 8 runs pass. Copy against v10.57: stories identical (5,368), merge questions 9,852 -> 9,851; the related
  key: 85 connect pairs in 10 days.
