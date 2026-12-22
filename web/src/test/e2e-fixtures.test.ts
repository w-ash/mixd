/**
 * Contract for the Playwright fixtures in `web/e2e/fixtures/`.
 *
 * `tsconfig` only includes `src/`, so this import is what type-checks them: a
 * schema change that breaks a fixture is a `tsc` error. The tests cover what
 * types can't see. A request that finds no mock gets a 404, and a page audit
 * would capture that error state without a complaint.
 */
import { describe, expect, it } from "vitest";

import {
  makeEntries,
  playlistDetail,
} from "../../e2e/fixtures/playlist-detail";
import {
  type ApiMocks,
  json,
  type MockRequest,
  matchMock,
  paged,
  sse,
} from "../../e2e/fixtures/route-mock";
import { mocksOf, populatedApp, SCENARIOS } from "../../e2e/fixtures/scenarios";

const [openapi] = Object.values(
  import.meta.glob<{ paths: Record<string, object> }>("../../openapi.json", {
    eager: true,
    import: "default",
  }),
);

const request = (query: string): MockRequest => ({
  params: {},
  query: new URLSearchParams(query),
  body: null,
});

describe("page fixtures", () => {
  it("mock only endpoints that the API has", () => {
    const real = Object.entries(openapi.paths).flatMap(([path, methods]) =>
      Object.keys(methods).map(
        (method) => `${method.toUpperCase()} ${path.replace("/api/v1", "")}`,
      ),
    );
    const mocked = [populatedApp, ...SCENARIOS.map(mocksOf)];

    const unknown = mocked
      .flatMap((mocks) => Object.keys(mocks))
      .filter((endpoint) => !real.includes(endpoint));

    expect(real).toContain("GET /tracks/{track_id}");
    expect(unknown).toEqual([]);
  });
});

describe("error scenarios", () => {
  it("never answer with a 5xx, which the app retries before it shows an error", () => {
    const retried = SCENARIOS.filter((scenario) =>
      Object.values(mocksOf(scenario)).some(
        (mock) =>
          typeof mock !== "function" &&
          mock.kind === "json" &&
          mock.status >= 500,
      ),
    );
    expect(retried.map((s) => s.name)).toEqual([]);
  });
});

describe("a long playlist", () => {
  it("arrives whole when the page asks for no limit, with no repeated track", async () => {
    const mocks = playlistDetail([], makeEntries(5000));
    const mock = mocks["GET /playlists/{playlist_id}/tracks"];
    if (typeof mock !== "function") throw new Error("expected a handler");

    const res = await mock(request(""));

    if (res.kind !== "json") throw new Error(`expected json, got ${res.kind}`);
    const { data } = res.body as { data: ReturnType<typeof makeEntries> };
    for (const values of [
      data.map((entry) => entry.id),
      data.map((entry) => entry.track.id),
      data.map((entry) => entry.track.title),
    ]) {
      expect(new Set(values).size).toBe(5000);
    }
  });
});

describe("matchMock", () => {
  const mocks: ApiMocks = {
    "GET /workflows/{workflow_id}": json("detail"),
    "GET /workflows/active-runs": json("active"),
    "DELETE /tracks/{track_id}/tags/{tag}": json(undefined, 204),
  };

  it("prefers a literal segment over a parameter, in any order", () => {
    expect(matchMock(mocks, "GET", "/workflows/active-runs")?.mock).toEqual(
      json("active"),
    );
    expect(matchMock(mocks, "GET", "/workflows/wf-1")).toEqual({
      mock: json("detail"),
      params: { workflow_id: "wf-1" },
    });
  });

  it("decodes every path parameter", () => {
    const match = matchMock(mocks, "DELETE", "/tracks/t1/tags/mood%3Alow");
    expect(match?.params).toEqual({ track_id: "t1", tag: "mood:low" });
  });

  it("finds nothing for another method or a longer path", () => {
    expect(matchMock(mocks, "PATCH", "/workflows/wf-1")).toBeUndefined();
    expect(matchMock(mocks, "GET", "/workflows/wf-1/runs")).toBeUndefined();
  });
});

describe("paged", () => {
  it("returns the requested window and the full total", () => {
    const list = paged(["a", "b", "c"], { limit: 2 });

    expect(list(request("offset=1"))).toEqual(
      json({
        data: ["b", "c"],
        total: 3,
        limit: 2,
        offset: 1,
        next_cursor: null,
      }),
    );
  });
});

describe("sse", () => {
  it("writes frames that the app's parser reads, named or not", () => {
    expect(
      sse([{ event: "complete", data: { ok: true } }, { data: 1 }]),
    ).toEqual({
      kind: "sse",
      body: 'id: 1\nevent: complete\ndata: {"ok":true}\n\nid: 2\ndata: 1\n\n',
    });
  });
});
