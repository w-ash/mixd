import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { PlaybackAction } from "#/api/generated/model/playbackAction";
import type { PlayingItemSchema } from "#/api/generated/model/playingItemSchema";

/** What the service said, and when. */
export interface Playing {
  answer: NowPlayingSchema;
  /** Epoch milliseconds at which the answer arrived. */
  readAt: number;
}

/** Tells one item from the next. Only a song has an id. */
export const itemKey = (item: PlayingItemSchema | null): string =>
  JSON.stringify(item && [item.kind, item.song_id, item.title, item.artists]);

/** Where the item stands at `now`, counted on from the answer while it plays. */
export function positionAt(
  { answer: { state, progress_ms, item }, readAt }: Playing,
  now: number,
): number | null {
  if (progress_ms === null) return null;
  const passed = state === "playing" ? Math.max(0, now - readAt) : 0;
  return Math.min(progress_ms + passed, item?.duration_ms ?? Infinity);
}

/** The answer as it is when an action works. Nobody knows what a skip brings. */
export function afterAction(
  playing: Playing,
  action: Exclude<PlaybackAction, "next" | "previous">,
  now: number,
  positionMs: number | null = positionAt(playing, now),
): NowPlayingSchema {
  const { answer } = playing;
  const state = { pause: "paused", resume: "playing", seek: answer.state }[
    action
  ] as NowPlayingSchema["state"];
  // What a service blocks depends on the state, so the next answer has to say it.
  const blocked_actions = answer.blocked_actions.filter(
    (blocked) =>
      state === answer.state || (blocked !== "pause" && blocked !== "resume"),
  );
  return {
    ...answer,
    state,
    blocked_actions,
    progress_ms: positionMs,
    // A wait counts from the answer that asked for it, not from this one.
    message: null,
    retry_after_seconds: null,
  };
}

const FOLDED_KEY = "mixd:nowPlayingFolded";

/** Whether the user folded the bar on an earlier visit. */
export function getStoredFolded(): boolean {
  try {
    return localStorage.getItem(FOLDED_KEY) === "true";
  } catch {
    // Storage is unavailable, so the bar starts open.
    return false;
  }
}

export function storeFolded(isFolded: boolean): void {
  try {
    localStorage.setItem(FOLDED_KEY, String(isFolded));
  } catch {
    // The choice holds until the page is loaded again.
  }
}
