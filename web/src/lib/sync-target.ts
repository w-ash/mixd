import type {
  ImportMode,
  SyncKind,
  SyncTargetSchema,
} from "#/api/generated/model";
import { getConnectorLabel } from "#/lib/connector-brand";

/** The words of a sync card, by what the sync moves. */
export const SYNC_KIND_COPY: Record<
  SyncKind,
  { action: string; describe: (service: string) => string }
> = {
  plays: {
    action: "Import",
    describe: (service) => `Bring what you played on ${service} into mixd.`,
  },
  likes: {
    action: "Import",
    describe: (service) =>
      `Bring the songs you like on ${service} into your library, rated Yah or better.`,
  },
  likes_export: {
    action: "Update likes",
    describe: (service) =>
      `Keep your likes on ${service} in step with your ratings.`,
  },
  playlist_rules: {
    action: "Run now",
    describe: (service) =>
      `Rate and tag what you add to these playlists on ${service}.`,
  },
};

/** The words for how far an import of plays reads. */
export const IMPORT_MODE_COPY: Record<
  ImportMode,
  { label: string; describe: string }
> = {
  incremental: {
    label: "Since last import",
    describe: "Everything new since your last import",
  },
  full: {
    label: "Full",
    describe: "Complete listening history (may be slow)",
  },
  file: { label: "File", describe: "An export file that you upload" },
};

/** A reason that a sync can't run, and how to render it. */
export interface SyncTargetBlock {
  text: string;
  className: string;
}

/**
 * What blocks a sync, said as the action that unblocks it, or null.
 *
 * The verdict is the one that the run route refuses with, so a card that renders
 * as runnable is never refused. `action` is the word on the card's own button.
 */
export function syncTargetBlock(
  target: SyncTargetSchema,
  action: string,
): SyncTargetBlock | null {
  const label = getConnectorLabel(target.service);
  const verb = action.toLowerCase();
  switch (target.connection) {
    case "usable":
      return null;
    case "not_connected":
      return {
        text: `Connect ${label} in Integrations to ${verb}.`,
        className: "text-text-faint",
      };
    case "reconnect":
      return {
        text: `Reconnect ${label} in Integrations to ${verb}.`,
        className: "text-status-expired",
      };
    case "scope_missing":
      return {
        text: `Reconnect ${label} in Integrations to give the permission to ${verb}.`,
        className: "text-status-expired",
      };
  }
}
