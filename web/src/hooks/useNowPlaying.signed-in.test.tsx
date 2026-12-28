/** What the bar does about a 401 in a build with sign-in. */
import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { answerSession, sessionOf, signedOut } from "#/test/auth-service";
import { nowPlaying } from "#/test/now-playing";
import { createTestQueryClient } from "#/test/query-utils";
import { server } from "#/test/setup";

import { useNowPlaying } from "./useNowPlaying";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

let reads = 0;
let isRefused = true;

function setup() {
  reads = 0;
  isRefused = true;
  server.use(
    http.get("*/api/v1/now-playing", () => {
      reads += 1;
      return isRefused
        ? HttpResponse.json(
            { error: { code: "UNAUTHORIZED", message: "Signed out" } },
            { status: 401 },
          )
        : HttpResponse.json(nowPlaying());
    }),
  );
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const client = createTestQueryClient();
  return renderHook(() => useNowPlaying(), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

afterEach(() => vi.useRealTimers());

it("asks again after a minute while the user is signed in", async () => {
  await answerSession(sessionOf());
  const { result } = setup();
  await waitFor(() => expect(reads).toBe(1));
  isRefused = false;
  await pass(55_000);
  expect(reads).toBe(1);

  await pass(6_000);
  expect(reads).toBe(2);
  expect(result.current.answer?.state).toBe("playing");
});

it("asks no more once the user is signed out", async () => {
  await answerSession(signedOut);
  setup();
  await pass(180_000);
  expect(reads).toBe(0);
});
