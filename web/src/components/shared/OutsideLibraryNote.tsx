/** Says why a page or a section shows what no list of the library does. */
export function OutsideLibraryNote({ plural = false }: { plural?: boolean }) {
  return (
    <p className="mb-6 text-sm text-text-muted">
      Not in your library: you haven't played, liked, rated, tagged or saved{" "}
      {plural ? "them" : "it"}.
    </p>
  );
}
