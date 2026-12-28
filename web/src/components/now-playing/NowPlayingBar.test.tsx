import { act } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { SteerOutcome } from "#/api/generated/model/steerOutcome";
import { Toaster } from "#/components/ui/sonner";
import { NOTHING_PLAYS, nowPlaying } from "#/test/now-playing";
import { server } from "#/test/setup";
import {
  createTestQueryClient,
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { NowPlayingBar } from "./NowPlayingBar";

/** What the API holds, and what it was asked to do. */
const api = {
  playing: NOTHING_PLAYS as NowPlayingSchema,
  outcome: "done" as SteerOutcome,
  steered: [] as string[],
};

function show(playing: NowPlayingSchema) {
  api.playing = playing;
  const queryClient = createTestQueryClient();
  const { unmount } = renderWithProviders(
    <>
      <NowPlayingBar />
      <Toaster />
    </>,
    { queryClient },
  );
  return {
    unmount,
    /** The device goes on to something else, and the bar reads it. */
    play: async (next: NowPlayingSchema) => {
      api.playing = next;
      await act(() =>
        queryClient.refetchQueries({ queryKey: ["/api/v1/now-playing"] }),
      );
    },
  };
}

const bar = () => screen.findByRole("region", { name: "Now playing" });
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const findButton = (name: string | RegExp) =>
  screen.findByRole("button", { name });

beforeEach(() => {
  localStorage.clear();
  Object.assign(api, { outcome: "done", steered: [] });
  server.use(
    http.get("*/api/v1/now-playing", () => HttpResponse.json(api.playing)),
    http.post("*/api/v1/now-playing/:action", ({ params }) => {
      api.steered.push(String(params.action));
      return HttpResponse.json({
        outcome: api.outcome,
        message:
          api.outcome === "done" ? null : "Spotify can't control this device.",
        retry_after_seconds: null,
      });
    }),
  );
});

afterEach(() => {
  toast.dismiss();
  vi.restoreAllMocks();
});

describe("what the bar shows", () => {
  it("shows the song, where it stands, and the way to it at the service", async () => {
    show(nowPlaying());
    const region = await bar();

    expect(within(region).getByText("Harbor Lights")).toBeInTheDocument();
    expect(within(region).getByText("Marlow Quay, Ines Vane")).toBeVisible();
    expect(
      screen.getByRole("slider", { name: "Position in the song" }),
    ).toHaveAttribute("aria-valuetext", "0:42 of 3:20");
    expect(
      screen.getByRole("link", { name: /Harbor Lights.*Spotify/ }),
    ).toHaveAttribute("href", "https://open.spotify.com/track/song-a");
    expect(button("Pause")).toBeInTheDocument();
  });

  it("offers Play for a paused song", async () => {
    show(nowPlaying({ state: "paused" }));
    await userEvent.click(await findButton("Play"));
    await waitFor(() => expect(api.steered).toEqual(["resume"]));
  });

  it.each(["nothing", "not_connected"] as const)(
    "takes no space for %s",
    async (state) => {
      const { play } = show(nowPlaying());
      await bar();
      await play({ ...NOTHING_PLAYS, state, message: "Connect Spotify." });

      await waitFor(() =>
        expect(
          screen.queryByRole("region", { name: "Now playing" }),
        ).not.toBeInTheDocument(),
      );
      expect(
        document.documentElement.style.getPropertyValue("--now-playing-height"),
      ).toBe("");
    },
  );

  it.each(["scope_missing", "reconnect"] as const)(
    "says what to do for %s, with the way there",
    async (state) => {
      show({
        ...NOTHING_PLAYS,
        state,
        message: "Reconnect Spotify to see what plays.",
      });

      expect(await bar()).toHaveTextContent(
        "Reconnect Spotify to see what plays.",
      );
      expect(
        screen.getByRole("link", { name: "Reconnect Spotify" }),
      ).toHaveAttribute("href", "/settings/integrations");
    },
  );

  it.each(["refused", "unavailable"] as const)(
    "says what is wrong for %s, with nothing to press but the fold",
    async (state) => {
      show({ ...NOTHING_PLAYS, state, message: "Spotify asks us to wait." });

      const region = await bar();
      expect(region).toHaveTextContent("Spotify asks us to wait.");
      expect(within(region).getAllByRole("button")).toHaveLength(1);
      expect(within(region).queryByRole("link")).not.toBeInTheDocument();
    },
  );

  it("folds to a row with the song and one button, and stays so on the next visit", async () => {
    const { unmount } = show(nowPlaying());
    await userEvent.click(await findButton("Fold the player"));

    expect(button("Unfold the player")).toHaveFocus();
    expect(await bar()).toHaveTextContent("Harbor Lights");
    expect(button("Pause")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next" })).toBeNull();

    unmount();
    show(nowPlaying());
    expect(await findButton("Unfold the player")).toBeInTheDocument();
  });
});

describe("a button that can't work", () => {
  it("stays in place with its reason, and sends nothing", async () => {
    show(nowPlaying({ blocked_actions: ["previous"] }));
    const previous = await findButton("Previous");

    expect(previous).toHaveAttribute("aria-disabled", "true");
    expect(previous).toHaveAccessibleDescription(
      "Spotify doesn't allow this right now.",
    );
    await userEvent.click(previous);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "Spotify doesn't allow this right now.",
    );
    await userEvent.click(button("Next"));
    await waitFor(() => expect(api.steered).toEqual(["next"]));
  });

  it("gives the reason of a device that takes no commands", async () => {
    api.outcome = "cannot_control";
    show(nowPlaying());
    await userEvent.click(await findButton("Next"));

    await waitFor(() =>
      expect(button("Pause")).toHaveAccessibleDescription(
        "Spotify can't control this device.",
      ),
    );
    expect(
      await screen.findByText("Spotify can't control this device."),
    ).toBeInTheDocument();
  });

  it("keeps a blocked slider where it is", async () => {
    show(nowPlaying({ blocked_actions: ["seek"], state: "paused" }));
    const slider = await screen.findByRole("slider");
    expect(slider).toHaveAccessibleDescription(
      "Spotify doesn't allow this right now.",
    );
    slider.focus();
    await userEvent.keyboard("{ArrowRight}{End}");

    expect(slider).toHaveAttribute("aria-valuetext", "0:42 of 3:20");
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(api.steered).toEqual([]);
  });
});

describe("seeking", () => {
  it("sends one position for several keys", async () => {
    const positions: unknown[] = [];
    server.use(
      http.post("*/api/v1/now-playing/seek", async ({ request }) => {
        positions.push(await request.json());
        return HttpResponse.json({
          outcome: "done",
          message: null,
          retry_after_seconds: null,
        });
      }),
    );
    show(nowPlaying({ state: "paused", progress_ms: 40_000 }));
    (await screen.findByRole("slider")).focus();
    await userEvent.keyboard("{ArrowRight}{ArrowRight}");

    await waitFor(() => expect(positions).toEqual([{ position_ms: 50_000 }]));
    expect(screen.getByRole("slider")).toHaveAttribute(
      "aria-valuetext",
      "0:50 of 3:20",
    );
  });
});
