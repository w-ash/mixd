import type { ConnectorMappingSchema } from "#/api/generated/model";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { useConnectors } from "#/hooks/useConnectors";

/** A link to the song at each service that plays music. */
export function ListenOn({
  mappings,
}: {
  mappings: readonly ConnectorMappingSchema[];
}) {
  const { connectors, isLoading } = useConnectors();
  const urls = new Map(
    mappings
      .filter((m) => m.external_url)
      // The primary record comes last, so that it wins.
      .sort((a, b) => Number(a.is_primary) - Number(b.is_primary))
      .map((m) => [m.connector_name, m.external_url as string]),
  );
  const services = connectors.filter(
    (c) => c.category === "streaming" && urls.has(c.name),
  );
  if (isLoading && urls.size > 0) {
    // Keeps the row's place, so that nothing moves when it fills.
    return <div className="h-8 pointer-coarse:h-11" />;
  }
  if (services.length === 0) return null;

  return (
    <div className="flex flex-wrap items-center gap-x-4">
      <span className="text-sm text-text-muted">Listen on</span>
      {services.map(({ name, display_name }) => (
        <a
          key={name}
          href={urls.get(name)}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex h-8 items-center gap-1.5 rounded-sm font-display text-sm text-text outline-none transition-colors hover:text-primary focus-visible:ring-[3px] focus-visible:ring-ring/50 pointer-coarse:h-11"
        >
          <ConnectorIcon name={name} labelHidden />
          {display_name}
        </a>
      ))}
    </div>
  );
}
