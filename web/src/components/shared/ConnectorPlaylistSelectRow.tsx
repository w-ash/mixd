import type { ConnectorPlaylistBrowseSchema } from "#/api/generated/model";

import { ConnectorPlaylistSummary } from "./ConnectorPlaylistSummary";

interface ConnectorPlaylistSelectRowProps {
  playlist: ConnectorPlaylistBrowseSchema;
  onSelect: (playlist: ConnectorPlaylistBrowseSchema) => void;
}

/**
 * Single-select row of the connector playlist picker: the whole row is the
 * affordance — one click confirms this playlist. Checkbox and assignment menu
 * are import-only chrome and stay out.
 */
export function ConnectorPlaylistSelectRow({
  playlist,
  onSelect,
}: ConnectorPlaylistSelectRowProps) {
  return (
    <button
      type="button"
      onClick={() => onSelect(playlist)}
      className="block w-full border-b px-3 py-2 text-left last:border-b-0 hover:bg-accent/30"
    >
      <ConnectorPlaylistSummary playlist={playlist} />
    </button>
  );
}
