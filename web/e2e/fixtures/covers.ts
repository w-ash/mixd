/** Album covers that need no network. */

/** A sleeve that needs no network: two inks and a simple figure. */
const sleeve = (paper: string, ink: string, figure: string): string =>
  `data:image/svg+xml,${encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="${paper}"/><g fill="${ink}">${figure}</g></svg>`,
  )}`;

export const TIDES = sleeve(
  "#12343b",
  "#e1b382",
  '<circle cx="50" cy="38" r="19"/><path d="M0 62h100v4H0zM0 71h100v3H0zM0 79h100v2H0zM0 86h100v1H0z"/>',
);
export const WINDOWS = sleeve(
  "#c3423f",
  "#fde8c9",
  '<path d="M18 20h12v16H18zM44 20h12v16H44zM70 20h12v16H70zM18 46h12v16H18zM70 46h12v16H70zM44 72h12v16H44z"/>',
);
export const GRID = sleeve(
  "#efe9dc",
  "#22223b",
  '<path d="M0 100 100 0v14L14 100zM28 100 100 28v14L42 100zM56 100l44-44v14l-30 30z"/>',
);
export const MOTH = sleeve(
  "#2b2d42",
  "#d9d3c7",
  '<path d="M50 30 12 12l10 44 28-8zM50 30l38-18-10 44-28-8zM48 28h4v44h-4z"/>',
);
/** An address that answers with no image. */
export const BROKEN = "data:image/png;base64,AAAA";
