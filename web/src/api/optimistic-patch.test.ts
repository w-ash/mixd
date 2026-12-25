import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { showPendingWrite } from "./optimistic-patch";
import { createQueryClient } from "./query-client";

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

const set = (preference: string) => () => ({ preference });
const shownIn = (client: QueryClient, index: number) =>
  client.getQueryData<ReturnType<typeof page>>(PAGE)?.data.data[index]
    .preference;

describe("showPendingWrite", () => {
  it("shows several changes in the list and the detail, then restores each old value", async () => {
    const client = seededClient();

    const write = await showPendingWrite<Track>(
      client,
      COPIES,
      new Map([
        ["a", set("yah")],
        ["b", set("yah")],
      ]),
    );
    expect(client.getQueryData(PAGE)).toEqual(
      page(track("a", "yah"), track("b", "yah"), track("c", "nah")),
    );
    expect(client.getQueryData(["/tracks/a"])).toEqual({
      status: 200,
      data: track("a", "yah"),
    });

    write.rollBack();
    expect(client.getQueryData(PAGE)).toEqual(
      page(track("a", "star"), track("b", null), track("c", "nah")),
    );
    expect(client.getQueryData(["/tracks/a"])).toEqual({
      status: 200,
      data: track("a", "star"),
    });
  });

  it("changes an entity inside another resource, and in an answer older than the write", async () => {
    const client = createQueryClient();
    const key = ["/albums/x"];
    const album = (preference: string | null) => ({
      status: 200,
      data: { id: "x", tracks: [{ track: track("a", preference) }] },
    });
    const read = () =>
      client.fetchQuery({
        queryKey: key,
        queryFn: async () => album("star"),
        staleTime: 0,
      });
    await read();

    const write = await showPendingWrite<Track>(
      client,
      {
        ...COPIES,
        isOtherPage: ([path]) => path === "/albums/x",
      },
      new Map([["a", set("nah")]]),
    );
    expect(client.getQueryData(key)).toEqual(album("nah"));

    await read();
    expect(client.getQueryData(key)).toEqual(album("nah"));

    write.rollBack();
    expect(client.getQueryData(key)).toEqual(album("star"));
  });

  it("leaves a refetch of something else alone", async () => {
    const client = seededClient();
    client.setQueryData(["/artists"], { status: 200, data: "old" });
    const answer = Promise.withResolvers<unknown>();
    const refetch = client.fetchQuery({
      queryKey: ["/artists"],
      queryFn: () => answer.promise,
    });

    await showPendingWrite<Track>(
      client,
      { ...COPIES, isOtherPage: ([path]) => path === "/albums/x" },
      new Map([["a", set("nah")]]),
    );
    answer.resolve({ status: 200, data: "new" });

    expect(await refetch).toEqual({ status: 200, data: "new" });
  });

  it("restores a field that the newest copy does not have", async () => {
    const client = seededClient();
    const credit = { id: "a", title: "Track a" };
    client.setQueryData(
      ["/albums/x"],
      { status: 200, data: { id: "x", tracks: [credit] } },
      { updatedAt: Date.now() + 1_000 },
    );

    const write = await showPendingWrite<Track>(
      client,
      { ...COPIES, isOtherPage: ([path]) => path === "/albums/x" },
      new Map([["a", set("nah")]]),
    );
    expect(shownIn(client, 0)).toBe("nah");
    write.rollBack();

    expect(shownIn(client, 0)).toBe("star");
  });

  it("restores a field that holds an array", async () => {
    const client = new QueryClient();
    const tagged = (...tags: string[]) => ({
      status: 200,
      data: { id: "a", tags },
    });
    client.setQueryData(["/tracks/a"], tagged("autumn"));

    const write = await showPendingWrite<{ id: string; tags: string[] }>(
      client,
      COPIES,
      new Map([["a", ({ tags }) => ({ tags: [...tags, "low tide"] })]]),
    );
    expect(client.getQueryData(["/tracks/a"])).toEqual(
      tagged("autumn", "low tide"),
    );
    write.rollBack();

    expect(client.getQueryData(["/tracks/a"])).toEqual(tagged("autumn"));
  });

  it("keeps a later change to another track when the first one rolls back", async () => {
    const client = seededClient();

    const first = await showPendingWrite<Track>(
      client,
      COPIES,
      new Map([["a", set("nah")]]),
    );
    await showPendingWrite<Track>(
      client,
      COPIES,
      new Map([["c", set("star")]]),
    );
    first.rollBack();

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

    await showPendingWrite<Track>(client, COPIES, new Map([["a", set("nah")]]));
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
      const change = (preference: string) =>
        showPendingWrite<Track>(
          client,
          COPIES,
          new Map([["c", set(preference)]]),
        );
      const star = await change("star");
      const yah = await change("yah");
      return { star, yah, shown: () => shownIn(client, 2) };
    }

    it("keeps the newer change when the older one fails, and knows that it was never saved", async () => {
      const { star, yah, shown } = await starThenYah();

      star.rollBack();
      expect(shown()).toBe("yah");

      expect(yah.confirm().get("c")?.preference).toBe("nah");
      expect(shown()).toBe("yah");
    });

    it("goes back to the older change when only the newer one fails", async () => {
      const { star, yah, shown } = await starThenYah();

      expect(star.confirm().get("c")?.preference).toBe("nah");
      yah.rollBack();

      expect(shown()).toBe("star");
    });

    it("ends on the saved value when both fail", async () => {
      const { star, yah, shown } = await starThenYah();

      star.rollBack();
      yah.rollBack();

      expect(shown()).toBe("nah");
    });
  });
});
