/** The Library asks twice: for its rows, and how many more are outside it. */
export const asksOutsideLibrary = (request: Request): boolean =>
  new URL(request.url).searchParams.get("library") === "out";
