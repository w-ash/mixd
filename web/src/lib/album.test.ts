import { describe, expect, it } from "vitest";

import { makeLibraryTrack } from "#/test/factories";

import { albumPlaces, albumTypeLabel } from "./album";

describe("albumTypeLabel", () => {
  it("names the primary type, then the secondary ones", () => {
    expect(
      albumTypeLabel({ album_type: "ep", secondary_types: ["dj-mix", "live"] }),
    ).toBe("EP, DJ mix, Live");
    expect(
      albumTypeLabel({ album_type: null, secondary_types: [] }),
    ).toBeNull();
  });
});

describe("albumPlaces", () => {
  const listed = (...places: [disc: number | null, number: number | null][]) =>
    albumPlaces(
      places.map(([disc_number, track_number], i) => ({
        disc_number,
        track_number,
        track: makeLibraryTrack({ id: String(i) }),
      })),
    );
  const headings = (places: ReturnType<typeof listed>) =>
    [...places.values()].map(({ heading }) => heading);

  it("heads the first track of each disc, and the tracks with no number", () => {
    const places = listed([null, 1], [1, 2], [2, 1], [2, 2], [null, null]);

    expect(headings(places)).toEqual([
      "Disc 1",
      undefined,
      "Disc 2",
      undefined,
      "Other tracks",
    ]);
    expect([...places.values()].map(({ number }) => number)).toEqual([
      1,
      2,
      1,
      2,
      null,
    ]);
  });

  it("has no headings on a single disc", () => {
    expect(headings(listed([1, 1], [null, 2], [null, null]))).toEqual([
      undefined,
      undefined,
      undefined,
    ]);
  });

  it("names the disc of a library that holds only the second one", () => {
    expect(headings(listed([2, 4], [2, 5]))).toEqual(["Disc 2", undefined]);
  });
});
