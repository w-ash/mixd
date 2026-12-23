/**
 * One route mocker for every spec that runs without a backend.
 *
 * A spec describes the API as {@link ApiMocks}: a map from an endpoint, spelled
 * as in `openapi.json` without the `/api/v1` prefix, to its answer. Spread one
 * map over another to change one endpoint and keep the rest.
 *
 * Playwright is imported for its types only, so the Vitest tests can load the
 * fixtures.
 */
import type { Page, Request, Route } from "@playwright/test";

const API_PREFIX = "/api/v1";

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

/** One canned answer. `pending` never arrives, so the page stays loading. */
export type MockResponse =
  | { kind: "json"; status: number; body: unknown }
  | { kind: "sse"; body: string }
  | { kind: "pending" };

export interface MockRequest {
  /** Path parameters, by their `openapi.json` name. */
  params: Record<string, string>;
  query: URLSearchParams;
  /** Parsed JSON body, or null. */
  body: unknown;
}

/** A handler reads the request, so a spec can check a write and change state. */
type MockHandler = (
  request: MockRequest,
) => MockResponse | Promise<MockResponse>;

export type Mock = MockResponse | MockHandler;

export type ApiMocks = { [endpoint: `${Method} /${string}`]: Mock };

// ─── Answers ─────────────────────────────────────────────────────────────────

export const json = (body: unknown, status = 200): MockResponse => ({
  kind: "json",
  status,
  body,
});

/** The API's error envelope. */
export const errorRes = (
  status: number,
  code: string,
  message: string,
): MockResponse => json({ error: { code, message } }, status);

export const pending = (): MockResponse => ({ kind: "pending" });

export interface SSEFrame {
  /** Absent on the chat stream, whose payload carries its own `type`. */
  event?: string;
  data: unknown;
}

/** A complete event stream, in the frame format that the app's parser reads. */
export const sse = (
  frames: SSEFrame[],
): Extract<MockResponse, { kind: "sse" }> => ({
  kind: "sse",
  body: frames
    .map(({ event, data }, i) => {
      const name = event ? `event: ${event}\n` : "";
      return `id: ${i + 1}\n${name}data: ${JSON.stringify(data)}\n\n`;
    })
    .join(""),
});

/**
 * A list endpoint that obeys `limit` and `offset`, as the API does. `extra` adds
 * fields to the envelope; `limit` is the endpoint's own default.
 */
export const paged =
  (
    items: unknown[],
    {
      limit: defaultLimit = 50,
      extra,
    }: { limit?: number; extra?: (query: URLSearchParams) => object } = {},
  ): MockHandler =>
  ({ query }) => {
    const limit = Number(query.get("limit") ?? defaultLimit);
    const offset = Number(query.get("offset") ?? 0);
    return json({
      data: items.slice(offset, offset + limit),
      total: items.length,
      limit,
      offset,
      next_cursor: null,
      ...extra?.(query),
    });
  };

// ─── Routing ─────────────────────────────────────────────────────────────────

/** Find the mock for a request. A literal segment wins over a `{parameter}`. */
export function matchMock(mocks: ApiMocks, method: string, path: string) {
  const segments = path.split("/");
  let best: { mock: Mock; params: Record<string, string> } | undefined;

  for (const [endpoint, mock] of Object.entries(mocks)) {
    const [verb, template] = endpoint.split(" ");
    const parts = template.split("/");
    if (verb !== method || parts.length !== segments.length) continue;

    const params: Record<string, string> = {};
    const matches = parts.every((part, i) => {
      if (!part.startsWith("{")) return part === segments[i];
      params[part.slice(1, -1)] = decodeURIComponent(segments[i]);
      return true;
    });
    if (!matches) continue;
    if (!best || Object.keys(params).length < Object.keys(best.params).length) {
      best = { mock, params };
    }
  }
  return best;
}

const UNMOCKED = errorRes(404, "NOT_FOUND", "Unmocked endpoint");

function fulfill(
  route: Route,
  res: Exclude<MockResponse, { kind: "pending" }>,
) {
  if (res.kind === "sse") {
    return route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: res.body,
    });
  }
  return route.fulfill({
    status: res.status,
    contentType: "application/json",
    body: JSON.stringify(res.body),
  });
}

/**
 * Answer every backend call from `mocks`. Vite serves everything else.
 *
 * Two details are load-bearing:
 *  - Only `/api/v1/` at the root is the backend. Vite serves the app's own
 *    source under `/src/api/`, so a bare `/api/` match takes over the module
 *    graph and React never mounts.
 *  - An unmocked call gets a 404, not a 503. `query-client` retries
 *    `status >= 500`, and those retries keep the page from settling.
 *
 * Returns `idle`, which waits until the page has started and finished no request
 * for 500 ms, and its scripts are idle too: a slow machine can render for longer
 * than that before the next request. Unlike `networkidle`, it ignores the calls
 * that a mock holds open, so it also settles a loading state. `unmocked` lists the calls that found no
 * mock, so far.
 */
export async function installApi(page: Page, mocks: ApiMocks) {
  const unmocked: string[] = [];
  const inFlight = new Set<Request>();
  let quietSince = Date.now();
  const finish = (request: Request) => {
    inFlight.delete(request);
    quietSince = Date.now();
  };
  page.on("request", (request) => inFlight.add(request));
  page.on("requestfinished", finish);
  page.on("requestfailed", finish);

  await page.route(/^https?:\/\/[^/]+\/api\/v1\//, async (route) => {
    const request = route.request();
    // From here on the mock decides how long the answer takes.
    finish(request);
    const { pathname, searchParams } = new URL(request.url());
    const path = pathname.slice(API_PREFIX.length);
    const match = matchMock(mocks, request.method(), path);
    if (!match) unmocked.push(`${request.method()} ${path}`);
    const { mock, params } = match ?? { mock: UNMOCKED, params: {} };
    const res =
      typeof mock === "function"
        ? await mock({
            params,
            query: searchParams,
            body: request.postData() ? request.postDataJSON() : null,
          })
        : mock;
    if (res.kind !== "pending") await fulfill(route, res);
  });

  return {
    unmocked,
    idle: async () => {
      let settledAt: number;
      do {
        while (inFlight.size > 0 || Date.now() - quietSince < 500) {
          await new Promise((resolve) => setTimeout(resolve, 50));
        }
        settledAt = quietSince;
        await page.evaluate(
          () => new Promise((resolve) => requestIdleCallback(resolve)),
        );
      } while (inFlight.size > 0 || quietSince !== settledAt);
    },
  };
}
