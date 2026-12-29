import "@testing-library/jest-dom/vitest";

import { cleanup, configure } from "@testing-library/react";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll } from "vitest";

// The first render of a file takes about a second on a busy machine, which is the
// whole default wait.
configure({ asyncUtilTimeout: 3_000 });

// jsdom polyfills — APIs missing from jsdom that components rely on
// ResizeObserver stub reports a desktop-width box on observe() so container
// queries default to the wide branch, mirroring the matchMedia stub below.
// Tests that need a narrow container stub getBoundingClientRect instead.
globalThis.ResizeObserver = class {
  readonly callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
  }
  observe(target: Element) {
    const entry = {
      target,
      contentRect: { width: 1280, height: 800 },
    } as ResizeObserverEntry;
    this.callback([entry], this as unknown as ResizeObserver);
  }
  unobserve() {}
  disconnect() {}
};
globalThis.IntersectionObserver = class {
  observe() {}
  disconnect() {}
} as unknown as typeof IntersectionObserver;
Element.prototype.scrollIntoView = () => {};
window.scrollTo = () => {};
// HTMLDialogElement imperative API polyfill for jsdom.
if (typeof HTMLDialogElement !== "undefined") {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function () {
      this.setAttribute("open", "");
    };
  }
  if (!HTMLDialogElement.prototype.close) {
    HTMLDialogElement.prototype.close = function () {
      this.removeAttribute("open");
    };
  }
}
// matchMedia stub — defaults to "no media query matches" so components default
// to their non-mobile behavior. Per-test overrides via `mockMatchMedia(width)`
// in `#/test/test-utils` for components that branch on viewport.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }),
});

import { getAuthMock } from "#/api/generated/auth/auth.msw";
import { getConnectorsMock } from "#/api/generated/connectors/connectors.msw";
import { getHealthMock } from "#/api/generated/health/health.msw";
import { getImportsMock } from "#/api/generated/imports/imports.msw";
import { getGetNowPlayingApiV1NowPlayingGetMockHandler } from "#/api/generated/now-playing/now-playing.msw";
import { getOperationRunsMock } from "#/api/generated/operation-runs/operation-runs.msw";
import { getOperationsMock } from "#/api/generated/operations/operations.msw";
import { getPlaylistAssignmentsMock } from "#/api/generated/playlist-assignments/playlist-assignments.msw";
import { getPlaylistsMock } from "#/api/generated/playlists/playlists.msw";
import { getSettingsMock } from "#/api/generated/settings/settings.msw";
import { getStatsMock } from "#/api/generated/stats/stats.msw";
import { getTracksMock } from "#/api/generated/tracks/tracks.msw";
import { getWorkflowsMock } from "#/api/generated/workflows/workflows.msw";
import { useEditorStore } from "#/stores/editor-store";
import { NOTHING_PLAYS } from "#/test/now-playing";

export const server = setupServer(
  ...getAuthMock(),
  ...getPlaylistsMock(),
  ...getTracksMock(),
  ...getConnectorsMock(),
  ...getHealthMock(),
  ...getImportsMock(),
  getGetNowPlayingApiV1NowPlayingGetMockHandler(NOTHING_PLAYS),
  ...getOperationRunsMock(),
  ...getOperationsMock(),
  ...getPlaylistAssignmentsMock(),
  ...getSettingsMock(),
  ...getStatsMock(),
  ...getWorkflowsMock(),
);

beforeAll(() => server.listen({ onUnhandledFrame: "warn" }));
afterEach(() => {
  server.resetHandlers();
  cleanup();
  // The editor store is a module-level singleton; reset it so tests that seed it
  // (import, load) can't leak nodes/name/dirty state into the next test.
  useEditorStore.getState().resetWorkflow();
});
afterAll(() => server.close());
