/**
 * Sync status configuration — shared across playlist list and detail views.
 * A `settled` status needs no attention, so a dense list may show only its icon.
 */

export const syncStatusConfig = {
  synced: { label: "Synced", settled: true },
  syncing: { label: "Syncing\u2026", settled: false },
  error: { label: "Sync failed", settled: false },
  never_synced: { label: "Never synced", settled: true },
} as const;

export type SyncStatusKey = keyof typeof syncStatusConfig;

/** Get the status config for a sync status string. Falls back to never_synced for unknown values. */
export function getSyncStatusConfig(status: string) {
  return (
    syncStatusConfig[status as SyncStatusKey] ?? syncStatusConfig.never_synced
  );
}

/** Format last sync results as a compact string: "+12 added · -3 removed".
 *
 * Unmatched tracks (no connector match) are surfaced separately as a gold
 * `UnmatchedBadge`, not folded into this neutral added/removed summary.
 */
export function formatSyncResults(
  added: number | null | undefined,
  removed: number | null | undefined,
): string | null {
  const parts: string[] = [];
  if (added != null && added > 0) parts.push(`+${added} added`);
  if (removed != null && removed > 0) parts.push(`-${removed} removed`);
  return parts.length > 0 ? parts.join(" · ") : null;
}
