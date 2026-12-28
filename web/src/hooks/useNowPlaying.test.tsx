import { onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { invalidateTags } from "#/api/cache-tags";
import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { SteerResultSchema } from "#/api/generated/model/steerResultSchema";
import { NOTHING_PLAYS, nowPlaying } from "#/test/now-playing";
import { createTestQueryClient } from "#/test/query-utils";
import { server } from "#/test/setup";

import { useNowPlaying } from "./useNowPlaying";

const DONE: SteerResultSchema = {
  outcome: "done",
  message: null,
  retry_after_seconds: null,
};

const WAIT: SteerResultSchema = {
  outcome: "unavailable",
  message: "Spotify asks mixd to wait.",
  retry_after_seconds: 90,
};

const SONG_B = nowPlaying({ item: { song_id: "song-b", title: "Low Tide" } });

let reads = 0;
let answer: NowPlayingSchema | Response;
let sent: [string, unknown][];
let steerAnswer: () => Response | Promise<Response>;

const setVisible = (isVisible: boolean) =>
  act(async () => {
    vi.spyOn(document, "visibilityState", "get").mockReturnValue(
      isVisible ? "visible" : "hidden",
    );
    document.dispatchEvent(new Event("visibilitychange"));
    window.dispatchEvent(new Event("visibilitychange"));
  });

const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

function setup() {
  const client = createTestQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, ...renderHook(() => useNowPlaying(), { wrapper }) };
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  reads = 0;
  sent = [];
  answer = nowPlaying();
  steerAnswer = () => HttpResponse.json(DONE);
  server.use(
    http.get("*/api/v1/now-playing", () => {
      reads += 1;
      return answer instanceof Response
        ? answer.clone()
        : HttpResponse.json(answer);
    }),
    http.post("*/api/v1/now-playing/:action", async ({ params, request }) => {
      sent.push([String(params.action), await request.json()]);
      return steerAnswer();
    }),
  );
});

