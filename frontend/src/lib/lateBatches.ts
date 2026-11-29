import { lateFind } from './pageUpdate.ts';

/** At least this many old finds in a row from one source fold into one line (0286: an archive read put 20 Stripe
 *  Newsroom press releases from 2023 at the top of the newest). */
export const LATE_BATCH_MIN = 3;

export interface LateBatch { key: string; source: string; ids: string[]; from: string | null; to: string | null }

interface Row { id: string; source_id: string; source_display_name?: string; sort_at: string; published_at: string | null;
  update?: unknown }

/**
 * The runs of old finds (`lateFind`: published long before INSIGHT found them) of one source, next to each other in
 * the feed's order, LATE_BATCH_MIN or more: each its first row's id as `key`, the source, its rows' ids and the
 * years (or dates) they were published between. Rows not in a run belong to none.
 */
export function lateBatches<T extends Row>(items: readonly T[]): LateBatch[] {
  const out: LateBatch[] = [];
  let run: T[] = [];
  const close = () => {
    if (run.length >= LATE_BATCH_MIN) {
      const dates = run.map((r) => r.published_at).filter((d): d is string => Boolean(d)).sort();
      out.push({ key: run[0].id, source: run[0].source_display_name ?? '', ids: run.map((r) => r.id),
        from: dates[0] ?? null, to: dates.at(-1) ?? null });
    }
    run = [];
  };
  for (const item of items) {
    const late = lateFind(item as Parameters<typeof lateFind>[0]);
    if (late && run.length && run[0].source_id === item.source_id) run.push(item);
    else {
      close();
      if (late) run = [item];
    }
  }
  close();
  return out;
}

/** "2023" or "2022–2023": the years a batch was published in. */
export function batchYears(batch: Pick<LateBatch, 'from' | 'to'>): string {
  const a = batch.from?.slice(0, 4);
  const b = batch.to?.slice(0, 4);
  return a && b && a !== b ? `${a}–${b}` : a ?? b ?? '';
}
