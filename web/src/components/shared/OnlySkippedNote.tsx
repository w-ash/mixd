/** Says why a page or a section shows what no list of the library does. */
export function OnlySkippedNote({ plural = false }: { plural?: boolean }) {
  return (
    <p className="mb-6 text-sm text-text-muted">
      {plural
        ? "Only skipped, so they aren't in your Library."
        : "Only skipped, so it isn't in your Library."}
    </p>
  );
}
