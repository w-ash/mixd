import { formatCount } from "#/lib/format";

interface PlaylistMetaProps {
  /** Connector-reported owner; "Unknown" when the connector omits it. */
  owner: string | null | undefined;
  /** Null when the service doesn't say. */
  trackCount: number | null;
}

/**
 * Secondary line of a connector playlist row: owner and track count.
 *
 * Renders as an inline element so it is valid inside both the `<button>` of
 * select mode and the `<label>` of import mode.
 */
export function PlaylistMeta({ owner, trackCount }: PlaylistMetaProps) {
  return (
    <span className="block truncate text-xs text-text-muted">
      {owner ?? "Unknown"}
      {trackCount !== null && (
        <>
          {" · "}
          <span className="tabular-nums">{formatCount(trackCount)}</span> tracks
        </>
      )}
    </span>
  );
}