afterEach(async () => {
  onlineManager.setOnline(true);
  await setVisible(true);
  toast.dismiss();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("reading what plays", () => {
  it("reads every 10 seconds while the tab is visible", async () => {
    setup();
    await pass(100);
    expect(reads).toBe(1);

    await pass(30_000);
    expect(reads).toBe(4);
  });

  it("reads nothing in a hidden tab, and at once when it is shown", async () => {
    await setVisible(false);
    setup();
    await pass(60_000);
    expect(reads).toBe(0);

    await setVisible(true);
    await pass(100);
    expect(reads).toBe(1);

    await setVisible(false);
    await pass(60_000);
    expect(reads).toBe(1);
  });

  it("waits as long as the service asks", async () => {
    answer = {
      ...NOTHING_PLAYS,
      state: "unavailable",
      retry_after_seconds: 90,
    };
    setup();
    await pass(85_000);
    await setVisible(false);
    await setVisible(true);
    await pass(100);
    expect(reads).toBe(1);

    await pass(6_000);
    expect(reads).toBe(2);
  });

  it.each(["not_connected", "reconnect", "scope_missing", "refused"] as const)(
    "asks again after %s only when the tab is shown or a connection changes",
    async (state) => {
      answer = { ...NOTHING_PLAYS, state };
      const { client } = setup();
      await pass(60_000);
      expect(reads).toBe(1);

      await setVisible(false);
      await setVisible(true);
      await pass(100);
      expect(reads).toBe(2);

      await act(() => invalidateTags(client, ["connectors"]));
      expect(reads).toBe(3);
    },
  );

  it("keeps to the wait when a connection changes", async () => {
    answer = {
      ...NOTHING_PLAYS,
      state: "unavailable",
      retry_after_seconds: 90,
    };
    const { client } = setup();
    await pass(100);
    await act(() => invalidateTags(client, ["connectors"]));
    await pass(80_000);
    expect(reads).toBe(1);

    await pass(11_000);
    expect(reads).toBe(2);
  });

  it("reads nothing in a hidden tab when a connection or the network changes", async () => {
    const { client } = setup();
    await pass(100);
    await setVisible(false);
    await pass(20_000);
    await act(() => invalidateTags(client, ["connectors"]));
    act(() => onlineManager.setOnline(false));
    await pass(100);
    act(() => onlineManager.setOnline(true));
    await pass(100);
    expect(reads).toBe(1);

    await setVisible(true);
    await pass(100);
    expect(reads).toBe(2);
  });

  it("stops asking for a user who is signed out", async () => {
    answer = HttpResponse.json(
      { error: { code: "UNAUTHORIZED", message: "Signed out" } },
      { status: 401 },
    );
    setup();
    await pass(60_000);
    expect(reads).toBe(1);
  });

  it("says so when mixd stops answering, and shows the song again after", async () => {
    const { result } = setup();
    await pass(100);
    answer = HttpResponse.json({}, { status: 502 });
    await pass(10_000);
    expect(result.current.answer).toMatchObject({
      state: "unavailable",
      item: null,
    });

    answer = nowPlaying();
    await pass(10_000);
    expect(result.current.answer?.item?.title).toBe("Harbor Lights");
  });
});

describe("steering", () => {
  it("sends an action once and reads one second after it", async () => {
    const { result } = setup();
    await pass(9_500);
    act(() => result.current.steer("next"));
    await pass(900);
    expect(sent).toEqual([["next", {}]]);
    expect(reads).toBe(1);

    await pass(300);
    expect(reads).toBe(2);
    await pass(5_000);
    expect(sent).toHaveLength(1);
    expect(reads).toBe(2);
  });

  it("reads once after the last of two actions", async () => {
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("next"));
    await pass(800);
    act(() => result.current.steer("next"));
    await pass(900);
    expect(reads).toBe(1);

    await pass(300);
    expect(reads).toBe(2);
  });

  it("waits with the read after an action until the tab is shown", async () => {
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("next"));
    await pass(200);
    await setVisible(false);
    await pass(5_000);
    expect(reads).toBe(1);

    await setVisible(true);
    await pass(100);
    expect(reads).toBe(2);
  });

  it("lets a read that was out before a pause not undo it", async () => {
    const { result } = setup();
    await pass(9_900);
    const old = Promise.withResolvers<void>();
    server.use(
      http.get("*/api/v1/now-playing", async () => {
        await old.promise;
        return HttpResponse.json(nowPlaying());
      }),
    );
    await pass(500);
    act(() => result.current.steer("pause"));
    await pass(100);
    old.resolve();
    await pass(200);

    expect(result.current.answer?.state).toBe("paused");
  });

  it("offers Play at once after a pause, though the old answer blocked it", async () => {
    answer = nowPlaying({ blocked_actions: ["resume", "previous"] });
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("pause"));
    await pass(100);

    expect(result.current.answer?.state).toBe("paused");
    expect(result.current.reasonAgainst("resume")).toBeUndefined();
    expect(result.current.reasonAgainst("previous")).toBeDefined();
  });

  it("fails at once while offline, and sends nothing later", async () => {
    server.use(
      http.post("*/api/v1/now-playing/:action", ({ params }) => {
        if (!onlineManager.isOnline()) return HttpResponse.error();
        sent.push([String(params.action), null]);
        return HttpResponse.json(DONE);
      }),
    );
    const { result } = setup();
    await pass(100);
    act(() => onlineManager.setOnline(false));
    act(() => result.current.steer("next"));
    await pass(200);
    expect(result.current.steering).toBeUndefined();
    expect(toast.getToasts()).toMatchObject([
      { title: "Couldn't skip to the next song" },
    ]);

    act(() => onlineManager.setOnline(true));
    await pass(5_000);
    expect(sent).toEqual([]);
  });

  it("gives up on an action after 15 seconds, and reads what plays", async () => {
    steerAnswer = () => new Promise<Response>(() => {});
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("pause"));
    await pass(14_000);
    expect(result.current.steering).toBe("pause");
    expect(reads).toBe(1);

    await pass(1_500);
    expect(result.current.steering).toBeUndefined();
    expect(result.current.answer?.state).toBe("playing");
    expect(toast.getToasts()).toMatchObject([
      { title: "Spotify didn't answer in time." },
    ]);
    await pass(1_000);
    expect(reads).toBe(2);
    expect(sent).toHaveLength(1);
  });

  it("keeps a newer answer when an action fails after it", async () => {
    const answered = Promise.withResolvers<Response>();
    steerAnswer = () => answered.promise;
    const { client, result } = setup();
    await pass(100);
    act(() => result.current.steer("pause"));
    await pass(100);
    answer = SONG_B;
    await act(() => invalidateTags(client, ["connectors"]));
    answered.resolve(HttpResponse.json({ ...DONE, outcome: "no_answer" }));
    await pass(200);

    expect(result.current.answer?.item?.title).toBe("Low Tide");
  });

  it("ignores a second press until the first is answered", async () => {
    const answered = Promise.withResolvers<Response>();
    steerAnswer = () => answered.promise;
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("next"));
    await pass(50);
    expect(result.current.steering).toBe("next");
    act(() => result.current.steer("next"));
    answered.resolve(HttpResponse.json(DONE));
    await pass(200);
    expect(sent).toHaveLength(1);

    act(() => result.current.steer("next"));
    await pass(50);
    expect(sent).toHaveLength(2);
  });

  it("shows a pause at once, where the song stands", async () => {
    const answered = Promise.withResolvers<Response>();
    steerAnswer = () => answered.promise;
    const { result } = setup();
    await pass(100);
    await pass(5_000);
    act(() => result.current.steer("pause"));
    await pass(50);

    expect(result.current.answer?.state).toBe("paused");
    const progress = result.current.answer?.progress_ms ?? 0;
    expect(Math.round(progress / 1000)).toBe(47);
    answered.resolve(HttpResponse.json(DONE));
  });

  it.each([
    ["a refusal", () => HttpResponse.json({ ...DONE, outcome: "no_answer" })],
    ["a lost call", () => HttpResponse.error()],
  ])("takes the pause back after %s", async (_, response) => {
    steerAnswer = response;
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("pause"));
    await pass(200);

    expect(result.current.answer?.state).toBe("playing");
    expect(sent).toHaveLength(1);
  });

  it("sends the position of a seek and shows it at once", async () => {
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("seek", 120_000));
    await pass(50);

    expect(sent).toEqual([["seek", { position_ms: 120_000 }]]);
    expect(result.current.answer?.progress_ms).toBe(120_000);
  });
});

