import { pluralize } from "#/lib/pluralize";

/**
 * Shared date/time formatting utilities.
 *
 * Uses the browser's locale (undefined) for consistent behaviour across
 * the app rather than hardcoding "en-US" in some places and undefined
 * in others.
 */

/**
 * Format a moment as "Jan 1, 2025", or "\u2014" for nullish input. Pass `timeZone`
 * to read it in a specific zone rather than the browser's. A release date is not
 * a moment: use `formatReleaseDate`.
 */
export function formatDate(
  dateStr: string | Date | null | undefined,
  options?: { timeZone?: string },
): string {
  if (!dateStr) return "\u2014";
  return new Date(dateStr).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: options?.timeZone,
  });
}

/** Format a month as "Jul 2014". The full year keeps it from reading as a day. */
export function formatMonth(dateStr: string): string {
  return new Date(dateStr).toLocaleDateString(undefined, {
    month: "short",
    year: "numeric",
  });
}

/**
 * Format the days from `from` up to, but not including, `to`:
 * "Jul 7, 2014 – Jul 13, 2014", or "Jul 7, 2014" for one day.
 */
export function formatDateSpan(from: string, to: string): string {
  const first = formatDate(from);
  const last = formatDate(new Date(new Date(to).getTime() - 1));
  return first === last ? first : `${first} – ${last}`;
}

/**
 * Format a release date as "Jan 1, 1997". The API gives it as midnight UTC, which
 * west of UTC is still the day before.
 */
export function formatReleaseDate(dateStr: string): string {
  return formatDate(dateStr, { timeZone: "UTC" });
}

/** The year of a release date, for a date that can be known to the year only. */
export function formatReleaseYear(dateStr: string): string {
  return String(new Date(dateStr).getUTCFullYear());
}

/**
 * Format a date string as "Jan 1, 2025, 02:30 PM". Returns `fallback` for
 * nullish input. Pass `timeZone` (an IANA zone) to render in a specific zone
 * rather than the browser's — e.g. a schedule's own timezone.
 */
export function formatDateTime(
  dateStr: string | null | undefined,
  options?: { fallback?: string; timeZone?: string },
): string {
  if (!dateStr) return options?.fallback ?? "Never";
  return new Date(dateStr).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: options?.timeZone,
  });
}

/** Format a time of day as "14:02" (locale clock). */
export function formatTimeOfDay(dateStr: string): string {
  return new Date(dateStr).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Decode HTML entities (e.g. `&#x27;` → `'`). Spotify returns HTML-encoded descriptions. */
const HTML_ENTITIES: Record<string, string> = {
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&quot;": '"',
  "&#39;": "'",
  "&#x27;": "'",
  "&#x2F;": "/",
};
const ENTITY_RE = /&(?:amp|lt|gt|quot|#39|#x27|#x2F);/g;

export function decodeHtmlEntities(text: string): string {
  return text.replace(ENTITY_RE, (match) => HTML_ENTITIES[match] ?? match);
}

/**
 * The browser's IANA timezone. Falls back to UTC so an absent or exotic
 * `Intl` value degrades to a valid zone rather than an empty string.
 */
export function browserTimezone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

/** Format a number with locale-aware thousand separators (e.g. 1,234). */
export function formatCount(n: number): string {
  return n.toLocaleString();
}

/** Convert a snake_case metric name to Title Case (e.g. "lastfm_user_playcount" → "Lastfm User Playcount"). */
export function formatMetricHeader(name: string): string {
  return name.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

/** Format a metric cell value — numbers get locale formatting, nullish → "—", rest as-is. */
export function formatMetricValue(value: unknown): string {
  if (value == null) return "\u2014";
  if (typeof value === "number") return formatCount(value);
  return String(value);
}

/** Join artist names from an array of `{ name }` objects. */
export function formatArtists(artists: Array<{ name: string }>): string {
  return artists.map((a) => a.name).join(", ");
}

/** Join a list into prose with a conjunction: ["a","b","c"] → "a, b, and c". */
export function formatList(
  items: string[],
  type: "conjunction" | "disjunction" = "conjunction",
): string {
  return new Intl.ListFormat(undefined, { type, style: "long" }).format(items);
}

/** Format milliseconds as a human-readable total duration ("2 hr 15 min"). */
export function formatTotalDuration(ms: number): string {
  if (ms <= 0) return "0 min";
  const totalMinutes = Math.round(ms / 60_000);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours === 0) return `${minutes} min`;
  if (minutes === 0) return `${hours} hr`;
  return `${hours} hr ${minutes} min`;
}

/** Format milliseconds as "m:ss". Returns "\u2014" for nullish input. */
export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return "\u2014";
  const totalSec = Math.round(ms / 1000);
  const min = Math.floor(totalSec / 60);
  const sec = totalSec % 60;
  return `${min}:${String(sec).padStart(2, "0")}`;
}

/** Format a date as a relative time string ("3m ago", "2h ago", "5d ago"). Falls back to formatDate for older dates. */
export function formatRelativeTime(
  dateStr: string | null | undefined,
  fallback = "never",
): string {
  if (!dateStr) return fallback;
  const date = new Date(dateStr);
  const now = new Date();
  const diffMs = now.getTime() - date.getTime();
  const diffMins = Math.floor(diffMs / 60_000);
  if (diffMins < 1) return "just now";
  if (diffMins < 60) return `${diffMins}m ago`;
  const diffHours = Math.floor(diffMins / 60);
  if (diffHours < 24) return `${diffHours}h ago`;
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays < 7) return `${diffDays}d ago`;
  return formatDate(dateStr);
}

/** Like formatRelativeTime but accepts elapsed milliseconds and renders
 *  second-resolution output ("12s ago"). For live freshness pills where
 *  the input is a wall-clock delta, not a stored timestamp. */
export function formatElapsed(elapsedMs: number): string {
  const s = Math.max(0, Math.floor(elapsedMs / 1000));
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  return `${Math.floor(m / 60)}h ago`;
}

/** Names one track by its title, and more by their number: "3 tracks". */
export function tracksLabel(tracks: readonly { title: string }[]): string {
  return tracks.length === 1
    ? tracks[0].title
    : pluralize(tracks.length, "track");
}
