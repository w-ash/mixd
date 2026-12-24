/** The Library asks twice: for its rows, and how many songs were only skipped. */
export const asksForSkipped = (request: Request): boolean =>
  new URL(request.url).searchParams.get("library") === "skipped";
