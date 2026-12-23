import { Link } from "react-router";

import { ConnectorListItem } from "#/components/shared/ConnectorListItem";
import { DetailField, DetailSection } from "#/components/shared/detail";
import {
  MatchMethodBadge,
  OpenMappingLink,
  PrimaryBadge,
} from "#/components/shared/MappingBadges";

/** One service's record of an artist or an album. */
interface ServiceRecord {
  connector_name: string;
  identifier: string;
  /** The service's own name for it. */
  name: string;
  is_primary?: boolean;
  match_method?: string | null;
  external_url?: string | null;
}

/** The Import Center run that looks each kind up. */
const ENRICHMENT = { artist: "Enrich Artists", album: "Enrich Albums" };

interface ConnectorMappingsSectionProps {
  records: readonly ServiceRecord[];
  /** What the page shows. */
  noun: keyof typeof ENRICHMENT;
}

/** The services that know an artist or an album, one row for each record. */
export function ConnectorMappingsSection({
  records,
  noun,
}: ConnectorMappingsSectionProps) {
  return (
    <DetailSection title="Connectors">
      {records.length === 0 ? (
        <div className="space-y-1">
          <p className="text-sm text-text-muted">
            Not mapped on any service yet.
          </p>
          <p className="text-xs text-text-faint">
            Run{" "}
            <Link
              to="/settings/sync"
              className="text-text-muted underline underline-offset-2 transition-colors hover:text-primary"
            >
              {ENRICHMENT[noun]}
            </Link>{" "}
            from the Import Center to look this {noun} up on MusicBrainz.
          </p>
        </div>
      ) : (
        <div className="space-y-2">
          {records.map((record) => (
            <ConnectorListItem
              key={`${record.connector_name}-${record.identifier}`}
              connectorName={record.connector_name}
              muted={!record.is_primary}
              aligned
              actions={
                record.external_url ? (
                  <OpenMappingLink url={record.external_url} />
                ) : undefined
              }
            >
              <span className="text-sm font-medium text-text">
                {record.name}
              </span>
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                {record.is_primary && <PrimaryBadge />}
                {record.match_method && (
                  <MatchMethodBadge method={record.match_method} />
                )}
              </div>
            </ConnectorListItem>
          ))}
        </div>
      )}
    </DetailSection>
  );
}

/** The MusicBrainz id of an artist or an album, linked to its page there. */
export function MusicBrainzField({
  entity,
  mbid,
}: {
  entity: "artist" | "release-group";
  mbid: string | null | undefined;
}) {
  return (
    <DetailField label="MusicBrainz">
      {mbid ? (
        <a
          href={`https://musicbrainz.org/${entity}/${mbid}`}
          target="_blank"
          rel="noopener noreferrer"
          className="font-mono text-xs text-text transition-colors hover:text-primary"
        >
          {mbid}
        </a>
      ) : (
        "—"
      )}
    </DetailField>
  );
}
