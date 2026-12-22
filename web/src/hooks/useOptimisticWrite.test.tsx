import { QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateTags } from "#/api/cache-tags";
import { createQueryClient } from "#/api/query-client";
import { useOptimisticWrite } from "./useOptimisticWrite";

type State = "star" | "yah" | "nah" | null;
type Track = { id: string; preference: State };

const LIST = "/api/v1/tracks";
const ALL = [LIST];
const STARRED = [LIST, { preference: "star" }];
const page = (id: string) => [`${LIST}/${id}`];

/** An API with three tracks, and the app's cache in front of it. */
function setup() {
  const saved = new Map<string, State>([
    ["a", null],
    ["b", null],
    ["c", "yah"],
  ]);
  const client = createQueryClient();
  const { result } = renderHook(
    () =>
      useOptimisticWrite<Track>({
        queue: "tracks",
        copies: { listKey: ALL, detailKey: page },
        invalidates: ["tracks"],
      }),
    {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  );

  /** What the API answers for a key, as things stand now. */
  const read = (key: readonly unknown[]) => {
    const tracks = [...saved].map(([id, preference]) => ({ id, preference }));
    const one = tracks.find(({ id }) => key[0] === page(id)[0]);
    if (one) return { status: 200, data: one };
    const isShown = (track: Track) =>
      key.length === 1 || track.preference === "star";
    return { status: 200, data: { data: tracks.filter(isShown) } };
  };

  let close = () => {};
  /** Go to a page. The API reads after one `delay`, and answers after another. */
  const open = (key: readonly unknown[], delay = () => 1) => {
    close();
    close = new QueryObserver(client, {
      queryKey: key,
      queryFn: async ({ signal }) => {
        // As the generated client does, so that leaving a page stops its read.
        void signal;
        const [before, after] = [delay(), delay()];
        await wait(before);
        const answer = read(key);
        await wait(after);
        return answer;
      },
    }).subscribe(() => {});
  };

  /** Rate a track. The API takes the write half way through `delay`. */
  const rate = (
    id: string,
    preference: State,
    { delay = 1, fails = false } = {},
  ) => {
    const before: State[] = [];
    void result.current({
      changes: new Map([[id, () => ({ preference })]]),
      send: async () => {
        await wait(delay / 2);
        if (!fails) saved.set(id, preference);
        await wait(delay / 2);
        if (fails) throw new Error("Refused");
      },
      errorLabel: "Failed",
      onSaved: (_response, old) => before.push(old.get(id)?.preference ?? null),
    });
    return before;
  };

  const shown = (key: readonly unknown[]) => client.getQueryData(key);
  /** Another device changes a track, and the app is told. */
  const elsewhere = (id: string, state: State) => {
    saved.set(id, state);
    void invalidateTags(client, ["tracks"]);
  };
  /** The window gets the focus back, for one: the page on screen reads again. */
  const refetch = () =>
    void client.refetchQueries({ type: "active" }, { cancelRefetch: false });
  return { elsewhere, refetch, saved, read, open, rate, shown };
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

const SEQUENCES = 25;

describe("useOptimisticWrite", () => {
  it("takes the old value from the newest copy in the cache", async () => {
    const { saved, open, rate } = setup();
    open(ALL);
    await pass(10);
    // Starred on another device.
    saved.set("a", "star");
    open(STARRED);
    await pass(10);

    const before = rate("a", "nah");
    await pass(10);

    expect(before).toEqual(["star"]);
  });

  it("refreshes a hidden list after the last write in a queue fails", async () => {
    const { open, rate, shown } = setup();
    open(STARRED);
    await pass(10);
    open(ALL);
    await pass(10);

    rate("a", "star");
    rate("b", "star", { fails: true });
    await pass(10);
    open(STARRED);
    await pass(10);

    expect(shown(STARRED)).toEqual({
      status: 200,
      data: { data: [{ id: "a", preference: "star" }] },
    });
  });

  it("shows the write on a page that loads before the write is saved", async () => {
    const { open, rate, shown } = setup();
    open(ALL);
    await pass(10);

    rate("a", "star", { delay: 100 });
    open(page("a"));
    await pass(10);

    expect(shown(page("a"))).toEqual({
      status: 200,
      data: { id: "a", preference: "star" },
    });
  });

  /** Mulberry32. The seed names the sequence, so a failure can be run again. */
  function randomFrom(seed: number) {
    let state = seed;
    return (below: number) => {
      state = (state + 0x6d2b79f5) | 0;
      let t = Math.imul(state ^ (state >>> 15), 1 | state);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return Math.floor((((t ^ (t >>> 14)) >>> 0) / 2 ** 32) * below);
    };
  }

  it("ends as the API has it, whatever order writes, reads, visits, and changes made elsewhere come in", async () => {
    const pages = [ALL, STARRED, page("a"), page("b")];
    const states: State[] = ["star", "yah", "nah", null];
    const wrong: string[] = [];

    for (let seed = 1; seed <= SEQUENCES; seed += 1) {
      const random = randomFrom(seed);
      const { elsewhere, refetch, read, open, rate, shown } = setup();
      const steps: string[] = [];
      const visit = (key: readonly unknown[]) => {
        steps.push(`open ${JSON.stringify(key)}`);
        open(key, () => 1 + random(40));
      };
      visit(ALL);
      await pass(50);
      for (let step = 0; step < 12; step += 1) {
        const kind = random(5);
        if (kind === 0) visit(pages[random(pages.length)]);
        else if (kind === 1) {
          steps.push("refetch");
          refetch();
        } else if (kind === 2) {
          const id = "abc"[random(3)];
          const state = states[random(states.length)];
          steps.push(`elsewhere ${id} ${state}`);
          elsewhere(id, state);
        } else {
          const id = "abc"[random(3)];
          const state = states[random(states.length)];
          const how = { delay: 2 + random(40), fails: random(4) === 0 };
          steps.push(`${id} ${state} ${JSON.stringify(how)}`);
          rate(id, state, how);
        }
        const gap = random(30);
        steps.push(`+${gap}`);
        await pass(gap);
      }
      await pass(2_000);
      for (const key of pages) {
        visit(key);
        await pass(100);
        if (JSON.stringify(shown(key)) !== JSON.stringify(read(key))) {
          wrong.push(
            `${seed}: ${JSON.stringify(key)} after ${steps.join(", ")}`,
          );
        }
      }
    }

    expect(wrong).toEqual([]);
  });
});
