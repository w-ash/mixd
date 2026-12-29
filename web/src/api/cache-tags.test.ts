/**
 * Behaviour of the rule table: what a path resolves to, and what a write dirties.
 *
 * Coverage — that every real endpoint resolves at all — is `cache-tags.parity.
 * test.ts`, which drives off the generated client rather than a second list here.
 */

import { describe, expect, it } from "vitest";

import { tagsForPath, writeTags } from "./cache-tags";

describe("read dependencies", () => {
  it("gives a collection its family and no member tag", () => {
    expect(tagsForPath("/api/v1/playlists")).toEqual(["playlists", "tracks"]);
  });

  it("scopes an entity path to that entity", () => {
    expect(tagsForPath("/api/v1/playlists/abc123")).toContain(
      "playlists:abc123",
    );
  });

  it("scopes a sub-resource to its owning entity, not to itself", () => {
    const tags = tagsForPath("/api/v1/playlists/abc123/tracks");
    expect(tags).toContain("playlists:abc123");
    expect(tags).not.toContain("tracks:abc123");
  });

  it("declares cross-resource dependencies on the read side", () => {
    // Tagging a track changes the tag list, so the tag list says it depends on
    // tracks — no write-side fanout map needed.
    expect(tagsForPath("/api/v1/tags")).toContain("tracks");
    expect(tagsForPath("/api/v1/tracks")).toContain("tags");
  });

  it("refetches an album when one of its inline tracks changes", () => {
    const tags = tagsForPath("/api/v1/albums/abc123");
    expect(tags).toEqual([
      "albums",
      "tracks",
      "plays",
      "tags",
      "playlists",
      "albums:abc123",
    ]);
  });

  it("reads what plays again after a connection changes, not after each action", () => {
    expect(tagsForPath("/api/v1/now-playing")).toEqual(["connectors"]);
    expect(writeTags("/api/v1/now-playing/{action}")).toEqual([]);
  });

  it("treats a mark on the playing song as a write to tracks", () => {
    expect(writeTags("/api/v1/now-playing/track")).toEqual(["tracks"]);
    expect(tagsForPath("/api/v1/now-playing/track")).toEqual([
      "tracks",
      "tags",
    ]);
  });

  it("keeps the workflow node catalog off the workflow write path", () => {
    expect(tagsForPath("/api/v1/workflows/nodes")).toEqual([
      "workflow-catalog",
    ]);
    expect(writeTags("/api/v1/workflows/{workflow_id}")).not.toContain(
      "workflow-catalog",
    );
  });

  it("keeps the live connector-playlist proxy off the play-import path", () => {
    expect(tagsForPath("/api/v1/connectors/spotify/playlists")).toContain(
      "connector-playlists",
    );
    expect(tagsForPath("/api/v1/connectors")).toEqual(["connectors"]);
  });

  it.each(["tracks", "albums", "artists", "stats"])(
    "refetches %s when a write can bring a song into the library",
    (family) => {
      const writes = [
        "/api/v1/tracks/{track_id}/preference",
        "/api/v1/tags/{tag}",
        "/api/v1/playlists/{playlist_id}/tracks",
      ];
      const tags = tagsForPath(`/api/v1/${family}`);
      for (const write of writes) {
        expect(tags, write).toEqual(
          expect.arrayContaining([...writeTags(write)]),
        );
      }
      expect(tags).toContain("plays");
    },
  );

  it("ties sync targets to the connector family, not schedules", () => {
    // The payload has no schedule-derived field — only `connection`, which is
    // connector state — so a schedule write must not force a per-user token
    // read, but a connect/disconnect must refetch it.
    expect(tagsForPath("/api/v1/sync/targets")).toEqual(["connectors"]);
    expect(writeTags("/api/v1/sync/targets")).toEqual(["connectors"]);
  });

  it("reads the waiting likes again after a rating or a new setting", () => {
    expect(tagsForPath("/api/v1/imports/checkpoints")).toEqual([
      "checkpoints",
      "tracks",
      "settings",
    ]);
  });
});

describe("write tags", () => {
  it("dirties only the family the route owns", () => {
    expect(writeTags("/api/v1/tags/{tag}")).toEqual(["tags"]);
    expect(writeTags("/api/v1/tracks/{track_id}/tags")).toEqual(["tracks"]);
  });

  it.each([
    "/api/v1/sync/targets/{target}/run",
    "/api/v1/imports/spotify/history",
    "/api/v1/connectors/{service}/playlists/import",
    "/api/v1/playlists/{playlist_id}/links/{link_id}/sync",
    "/api/v1/operation-runs/{run_id}/retry-failed",
  ])("puts the run that %s starts on the activity list", (route) => {
    expect(writeTags(route)).toEqual(["operation-runs"]);
  });

  it("does not take a sync preview for a run", () => {
    expect(
      writeTags("/api/v1/playlists/{playlist_id}/links/{link_id}/sync/preview"),
    ).toEqual([]);
  });

  it("is empty for a route with no cache involvement", () => {
    expect(writeTags("/api/v1/workflows/validate")).toEqual([]);
  });
});
