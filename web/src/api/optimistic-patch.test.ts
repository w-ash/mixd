import {
  MutationObserver,
  QueryClient,
  QueryObserver,
} from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import { patchCachedEntities } from "./optimistic-patch";

type Track = { id: string; title: string; preference: string | null };

const COPIES = {
  listKey: ["/tracks"],
  detailKey: (id: string) => [`/tracks/${id}`],
};
const PAGE = ["/tracks", { page: 1 }];

const track = (id: string, preference: string | null): Track => ({
  id,
  title: `Track ${id}`,
  preference,
});
const page = (...tracks: Track[]) => ({
  status: 200,
  data: { data: tracks, total: tracks.length },
});

/** A list of three tracks in mixed states, and the detail of the first. */
function seededClient() {
  const client = new QueryClient();
  client.setQueryData(
    PAGE,
    page(track("a", "star"), track("b", null), track("c", "nah")),
  );
  client.setQueryData(["/tracks/a"], { status: 200, data: track("a", "star") });
  return client;
}

describe("patchCachedEntities", () => {
  it("shows several changes in the list and the detail, then restores each old value", async () => {
    const client = seededClient();

    const rollback = await patchCachedEntities<Track>(
      client,
      COPIES,
      new Map([
        ["a", { preference: "yah" }],
        ["b", { preference: "yah" }],
      ]),
    );
    expect(client.getQueryData(PAGE)).toEqual(
      page(track("a", "yah"), track("b", "yah"), track("c", "nah")),
    );
    expect(client.getQueryData(["/tracks/a"])).toEqual({
      status: 200,
      data: track("a", "yah"),
    });

    rollback();
    expect(client.getQueryData(PAGE)).toEqual(
      page(track("a", "star"), track("b", null), track("c", "nah")),
    );
    expect(client.getQueryData(["/tracks/a"])).toEqual({
      status: 200,
      data: track("a", "star"),
    });
  });

  it("keeps a later change to another track when the first one rolls back", async () => {
    const client = seededClient();

    const rollbackA = await patchCachedEntities<Track>(
      client,
      COPIES,
      new Map([["a", { preference: "nah" }]]),
    );
    await patchCachedEntities<Track>(
      client,
      COPIES,
      new Map([["c", { preference: "star" }]]),
    );
    rollbackA();

    expect(client.getQueryData(PAGE)).toEqual(
      page(track("a", "star"), track("b", null), track("c", "star")),
    );
  });

  it("stops a refetch from undoing the change, and lets a first load finish", async () => {
    const client = seededClient();
    const next = ["/tracks", { page: 2 }];
    const answers: (() => void)[] = [];
    const answerWith = (body: unknown) => () =>
      new Promise((resolve) => answers.push(() => resolve(body)));
    const refetch = client
      .fetchQuery({
        queryKey: PAGE,
        queryFn: answerWith(page(track("a", "star"))),
      })
      .catch(() => undefined);
    const firstLoad = client.fetchQuery({
      queryKey: next,
      queryFn: answerWith(page(track("z", null))),
    });

    await patchCachedEntities<Track>(
      client,
      COPIES,
      new Map([["a", { preference: "nah" }]]),
    );
    for (const answer of answers) answer();
    await Promise.all([refetch, firstLoad]);

    expect(client.getQueryData(PAGE)).toEqual(
      page(track("a", "nah"), track("b", null), track("c", "nah")),
    );
    expect(client.getQueryData(next)).toEqual(page(track("z", null)));
  });

  describe("with two changes to one track in flight", () => {
    /** Star track c, then yah it, over a list that the server still has as nah. */
    async function starThenYah() {
      const client = seededClient();
      const truth = page(
        track("a", "star"),
        track("b", null),
        track("c", "nah"),
      );
      const stop = new QueryObserver(client, {
        queryKey: PAGE,
        queryFn: async () => truth,
        staleTime: Number.POSITIVE_INFINITY,
      }).subscribe(() => {});
      const change = (preference: string) =>
        patchCachedEntities<Track>(
          client,
          COPIES,
          new Map([["c", { preference }]]),
        );
      const rollbackStar = await change("star");
      const rollbackYah = await change("yah");
      const shown = () =>
        client.getQueryData<typeof truth>(PAGE)?.data.data[2].preference;
      return { client, shown, rollbackStar, rollbackYah, stop };
    }

    it("keeps the newer change when the older one fails", async () => {
      const { shown, rollbackStar, stop } = await starThenYah();

      rollbackStar();
      expect(shown()).toBe("yah");
      stop();
    });

    it("reads the list again only once no other write is out", async () => {
      const { client, shown, rollbackStar, stop } = await starThenYah();
      // The failing write still counts while its `onError` runs.
      for (let i = 0; i < 2; i += 1) {
        void new MutationObserver(client, {
          mutationFn: () => new Promise(() => {}),
        }).mutate();
      }

      rollbackStar();
      expect(client.isFetching()).toBe(0);
      expect(shown()).toBe("yah");
      expect(client.getQueryState(PAGE)?.isInvalidated).toBe(true);
      stop();
    });

    it("ends on the server's value when both fail", async () => {
      const { shown, rollbackStar, rollbackYah, stop } = await starThenYah();

      rollbackStar();
      rollbackYah();
      await vi.waitFor(() => expect(shown()).toBe("nah"));
      stop();
    });
  });
});
