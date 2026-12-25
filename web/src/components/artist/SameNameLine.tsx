import type { SameNameSchema } from "#/api/generated/model/sameNameSchema";

interface SameNameLineProps {
  /** Null when no other artist in the list has the name. */
  sameName: SameNameSchema | null | undefined;
}

/** The line under an artist's name that tells it from another with that name. */
export function SameNameLine({ sameName }: SameNameLineProps) {
  if (!sameName) return null;
  const { disambiguation, example_title: title } = sameName;
  if (!disambiguation && !title) return null;
  return (
    <span
      className="block truncate text-xs text-text-muted"
      title={disambiguation ?? `Credited on ${title}`}
    >
      {disambiguation ?? (
        <>
          Credited on <cite>{title}</cite>
        </>
      )}
    </span>
  );
}
