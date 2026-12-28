import { act, fireEvent } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { MarkedSongSchema } from "#/api/generated/model/markedSongSchema";
import type { MarkPlayingSongRequest } from "#/api/generated/model/markPlayingSongRequest";
import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { PlayingTrackSchema } from "#/api/generated/model/playingTrackSchema";
import { Toaster } from "#/components/ui/sonner";
import { DONE, NOTHING_PLAYS, nowPlaying } from "#/test/now-playing";
import { preferenceWrites } from "#/test/preference-writes";
import { seedQuery, wasInvalidated } from "#/test/query-utils";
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

const TRACK: PlayingTrackSchema = {
  id: "0b0f3f0e-0000-4000-8000-000000000001",
  title: "Harbor Lights",
  preference: null,
  tags: [],
};

/** What the API holds, and what it was asked to do. */
const api = {
  playing: NOTHING_PLAYS as NowPlayingSchema,
  /** The library's tracks, by the service's song id. */
  library: {} as Record<string, PlayingTrackSchema>,
  steerResult: DONE,
  steered: [] as string[],
  lookups: [] as string[],
  firstMarks: [] as MarkPlayingSongRequest[],
  tagged: [] as [string, unknown][],
  rated: [] as unknown[],
};

/** Answers the first mark on a song, as the server does. */
async function takeFirstMark(request: Request) {
  const mark = (await request.json()) as MarkPlayingSongRequest;
  api.firstMarks.push(mark);
  const before = api.library[mark.song_id] ?? TRACK;
  const track = {
    ...before,
    preference: mark.preference ?? before.preference,
    tags: [
      ...new Set([
        ...before.tags,
        ...(mark.tag ? [mark.tag.toLowerCase()] : []),
      ]),
    ],
  };
  api.library[mark.song_id] = track;
  return HttpResponse.json({ track, before } satisfies MarkedSongSchema);
}

const refuseMark = () =>
  HttpResponse.json(
    {
      error: {
        code: "CONNECTOR_NOT_AVAILABLE",
        message: "Spotify didn't answer.",
      },
    },
    { status: 503 },
  );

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
    queryClient,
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

const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

const SONG_B = nowPlaying({
  item: { song_id: "song-b", title: "Low Tide", artists: ["Ines Vane"] },
});

let hasFocus: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  localStorage.clear();
  hasFocus = vi.spyOn(document, "hasFocus").mockReturnValue(true);
  Object.assign(api, {
    library: {},
    steerResult: DONE,
    steered: [],
    lookups: [],
    firstMarks: [],
    tagged: [],
    rated: [],
  });
  server.use(
    http.get("*/api/v1/now-playing", () => HttpResponse.json(api.playing)),
    http.get("*/api/v1/now-playing/track", ({ request }) => {
      const id = new URL(request.url).searchParams.get("song_id") ?? "";
      api.lookups.push(id);
      return HttpResponse.json({ track: api.library[id] ?? null });
    }),
    http.post("*/api/v1/now-playing/track", ({ request }) =>
      takeFirstMark(request),
    ),
    http.post("*/api/v1/now-playing/:action", ({ params }) => {
      api.steered.push(String(params.action));
      return HttpResponse.json(api.steerResult);
    }),
    http.get("*/api/v1/tags", () => HttpResponse.json([])),
    http.post("*/api/v1/tracks/:id/tags", async ({ params, request }) => {
      const { tag } = (await request.json()) as { tag: string };
      api.tagged.push([String(params.id), tag]);
      return HttpResponse.json({ tag, changed: true }, { status: 201 });
    }),
    http.delete("*/api/v1/tracks/:id/tags/:tag", ({ params }) => {
      api.tagged.push([String(params.id), `-${params.tag}`]);
      return HttpResponse.json({ tag: params.tag, changed: true });
    }),
    preferenceWrites((changes) => api.rated.push(...changes)),
  );
});

afterEach(() => {
  toast.dismiss();
  vi.useRealTimers();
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

  it("says so when mixd stops answering", async () => {
    const { play } = show(nowPlaying());
    await bar();
    server.use(
      http.get("*/api/v1/now-playing", () =>
        HttpResponse.json({}, { status: 502 }),
      ),
    );
    await play(nowPlaying());

    expect(await bar()).toHaveTextContent(
      "mixd can't tell what plays right now.",
    );
  });

  it("shows no position when the service doesn't tell it", async () => {
    show(nowPlaying({ progress_ms: null }));

    expect(await bar()).not.toHaveTextContent(/\d:\d\d/);
    expect(screen.queryByRole("slider")).toBeNull();
  });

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
    api.steerResult = {
      ...DONE,
      outcome: "cannot_control",
      message: "Spotify can't control this device.",
    };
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
    await pass(600);
    expect(api.steered).toEqual([]);
  });
});

