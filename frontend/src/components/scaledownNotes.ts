/* The ScaleDown panel's pure decisions — which notes fit on a dashboard, and
   in what order they read. No React in here so node --test can argue with all
   of it directly. */

import type { ScaleDownNote } from "../api/scaledown";

/* A dashboard is read at a glance, not scrolled: three notes are the most
   that stays glanceable on a Raspberry Pi's screen. The rest stay in the
   notes file, which is where a full read belongs. */
export const NOTE_LIMIT = 3;

/** The newest notes the research loop has written. It appends, so the file's
    tail is the news; reversed so the newest reads first. */
export function latestNotes(notes: readonly ScaleDownNote[]): ScaleDownNote[] {
  return notes.slice(-NOTE_LIMIT).reverse();
}
