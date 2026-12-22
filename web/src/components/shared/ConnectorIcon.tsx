import { connectorBrand } from "#/lib/connector-brand";
import { cn } from "#/lib/utils";

interface ConnectorIconProps {
  /** Backend-sourced connector identifier, e.g. ``"spotify"``. */
  name: string;
  /** Hide the text label — show icon only. */
  labelHidden?: boolean;
}

export function ConnectorIcon({
  name,
  labelHidden = false,
}: ConnectorIconProps) {
  const brand = connectorBrand[name];
  if (!brand) return null;

  return (
    <span
      className={`inline-flex items-center gap-2 font-display text-sm font-medium ${brand.textColor}`}
      {...(labelHidden ? { "aria-hidden": true } : { title: brand.label })}
    >
      <brand.logo className={`size-4 shrink-0 ${brand.iconColor}`} />
      {!labelHidden && brand.label}
    </span>
  );
}

interface ConnectorIconsProps extends Pick<ConnectorIconProps, "labelHidden"> {
  names: readonly string[];
  className?: string;
}

/** The services that know one track or artist, side by side. */
export function ConnectorIcons({
  names,
  labelHidden,
  className,
}: ConnectorIconsProps) {
  return (
    <span className={cn("flex gap-1", className)}>
      {names.map((name) => (
        <ConnectorIcon key={name} name={name} labelHidden={labelHidden} />
      ))}
    </span>
  );
}