describe("seeking", () => {
  it("sends one position for several keys", async () => {
    const positions: unknown[] = [];
    server.use(
      http.post("*/api/v1/now-playing/seek", async ({ request }) => {
        positions.push(await request.json());
        return HttpResponse.json(DONE);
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

const pressRight = async () => {
  (await screen.findByRole("slider")).focus();
  await userEvent.keyboard("{ArrowRight}");
};

it("seeks with the keyboard after a touch was cut off", async () => {
  show(nowPlaying({ state: "paused" }));
  fireEvent.pointerCancel(await screen.findByRole("slider"));
  await pressRight();

  await waitFor(() => expect(api.steered).toEqual(["seek"]));
});

/** Keeps the service's answer to each action back until it is let go. */
function holdActions() {
  const held = Promise.withResolvers<void>();
  server.use(
    http.post("*/api/v1/now-playing/:action", async ({ params }) => {
      api.steered.push(String(params.action));
      await held.promise;
      return HttpResponse.json(DONE);
    }),
  );
  return held.resolve;
}

describe("a seek that comes too late", () => {
  it("does not reach the next song", async () => {
    const { play } = show(nowPlaying({ state: "paused" }));
    await pressRight();
    await play({ ...SONG_B, state: "paused" });
    await pass(600);

    expect(api.steered).toEqual([]);
    expect(screen.getByRole("slider")).toHaveAttribute(
      "aria-valuetext",
      "0:42 of 3:20",
    );
  });

  it("goes out when the action before it has ended by then", async () => {
    const answer = holdActions();
    show(nowPlaying({ state: "paused", progress_ms: 40_000 }));
    fireEvent.click(await findButton("Play"));
    await waitFor(() => expect(api.steered).toEqual(["resume"]));
    await pressRight();
    answer();

    await waitFor(() => expect(api.steered).toEqual(["resume", "seek"]));
  });

  it("does not go out beside an action that began after it", async () => {
    const answer = holdActions();
    show(nowPlaying({ state: "paused", progress_ms: 40_000 }));
    await pressRight();
    fireEvent.click(button("Next"));
    await waitFor(() => expect(api.steered).toEqual(["next"]));
    await pass(600);

    expect(api.steered).toEqual(["next"]);
    expect(screen.getByRole("slider")).toHaveAttribute(
      "aria-valuetext",
      "0:40 of 3:20",
    );
    answer();
  });

  it("does not go to the song that Next brings", async () => {
    const answer = holdActions();
    show(nowPlaying({ state: "paused", progress_ms: 40_000 }));
    fireEvent.click(await findButton("Next"));
    await waitFor(() => expect(api.steered).toEqual(["next"]));
    await pressRight();
    answer();
    await pass(600);

    expect(api.steered).toEqual(["next"]);
    expect(screen.getByRole("slider")).toHaveAttribute(
      "aria-valuetext",
      "0:40 of 3:20",
    );
  });

  it("shows where the song is when another action is out", async () => {
    const answer = holdActions();
    show(nowPlaying({ state: "paused", progress_ms: 40_000 }));
    await pressRight();
    await waitFor(() => expect(api.steered).toEqual(["seek"]));
    await pressRight();
    await pass(600);

    expect(api.steered).toEqual(["seek"]);
    expect(screen.getByRole("slider")).toHaveAttribute(
      "aria-valuetext",
      "0:45 of 3:20",
    );
    answer();
  });
});

const rate = async (name: RegExp) => {
  await userEvent.click(await findButton(/^Preference for/));
  await userEvent.click(await screen.findByRole("menuitemradio", { name }));
};

/** Keeps the library's answer about a song back until it is let go. */
function holdLookup(answer: () => Response) {
  const held = Promise.withResolvers<void>();
  server.use(
    http.get("*/api/v1/now-playing/track", async () => {
      await held.promise;
      return answer();
    }),
  );
  return held.resolve;
}

const toastTitles = () =>
  toast
    .getToasts()
    .map((shown) => ("title" in shown ? shown.title : null))
    .sort();

const typeTag = async (tag: string) => {
  await userEvent.type(await screen.findByRole("combobox"), `${tag}{Enter}`);
};

describe("marks", () => {
  it("shows what the library has for the song, asked for once", async () => {
    api.library["song-a"] = { ...TRACK, preference: "yah", tags: ["dusk"] };
    const { play } = show(nowPlaying());

    expect(
      await findButton("Preference for Harbor Lights: Yah"),
    ).toBeInTheDocument();
    expect(button("1 tag for Harbor Lights: dusk")).toBeInTheDocument();
    await play(nowPlaying({ progress_ms: 52_000 }));
    await play(nowPlaying({ progress_ms: 62_000 }));
    expect(api.lookups).toEqual(["song-a"]);
  });

  it("asks the library only while the window has the focus", async () => {
    hasFocus.mockReturnValue(false);
    api.library["song-a"] = { ...TRACK, preference: "star" };
    show(nowPlaying());
    await findButton("Preference for Harbor Lights: not set");
    expect(api.lookups).toEqual([]);

    hasFocus.mockReturnValue(true);
    fireEvent.focus(window);
    await findButton("Preference for Harbor Lights: Star");
    hasFocus.mockReturnValue(false);
    fireEvent.blur(window);
    hasFocus.mockReturnValue(true);
    fireEvent.focus(window);
    await pass(100);
    expect(api.lookups).toEqual(["song-a"]);
  });

  it.each(["episode", "advert", "local_file", "unknown"] as const)(
    "offers no mark for %s",
    async (kind) => {
      show(nowPlaying({ item: { kind, song_id: null } }));
      await bar();

      expect(screen.queryByRole("button", { name: /^Pref/ })).toBeNull();
      expect(screen.queryByRole("button", { name: /tag/i })).toBeNull();
      expect(api.lookups).toEqual([]);
    },
  );

  it("brings a new song in with the first mark, and marks its track after that", async () => {
    const { queryClient } = show(nowPlaying());
    seedQuery(queryClient, ["/api/v1/tracks"]);
    await rate(/Star/);
    await findButton("Preference for Harbor Lights: Star");
    await screen.findByText("Harbor Lights set to Star");
    expect(wasInvalidated(queryClient, ["/api/v1/tracks"])).toBe(true);
    expect(api.firstMarks).toEqual([
      { service: "spotify", song_id: "song-a", preference: "star" },
    ]);

    await userEvent.click(button("Add tags to Harbor Lights"));
    await typeTag("Dusk");
    await waitFor(() => expect(api.tagged).toEqual([[TRACK.id, "Dusk"]]));
    expect(api.firstMarks).toHaveLength(1);
  });

  it("sends two quick marks on a new song as one new track", async () => {
    const held = Promise.withResolvers<void>();
    server.use(
      http.post("*/api/v1/now-playing/track", async ({ request }) => {
        await held.promise;
        return takeFirstMark(request);
      }),
    );
    show(nowPlaying());
    await rate(/Yah/);
    await userEvent.click(button("Add tags to Harbor Lights"));
    await typeTag("dusk");
    expect(
      await within(screen.getByRole("dialog")).findByText("dusk"),
    ).toBeInTheDocument();
    expect(api.tagged).toEqual([]);
    held.resolve();

    await waitFor(() => expect(api.tagged).toEqual([[TRACK.id, "dusk"]]));
    expect(api.firstMarks).toHaveLength(1);
  });

  it.each([
    ["the next song", async (next: () => Promise<void>) => next()],
    ["a fold", () => userEvent.click(button("Fold the player"))],
  ])(
    "delivers a mark made before the lookup answered, after %s",
    async (_, moveOn) => {
      const letGo = holdLookup(() => HttpResponse.json({ track: null }));
      const { play } = show(nowPlaying());
      await rate(/Star/);
      await moveOn(() => play(SONG_B));
      await waitFor(() =>
        expect(
          screen.queryByRole("button", { name: /for Harbor Lights/ }),
        ).toBeNull(),
      );
      letGo();

      await screen.findByText("Harbor Lights set to Star");
      expect(api.firstMarks).toEqual([
        { service: "spotify", song_id: "song-a", preference: "star" },
      ]);
      await userEvent.click(button("Undo"));
      await waitFor(() =>
        expect(api.rated).toEqual([{ track_id: TRACK.id, state: null }]),
      );
    },
  );

  it("gives early marks to the track that the library turns out to have", async () => {
    const letGo = holdLookup(() => HttpResponse.json({ track: TRACK }));
    show(nowPlaying());
    await rate(/Star/);
    await userEvent.click(button("Add tags to Harbor Lights"));
    await typeTag("dusk");
    await typeTag("rain");
    await userEvent.click(await findButton("Remove dusk"));
    expect(await findButton("Remove rain")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove dusk" })).toBeNull();
    letGo();

    await waitFor(() =>
      expect(api.tagged).toEqual([
        [TRACK.id, "dusk"],
        [TRACK.id, "rain"],
        [TRACK.id, "-dusk"],
      ]),
    );
    expect(api.rated).toEqual([{ track_id: TRACK.id, state: "star" }]);
    expect(api.firstMarks).toEqual([]);
  });

  it("shows an early mark on its own song only", async () => {
    holdLookup(() => HttpResponse.json({ track: null }));
    const { play } = show(nowPlaying());
    await rate(/Star/);
    await play(SONG_B);
    await findButton("Preference for Low Tide: not set");
    // Two services can give the same id to different songs.
    await play(
      nowPlaying({ service: "tidal", item: { title: "Night Ferry" } }),
    );
    await findButton("Preference for Night Ferry: not set");

    await play(nowPlaying());
    expect(
      await findButton("Preference for Harbor Lights: Star"),
    ).toBeInTheDocument();
  });

  it("has nothing to take off a new song when its first marks are refused", async () => {
    const held = Promise.withResolvers<void>();
    const asked: unknown[] = [];
    server.use(
      http.post("*/api/v1/now-playing/track", async ({ request }) => {
        asked.push(await request.json());
        await held.promise;
        return refuseMark();
      }),
    );
    show(nowPlaying());
    await rate(/Star/);
    await userEvent.click(button("Add tags to Harbor Lights"));
    await typeTag("dusk");
    await userEvent.click(await findButton("Remove dusk"));
    await userEvent.keyboard("{Escape}");
    await userEvent.click(
      await findButton("Preference for Harbor Lights: Star"),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Clear preference" }),
    );
    held.resolve();
    await screen.findByText("Failed to add tag");
    await pass(100);

    expect(asked).toEqual([
      { service: "spotify", song_id: "song-a", preference: "star" },
      { service: "spotify", song_id: "song-a", tag: "dusk" },
    ]);
    expect(toastTitles()).toEqual([
      "Failed to add tag",
      "Failed to set preference",
    ]);
  });

  it("says which mark failed when the library doesn't answer", async () => {
    const letGo = holdLookup(refuseMark);
    show(nowPlaying());
    await userEvent.click(await findButton("Add tags to Harbor Lights"));
    await typeTag("dusk");
    await userEvent.click(await findButton("Remove dusk"));
    letGo();

    await waitFor(() =>
      expect(toastTitles()).toEqual([
        "Failed to add tag",
        "Failed to remove tag",
      ]),
    );
  });

  it("takes the first tag back with Undo, as the server spells it", async () => {
    server.use(
      http.post("*/api/v1/now-playing/track", () =>
        HttpResponse.json({
          track: { ...TRACK, tags: ["late night"] },
          before: TRACK,
        } satisfies MarkedSongSchema),
      ),
    );
    show(nowPlaying());
    await userEvent.click(await findButton("Add tags to Harbor Lights"));
    await typeTag("Late  Night");
    await screen.findByText("Added late night to Harbor Lights");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(await findButton("Undo"));

    await waitFor(() =>
      expect(api.tagged).toEqual([[TRACK.id, "-late night"]]),
    );
  });

  it("stays while the page saves something else", async () => {
    const { queryClient } = show(nowPlaying());
    await findButton("Preference for Harbor Lights: not set");
    act(() => {
      void queryClient
        .getMutationCache()
        .build(queryClient, {
          mutationKey: ["createPlaylist"],
          mutationFn: () => new Promise(() => {}),
        })
        .execute(undefined);
    });
    await pass(50);

    expect(button("Preference for Harbor Lights: not set")).toBeInTheDocument();
  });

  it("lets a page without tracks finish its read while a tag is saved", async () => {
    api.library["song-a"] = { ...TRACK, preference: "yah" };
    const { queryClient } = show(nowPlaying());
    await findButton("Preference for Harbor Lights: Yah");
    seedQuery(queryClient, ["/api/v1/workflows"], "old");
    const page = Promise.withResolvers<string>();
    const loading = queryClient.fetchQuery({
      queryKey: ["/api/v1/workflows"],
      queryFn: () => page.promise,
    });
    await userEvent.click(button("Add tags to Harbor Lights"));
    await typeTag("dusk");
    await waitFor(() => expect(api.tagged).toEqual([[TRACK.id, "dusk"]]));
    page.resolve("new");

    expect(await loading).toBe("new");
  });

  it("takes the first mark back with Undo", async () => {
    show(nowPlaying());
    await rate(/Yah/);
    await userEvent.click(await findButton("Undo"));

    await findButton("Preference for Harbor Lights: not set");
    expect(api.rated).toEqual([{ track_id: TRACK.id, state: null }]);
  });

  /** Marks the song on another device, after the bar has asked about it. */
  const markElsewhere = async () => {
    await findButton("Preference for Harbor Lights: not set");
    await waitFor(() => expect(api.lookups).toHaveLength(1));
    await pass(50);
    api.library["song-a"] = { ...TRACK, preference: "star", tags: ["dusk"] };
  };

  it("restores a rating that it did not know of with Undo", async () => {
    show(nowPlaying());
    await markElsewhere();
    await rate(/Nah/);
    await userEvent.click(await findButton("Undo"));

    await findButton("Preference for Harbor Lights: Star");
    expect(api.rated).toEqual([{ track_id: TRACK.id, state: "star" }]);
  });

  it("offers no Undo for a tag that was there already", async () => {
    show(nowPlaying());
    await markElsewhere();
    await userEvent.click(button("Add tags to Harbor Lights"));
    await typeTag("Dusk");
    await userEvent.keyboard("{Escape}");
    await findButton("Preference for Harbor Lights: Star");

    expect(button("1 tag for Harbor Lights: dusk")).toBeInTheDocument();
    expect(toastTitles()).toEqual([]);
  });

  it("sends the first mark without asking the library again", async () => {
    show(nowPlaying());
    await markElsewhere();
    await pass(31_000);
    const letGo = holdLookup(() =>
      HttpResponse.json({ track: api.library["song-a"] }),
    );
    await rate(/Nah/);

    await waitFor(() => expect(api.firstMarks).toHaveLength(1));
    letGo();
  });

  it("asks the library again when the user comes back after a while", async () => {
    const comeBack = async () => {
      hasFocus.mockReturnValue(false);
      fireEvent.blur(window);
      hasFocus.mockReturnValue(true);
      fireEvent.focus(window);
      await pass(50);
    };
    show(nowPlaying());
    await markElsewhere();
    await comeBack();
    expect(api.lookups).toHaveLength(1);
    await pass(31_000);
    // Time alone asks for nothing.
    expect(api.lookups).toHaveLength(1);
    await comeBack();

    await findButton("Preference for Harbor Lights: Star");
    expect(api.lookups).toHaveLength(2);
  });

  it("takes a tag off again when the write fails, and says so", async () => {
    const held = Promise.withResolvers<void>();
    server.use(
      http.post("*/api/v1/now-playing/track", async () => {
        await held.promise;
        return refuseMark();
      }),
    );
    show(nowPlaying());
    await userEvent.click(await findButton("Add tags to Harbor Lights"));
    await typeTag("dusk");
    await userEvent.keyboard("{Escape}");
    await findButton("1 tag for Harbor Lights: dusk");
    held.resolve();

    expect(await screen.findByText("Failed to add tag")).toBeInTheDocument();
    expect(screen.getByText("Spotify didn't answer.")).toBeInTheDocument();
    expect(button("Add tags to Harbor Lights")).toBeInTheDocument();
  });

  it("gives a tag to the song that was playing when its field opened", async () => {
    const { play } = show(nowPlaying());
    await userEvent.click(await findButton("Add tags to Harbor Lights"));
    await play(SONG_B);
    await play(NOTHING_PLAYS);
    await play(SONG_B);
    await typeTag("dusk");

    await waitFor(() =>
      expect(api.firstMarks).toEqual([
        { service: "spotify", song_id: "song-a", tag: "dusk" },
      ]),
    );
    await userEvent.keyboard("{Escape}");
    expect(await findButton("Add tags to Low Tide")).toBeInTheDocument();
  });

  it("rates the song that was playing when the menu opened", async () => {
    const { play } = show(nowPlaying());
    await userEvent.click(await findButton(/^Preference for/));
    await play(SONG_B);
    expect(await bar()).toHaveTextContent("Harbor Lights");
    await userEvent.click(screen.getByRole("menuitemradio", { name: /Nah/ }));

    await waitFor(() =>
      expect(api.firstMarks).toEqual([
        { service: "spotify", song_id: "song-a", preference: "nah" },
      ]),
    );
    expect(
      await findButton("Preference for Low Tide: not set"),
    ).toBeInTheDocument();
  });
});
