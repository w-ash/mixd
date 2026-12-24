import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PlayHistogramResponseBucket } from "#/api/generated/model/playHistogramResponseBucket";

import { PlaysBarChart } from "./PlaysBarChart";

const BINS = [
  { bucket_start: "2026-08-01T00:00:00Z", count: 4 },
  { bucket_start: "2026-08-02T00:00:00Z", count: 9 },
];

/** Point at a bin's bar, west of UTC. The API sends local time, with no offset. */
async function hoverBin(
  bucket: PlayHistogramResponseBucket,
  bucket_start: string,
) {
  vi.stubEnv("TZ", "America/Los_Angeles");
  const { container } = render(
    <PlaysBarChart
      bins={[{ bucket_start, count: 358 }]}
      bucket={bucket}
      width={400}
    />,
  );
  const chart = container.querySelector(".recharts-wrapper") as Element;
  fireEvent.mouseMove(chart, { clientX: 200, clientY: 60 });
  return {
    axis: container.querySelector(".recharts-cartesian-axis-tick-value")
      ?.textContent,
    tooltip: (await screen.findByText("358 plays")).previousElementSibling,
  };
}

afterEach(() => vi.unstubAllEnvs());

describe("PlaysBarChart", () => {
  // "Jul 14" for July 2014 reads as a day with thousands of plays.
  it("labels a month with its full year", async () => {
    const { axis, tooltip } = await hoverBin("month", "2014-07-01T00:00:00");
    expect(axis).toBe("Jul 2014");
    expect(tooltip).toHaveTextContent(/^Jul 2014$/);
  });

  it("names a week by its first and last day in the tooltip", async () => {
    const { axis, tooltip } = await hoverBin("week", "2014-12-29T00:00:00");
    expect(axis).toBe("Dec 29");
    expect(tooltip).toHaveTextContent(/^Dec 29, 2014 – Jan 4, 2015$/);
  });

  it("gives a day its year in the tooltip", async () => {
    const { axis, tooltip } = await hoverBin("day", "2014-07-14T00:00:00");
    expect(axis).toBe("Jul 14");
    expect(tooltip).toHaveTextContent(/^Jul 14, 2014$/);
  });

  it("fires onBarClick with the clicked bin's start", () => {
    const onBarClick = vi.fn();
    // Fixed width: jsdom gives ResponsiveContainer zero size.
    const { container } = render(
      <PlaysBarChart
        bins={BINS}
        bucket="day"
        onBarClick={onBarClick}
        width={400}
      />,
    );

    const bars = container.querySelectorAll(".recharts-bar-rectangle");
    expect(bars.length).toBe(2);
    fireEvent.click(bars[1]);
    expect(onBarClick).toHaveBeenCalledWith("2026-08-02T00:00:00Z");
  });

  it("renders nothing for an empty histogram", () => {
    const { container } = render(
      <PlaysBarChart bins={[]} bucket="day" width={400} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
