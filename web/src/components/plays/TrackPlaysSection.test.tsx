import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { server } from "#/test/setup";
import { renderWithProviders, screen, waitFor } from "#/test/test-utils";

import { TrackPlaysSection } from "./TrackPlaysSection";

const TRACK_ID = "0198c0de-0000-7000-8000-000000000001";

function overridePlays(events: unknown[], next_cursor: string | null = null) {
  server.use(
    http.get("*/api/v1/plays", () =>
      HttpResponse.json(
        { data: events, limit: 50, next_cursor },
        { status: 200 },
      ),
    ),
  );
}

function overrideHistogram(bins: { bucket_start: string; count: number }[]) {
  server.use(
    http.get("*/api/v1/plays/histogram", () =>
      HttpResponse.json({ bins, bucket: "week" }, { status: 200 }),
    ),
  );
}

function makeEvent(overrides: Record<string, unknown> = {}) {
  return {
    id: crypto.randomUUID(),
    track_id: TRACK_ID,
    title: "Track",
    artists: "Artist",
    played_at: new Date().toISOString(),
    ms_played: null,
    service: "spotify",
    source_services: ["spotify"],
    ...overrides,
  };
}

describe("TrackPlaysSection", () => {
  it("renders recent plays and the view-all link", async () => {
    overridePlays([makeEvent()]);
    overrideHistogram([]);

    renderWithProviders(
      <TrackPlaysSection trackId={TRACK_ID} summary={{ total_plays: 3 }} />,
    );

    await waitFor(() => {
      expect(screen.getByText("Today")).toBeInTheDocument();
    });
    expect(
      screen.getByRole("link", { name: /View all plays/ }),
    ).toHaveAttribute("href", `/library/plays?track_id=${TRACK_ID}`);
  });

  it("skips the chart below the play threshold", async () => {
    overridePlays([makeEvent()]);
    let histogramRequests = 0;
    server.use(
      http.get("*/api/v1/plays/histogram", () => {
        histogramRequests += 1;
        return HttpResponse.json(
          {
            bins: [{ bucket_start: "2026-08-03T00:00:00Z", count: 4 }],
            bucket: "week",
          },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(
      <TrackPlaysSection trackId={TRACK_ID} summary={{ total_plays: 4 }} />,
    );

    await waitFor(() => {
      expect(screen.getByText("Today")).toBeInTheDocument();
    });
    // Below 5 plays the histogram is never fetched, so no chart can render.
    expect(histogramRequests).toBe(0);
    expect(screen.queryByTestId("plays-bar-chart")).toBeNull();
  });

  it("renders the chart at the 5-play threshold", async () => {
    overridePlays([makeEvent()]);
    overrideHistogram([
      { bucket_start: "2026-08-03T00:00:00Z", count: 4 },
      { bucket_start: "2026-08-10T00:00:00Z", count: 1 },
    ]);

    renderWithProviders(
      <TrackPlaysSection trackId={TRACK_ID} summary={{ total_plays: 5 }} />,
    );

    await waitFor(() => {
      expect(screen.getByText("Today")).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByTestId("plays-bar-chart")).toBeInTheDocument();
    });
  });

  it("says one play in one sentence, with no list to repeat it", () => {
    renderWithProviders(
      <TrackPlaysSection
        trackId={TRACK_ID}
        summary={{
          total_plays: 1,
          first_played: "2024-01-10T14:00:00Z",
          last_played: "2024-01-10T14:00:00Z",
        }}
      />,
    );

    expect(screen.getByText("1 play")).toBeInTheDocument();
    expect(screen.getByText("Played Jan 10, 2024")).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("shows the last five days with a play, a day with several once", async () => {
    const at = (day: number, hour: number) =>
      new Date(2024, 0, day, hour).toISOString();
    overridePlays([
      makeEvent({ played_at: at(20, 9) }),
      makeEvent({ played_at: at(20, 8) }),
      ...[19, 18, 17, 16, 15].map((day) =>
        makeEvent({ played_at: at(day, 9) }),
      ),
    ]);
    renderWithProviders(
      <TrackPlaysSection trackId={TRACK_ID} summary={{ total_plays: 4 }} />,
    );

    const list = await screen.findByRole("list", { name: "Recent plays" });
    expect([...list.children].map((day) => day.textContent)).toEqual([
      "Sat, Jan 20, 2024×2",
      "Fri, Jan 19, 2024",
      "Thu, Jan 18, 2024",
      "Wed, Jan 17, 2024",
      "Tue, Jan 16, 2024",
    ]);
  });

  it("doesn't pass off a count as whole when the day has more plays than were read", async () => {
    overridePlays([makeEvent(), makeEvent()], "more");
    renderWithProviders(
      <TrackPlaysSection trackId={TRACK_ID} summary={{ total_plays: 4 }} />,
    );

    expect(await screen.findByText("×2+")).toBeInTheDocument();
  });
});
