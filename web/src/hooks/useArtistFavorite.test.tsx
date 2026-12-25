import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { expect, it } from "vitest";

import { createQueryClient } from "#/api/query-client";
import { makeArtistSummary } from "#/test/factories";
import { server } from "#/test/setup";
import { useArtistFavorite } from "./useArtistFavorite";

const LIST = ["/api/v1/artists"];
const ALBUMS = ["/api/v1/albums"];
const answer = (data: unknown) => ({ status: 200, data });

function setup() {
  const client = createQueryClient();
  const { result } = renderHook(useArtistFavorite, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
  client.setQueryData(
    LIST,
    answer({ data: [makeArtistSummary({ id: "one", is_favorited: false })] }),
  );
  const isFavorited = () =>
    client.getQueryData<{ data: { data: { is_favorited: boolean }[] } }>(LIST)
      ?.data.data[0].is_favorited;
  return { client, toggle: result.current.toggle, isFavorited };
}

it("goes back when the write fails, also after a page that only names the artist", async () => {
  const { client, toggle, isFavorited } = setup();
  const failed = Promise.withResolvers<void>();
  server.use(
    http.post("*/api/v1/artists/one/favorite", async () => {
      await failed.promise;
      return HttpResponse.error();
    }),
  );
  // The page of another artist lists it without its favorite.
  client.setQueryData(
    ["/api/v1/artists/other"],
    answer({
      ...makeArtistSummary({ id: "other" }),
      others: [{ id: "one", name: "Meridian" }],
    }),
    { updatedAt: Date.now() + 1_000 },
  );

  act(() => toggle("one", false));
  await waitFor(() => expect(isFavorited()).toBe(true));
  failed.resolve();

  await waitFor(() => expect(isFavorited()).toBe(false));
});

it("does not stop a read that has no artist in it", async () => {
  const { client, toggle, isFavorited } = setup();
  server.use(
    http.post(
      "*/api/v1/artists/one/favorite",
      () => new Promise<never>(() => {}),
    ),
  );
  client.setQueryData(ALBUMS, answer("old"));
  const albums = Promise.withResolvers<unknown>();
  const refetch = client.fetchQuery({
    queryKey: ALBUMS,
    queryFn: () => albums.promise,
    staleTime: 0,
  });

  act(() => toggle("one", false));
  await waitFor(() => expect(isFavorited()).toBe(true));
  albums.resolve(answer("new"));

  expect(await refetch).toEqual(answer("new"));
});
