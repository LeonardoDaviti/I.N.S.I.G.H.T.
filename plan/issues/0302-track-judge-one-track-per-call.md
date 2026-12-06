# 0302 Track judge: one track per call

Status: built v10.67 (2026-12-07), not deployed. From the 2026-12-05 production review (A1, E "Track judge").

## Problem

The track judge answered some posts against another track's description. A security track's question about a
hardware maker's breach was answered "not a DIY or local AI build for the <3D projects track>". In a sample of 179
of that track's `out` verdicts since November, 48 named the wrong track; about 330 of its 1,239 outs are estimated
wrong. A wrong `out` keeps a post out of its track, and a wrong blind-check `out` blocks a join.

**Cause: worker batching.**
- The worker asks 10 track questions a call (`PER_CALL` track=10).
- A lease groups tasks by (kind, guide) only, and the server orders them by rank and age, so tracks interleave.
- One call held questions of up to 7 tracks, each with its own `TRACK:` header, and Haiku answered some items
  against a neighbour's header.
- The existing "never two of one post in a call" rule (`api.POST_KINDS`, the worker's `split_calls`) had no entry
  for `track`.
- Validation tied nothing in an `out` answer to its own header, so wrong-track outs passed.
- It started 11-23/24, when the security track, sub-tracks and track-v3 arrived (posts asked for every track at once).

## What was built

1. **One group per call.**
   - `/work` gives each task of a grouped kind a `group` (`api.GROUP_KINDS`: `track` → its `b`, the track's
     folder id; the judge, the blind check and a scout's test reads alike).
   - The worker's `split_calls` puts a task only in a call whose tasks share its group (and, as before, none of its
     post). The rule is general: any kind listed in `GROUP_KINDS` is split the same way.
   - An older server sends no `group`: every task is in the one `None` group, as before.
2. **The echo guard** (a detector, the way judge-read-v2's `post_quote` is).
   - New guides **track-v4** (the judge) and **track-check-v3** (the blind check). Their schema (`TRACK_SCHEMA_V4`)
     is track-v3's with a first field `track`: the name on the question's own `TRACK:` line, copied.
   - `validate._track_v4` refuses an answer whose `track` is not that name (case, spacing and punctuation aside),
     then runs track-v3's checks.
   - New guide ids were needed: `repo.add_task` dedups on (kind, guide, input), so re-asking under track-v3 would
     return the same wrong answer.
   - The old guides keep answering their open questions (`schemas.GUIDE_VARIANTS` track-v3 and track-check-v2,
     `validate.GUIDE_CHECKS`). A blind check under any check guide (`tracks.CHECK_GUIDES`) is filled as a check.
3. **The re-ask** (data repair `reask_track_outs`, v10.67, on Operations).
   - Every current-version judge `out` and blind-check `out` answered since 2026-11-23, of every track (a rest
     sub-track asks nothing and is skipped; a post the owner labelled is skipped), is asked again under the new
     guide: outs only, newest first, at most `REPAIR_MAX` a run (a second run from Operations takes the rest).
   - Its tasks get priority `REPAIR_PRIORITY` + age: after new posts' questions, before the history pass.
   - The planners' open-task caps (`TASKS_PER_RUN`, `CHECK_OPEN`) do not count them (`REPAIR_PRIORITY` band), so
     the repair neither starves nor is starved by new posts. `_reask`'s order (ins first) and cap (300 a track a day)
     do not apply to it.
   - **The old verdict stays until the new answer arrives.** A judge row's task becomes the new one, the old goes to
     `asked_before`, and `_fill` replaces the verdict only on the new task's first valid answer. A check row's
     `check_task_id` becomes the new one, and `_fill_check` replaces the check only when the new task settles. No row
     is deleted.
   - The daily re-ask guard (holds.py) applies as to any planner: past the allowance a task is born held, leased
     after every other, never dropped.
4. **The guide change itself** re-asks as any guide change does: `_reask` re-asks older-guide verdicts of the last 90
   days (ins first, 300 a track a day), and `plan_checks` re-checks joins an older check guide let in.

## Measured

- A test reproduces the bleed: a lease of two tracks' questions, interleaved, becomes calls of one track each
  (scripts/tests/test_markx_worker.py).
- The validator refuses a track-v4 / track-check-v3 answer that names another track
  (insight_core.tests.test_track_judge_0302).
- On prod after the deploy: count the repair's re-asked outs that came back `in`, and sample the new outs' `why`
  for another track's name (expected 0: the guard refuses them).

## Workers

- An old worker against the new server: it ignores `group` and may still mix tracks in a call. The echo guard
  refuses a wrong-track answer (asked again, failed at the second refusal), so mixed calls cost retries, not wrong
  verdicts. Restart the worker to stop the mixing.
- A new worker against an old server: no `group` is sent, so it splits as before.

## Out of scope / later

- Clustering a lease by track on the server (fewer, fuller calls). Measure the calls a lease makes first.
- Track outs before 2026-11-23 are left to `_reask`'s normal guide-change pass.