describe("why a button can't work", () => {
  const refuse = () =>
    HttpResponse.json({
      outcome: "cannot_control",
      message: "Spotify can't control this device.",
      retry_after_seconds: null,
    });

  it("names the actions that the service blocks", async () => {
    answer = nowPlaying({ blocked_actions: ["previous"] });
    const { result } = setup();
    await pass(100);

    expect(result.current.reasonAgainst("previous")).toBe(
      "Spotify doesn't allow this right now.",
    );
    expect(result.current.reasonAgainst("next")).toBeUndefined();
  });

  it("holds after a refusal until another song plays", async () => {
    steerAnswer = refuse;
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("next"));
    await pass(200);
    expect(result.current.reasonAgainst("pause")).toBe(
      "Spotify can't control this device.",
    );
    act(() => result.current.steer("pause"));
    await pass(50);
    expect(sent).toHaveLength(1);

    answer = nowPlaying({ item: { song_id: "song-b", title: "Low Tide" } });
    await pass(1_000);
    expect(result.current.reasonAgainst("pause")).toBeUndefined();
  });

  it("holds until the user pauses on the device", async () => {
    steerAnswer = refuse;
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("next"));
    await pass(200);
    answer = nowPlaying({ state: "paused" });
    await pass(1_000);

    expect(result.current.reasonAgainst("resume")).toBeUndefined();
  });

  it("holds as long as the service asks after an action, with no read", async () => {
    steerAnswer = () => HttpResponse.json(WAIT);
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("pause"));
    await pass(200);
    expect(result.current.answer?.state).toBe("playing");
    expect(result.current.reasonAgainst("next")).toBe(
      "Spotify asks mixd to wait.",
    );
    act(() => result.current.steer("next"));
    await pass(85_000);
    expect(sent).toHaveLength(1);
    expect(reads).toBe(1);

    await pass(6_000);
    expect(reads).toBe(2);
    expect(result.current.reasonAgainst("next")).toBeUndefined();
  });

  it("starts no second wait when the user acts right after the first", async () => {
    steerAnswer = () => HttpResponse.json(WAIT);
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("next"));
    await pass(89_000);
    server.use(
      http.get("*/api/v1/now-playing", () => new Promise<Response>(() => {}), {
        once: true,
      }),
    );
    await pass(1_500);
    steerAnswer = () => HttpResponse.json(DONE);
    act(() => result.current.steer("pause"));
    await pass(200);

    expect(sent).toHaveLength(2);
    expect(result.current.reasonAgainst("resume")).toBeUndefined();
  });

  it("ends by itself after 30 seconds", async () => {
    steerAnswer = refuse;
    const { result } = setup();
    await pass(100);
    act(() => result.current.steer("next"));
    await pass(29_000);
    expect(result.current.reasonAgainst("next")).toBeDefined();

    await pass(2_000);
    expect(result.current.reasonAgainst("next")).toBeUndefined();
  });
});
