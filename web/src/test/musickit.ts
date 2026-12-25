import { vi } from "vitest";

/**
 * Install a `window.MusicKit` mock (the loader's sync guard picks it up,
 * so the CDN script is never touched in tests).
 *
 * Callers own cleanup: reset `window.MusicKit = undefined` in `afterEach`.
 */
export function mockMusicKit(authorize = vi.fn().mockResolvedValue("mut-123")) {
  const configure = vi.fn().mockResolvedValue(undefined);
  window.MusicKit = {
    configure,
    getInstance: () => ({ authorize, isAuthorized: false }),
  };
  return { configure, authorize };
}

/** Where MusicKit keeps the sign-in of a visitor, between visits too. */
export const MUSICKIT_TOKEN_KEY = "music.ab12cd34.media-user-token";

/**
 * Install a MusicKit that remembers a sign-in as Apple's does: `configure()` reads
 * it from this browser, and `authorize()` gives it back without asking anybody.
 * Only without one it opens Apple's sheet, where each sign-in gives the next of
 * `tokens`.
 */
export function installRememberingMusicKit(...tokens: string[]) {
  let token: string | null = null;
  const revoked: string[] = [];
  const instance = {
    get isAuthorized() {
      return token !== null;
    },
    authorize: async () => {
      token ??= tokens.shift() ?? "";
      localStorage.setItem(MUSICKIT_TOKEN_KEY, token);
      return token;
    },
    unauthorize: async () => {
      if (token) revoked.push(token);
      token = null;
      localStorage.removeItem(MUSICKIT_TOKEN_KEY);
    },
  };
  window.MusicKit = {
    configure: async () => {
      token = localStorage.getItem(MUSICKIT_TOKEN_KEY);
    },
    getInstance: () => instance,
  };
  return { revoked };
}
