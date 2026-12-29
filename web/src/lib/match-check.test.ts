import { describe, expect, it } from "vitest";

import type { ConnectorMappingSchema } from "#/api/generated/model";

import { matchDoubt } from "./match-check";

const mapping = (
  title: string,
  overrides: Partial<ConnectorMappingSchema> = {},
) =>
  ({
    connector_track_title: title,
    confidence: 95,
    origin: "automatic",
    ...overrides,
  }) as ConnectorMappingSchema;

describe("matchDoubt", () => {
  it.each([
    ["Déjà Vu", "deja vu"],
    ["Don’t Stop", "Don't Stop"],
    ["Rust & Honey", "Rust and Honey"],
    ["Kelp (feat. Ada Quill)", "Kelp"],
    ["Kelp", "Kelp ft. Ada Quill"],
    ["Kelp - Remastered 2011", "Kelp"],
    ["Kelp - 2011 Remaster", "Kelp"],
    ["Kelp (2011 Remastered Version)", "Kelp"],
    ["Kelp [Digitally Remastered]", "Kelp"],
    ["Kelp feat. Ada Quill - Live", "Kelp (Live)"],
    ["!!!", "!!!"],
    ["Stay (with Ada Quill)", "STAY"],
    ["Kelp – Remastered", "Kelp"],
    ["Kelp — Remastered 2011", "Kelp"],
    ["Kelp ft. Ada Quill – Remastered", "Kelp"],
    ["Ørsted", "Orsted"],
    ["Straße", "Strasse"],
    ["Łódź", "Lodz"],
    ["Æther", "Aether"],
    ["Kelp, Pt. 2", "Kelp Part 2"],
    ["Kelp Pt. II", "Kelp, Part II"],
    ["Kelp (Album Version)", "Kelp"],
    ["Kelp - Single Version", "Kelp"],
    ["Kelp (Original Mix)", "Kelp"],
    ["Kelp [Bonus Track]", "Kelp"],
    ["Kelp - Single Version - 2011 Remaster", "Kelp"],
  ])("trusts %j for %j", (service, own) => {
    expect(matchDoubt(mapping(service), own)).toBeNull();
  });

  it.each([
    ["Kelp (Live at Vega)", "Kelp"],
    ["Kelp - Halden Remix", "Kelp"],
    ["Kelp (Live) [Remastered]", "Kelp"],
    ["Kelp ft. Ada Quill (Live)", "Kelp"],
    ["Kelp - Mono", "Kelp"],
    ["Kelp – Live", "Kelp"],
    ["Kelp (Radio Edit)", "Kelp"],
    ["Kelp (Acoustic)", "Kelp"],
    ["Kelp - Demo", "Kelp"],
    ["Kelp (Instrumental)", "Kelp"],
    ["Kelp (Live) - Single Version", "Kelp"],
    ["Kelp Pt. 2", "Kelp Pt. 3"],
    // Without a bracket, "with" is a word of the title.
    ["Dancing with Ada", "Dancing"],
    ["Saltmarsh", "Kelp"],
    ["???", "!!!"],
    ["東京", "大阪"],
  ])("doubts %j for %j", (service, own) => {
    expect(matchDoubt(mapping(service), own)).toBe("title");
  });

  it("doubts a match below 80 percent, whatever the title", () => {
    expect(matchDoubt(mapping("Kelp", { confidence: 79 }), "Kelp")).toBe(
      "confidence",
    );
    expect(matchDoubt(mapping("Kelp", { confidence: 80 }), "Kelp")).toBeNull();
  });

  it("trusts a match that the user made or accepted", () => {
    expect(
      matchDoubt(
        mapping("Saltmarsh", { confidence: 55, origin: "manual_override" }),
        "Kelp",
      ),
    ).toBeNull();
  });

  it("says nothing about a service that gives no title", () => {
    expect(matchDoubt(mapping(""), "Kelp")).toBeNull();
  });
});
