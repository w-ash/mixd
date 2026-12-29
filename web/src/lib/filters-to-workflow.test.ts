import { describe, expect, it } from "vitest";
import type { WorkflowDefSchemaInput } from "#/api/generated/model/workflowDefSchemaInput";
import type { WorkflowTaskDefSchemaInput } from "#/api/generated/model/workflowTaskDefSchemaInput";
import savedFilter from "./__fixtures__/saved-filter-workflow.json";
import {
  filtersToWorkflowDef,
  summarizeFilters,
  toWorkflowId,
} from "./filters-to-workflow";

/** Serializer always populates tasks; helpers narrow the generated optional type. */
function tasksOf(wf: WorkflowDefSchemaInput): WorkflowTaskDefSchemaInput[] {
  if (!wf.tasks) throw new Error("expected serialized workflow to have tasks");
  return wf.tasks;
}

function findTask(
  wf: WorkflowDefSchemaInput,
  type: string,
): WorkflowTaskDefSchemaInput {
  const task = tasksOf(wf).find((t) => t.type === type);
  if (!task) throw new Error(`no task of type ${type} in workflow`);
  return task;
}

describe("toWorkflowId", () => {
  it("produces a stable slug from a display name", () => {
    expect(toWorkflowId("My Starred Chill Mix")).toBe("my_starred_chill_mix");
  });

  it("collapses runs of non-alnum characters", () => {
    expect(toWorkflowId("Hi -- there!!!")).toBe("hi_there");
  });

  it("strips leading/trailing underscores", () => {
    expect(toWorkflowId("!!! hi !!!")).toBe("hi");
  });

  it("falls back when the name collapses to empty", () => {
    expect(toWorkflowId("!!!")).toBe("saved_filter");
  });
});

describe("filtersToWorkflowDef", () => {
  // test_validation.py puts the same file through the server's validation.
  it("writes what the server accepts", () => {
    expect(
      filtersToWorkflowDef(
        { preference: "star", tags: ["mood:late"] },
        { name: "Late Stars", service: "apple" },
      ),
    ).toEqual(savedFilter);
  });

  it("preference-only → source.preferred_tracks + limit + destination", () => {
    const wf = filtersToWorkflowDef(
      { preference: "star" },
      { name: "Starred", service: "apple" },
    );

    expect(wf.id).toBe("starred");
    expect(wf.name).toBe("Starred");
    expect(tasksOf(wf)).toHaveLength(3);

    const [source, limit, destination] = tasksOf(wf);
    expect(source).toMatchObject({
      id: "source",
      type: "source.preferred_tracks",
      config: { states: ["star"], sort_by: "rated_at_desc", limit: 100 },
    });
    expect(limit).toMatchObject({
      id: "limit",
      type: "selector.limit_tracks",
      upstream: ["source"],
    });
    expect(destination).toMatchObject({
      id: "create_playlist",
      type: "destination.create_playlist",
      upstream: ["limit"],
    });
    expect(destination?.config?.connector).toBe("apple");
  });

  it("keeps the playlist in mixd without a service", () => {
    const wf = filtersToWorkflowDef({}, { name: "Local" });

    expect(tasksOf(wf).at(-1)?.config).not.toHaveProperty("connector");
  });

  it("starts from Yah and Star without a chosen rating", () => {
    const wf = filtersToWorkflowDef({}, { name: "Good Ones" });

    expect(tasksOf(wf)[0]).toEqual({
      id: "source",
      type: "source.preferred_tracks",
      config: {
        states: ["yah", "star"],
        sort_by: "rated_at_desc",
        limit: 100,
      },
    });
  });

  it("limits after the tag filter, so no song with the tag is lost", () => {
    const wf = filtersToWorkflowDef(
      { preference: "star", tags: ["mood:chill"] },
      { name: "Starred Chill" },
    );

    expect(tasksOf(wf)[0].config).not.toHaveProperty("limit");
    expect(findTask(wf, "selector.limit_tracks").config).toMatchObject({
      count: 100,
    });
  });

  it("tag-only → preferred_tracks + enricher.tags + filter.by_tag + limit + destination", () => {
    const wf = filtersToWorkflowDef(
      { tags: ["mood:chill"], tagMode: "and" },
      { name: "Chill Mix" },
    );

    expect(tasksOf(wf)).toHaveLength(5);
    expect(tasksOf(wf).map((t) => t.type)).toEqual([
      "source.preferred_tracks",
      "enricher.tags",
      "filter.by_tag",
      "selector.limit_tracks",
      "destination.create_playlist",
    ]);

    const filter = findTask(wf, "filter.by_tag");
    expect(filter.config).toMatchObject({
      tags: "mood:chill",
      match_mode: "all",
    });
    expect(filter.upstream).toEqual(["enrich_tags"]);
  });

  it("tag OR mode translates to match_mode=any", () => {
    const wf = filtersToWorkflowDef(
      { tags: ["mood:chill", "mood:melancholy"], tagMode: "or" },
      { name: "Mellow" },
    );
    expect(findTask(wf, "filter.by_tag").config).toMatchObject({
      tags: "mood:chill,mood:melancholy",
      match_mode: "any",
    });
  });

  it("preference + tags compose: preferred_tracks → tags → filter → limit → dest", () => {
    const wf = filtersToWorkflowDef(
      { preference: "star", tags: ["mood:chill"], tagMode: "and" },
      { name: "Starred Chill" },
    );

    expect(tasksOf(wf).map((t) => t.type)).toEqual([
      "source.preferred_tracks",
      "enricher.tags",
      "filter.by_tag",
      "selector.limit_tracks",
      "destination.create_playlist",
    ]);
    expect(findTask(wf, "enricher.tags").upstream).toEqual(["source"]);
    expect(findTask(wf, "selector.limit_tracks").upstream).toEqual([
      "filter_tags",
    ]);
  });

  it("honors a custom limit", () => {
    const wf = filtersToWorkflowDef(
      { preference: "yah", limit: 25 },
      { name: "Top 25" },
    );
    expect(tasksOf(wf)[0].config?.limit).toBe(25);
    expect(findTask(wf, "selector.limit_tracks").config).toMatchObject({
      count: 25,
    });
  });

  it("destination name defaults to `{name} {date}` template", () => {
    const wf = filtersToWorkflowDef(
      { preference: "star" },
      { name: "Starred" },
    );
    expect(findTask(wf, "destination.create_playlist").config).toMatchObject({
      name: "Starred {date}",
    });
  });

  it("destination description includes {track_count} template", () => {
    const wf = filtersToWorkflowDef(
      { preference: "star" },
      { name: "Starred" },
    );
    expect(
      String(findTask(wf, "destination.create_playlist").config?.description),
    ).toContain("{track_count}");
  });

  it("custom description overrides the summary", () => {
    const wf = filtersToWorkflowDef(
      { preference: "star" },
      { name: "Starred", description: "My curated best" },
    );
    expect(wf.description).toBe("My curated best");
    expect(
      findTask(wf, "destination.create_playlist").config?.description,
    ).toBe("My curated best");
  });
});

describe("summarizeFilters", () => {
  it("returns a generic label for an empty state", () => {
    expect(summarizeFilters({})).toBe("Saved filter");
  });

  it("lists each active filter", () => {
    const summary = summarizeFilters({
      preference: "star",
      tags: ["mood:chill", "energy:low"],
      tagMode: "and",
    });
    expect(summary).toBe(
      "Saved filter: rating=star, tags=mood:chill AND energy:low",
    );
  });

  it("uses OR joiner for tagMode=or", () => {
    const summary = summarizeFilters({
      tags: ["mood:chill", "mood:melancholy"],
      tagMode: "or",
    });
    expect(summary).toContain("mood:chill OR mood:melancholy");
  });

  it("appends an optional suffix", () => {
    expect(
      summarizeFilters({ preference: "star" }, "({track_count} tracks)"),
    ).toContain("({track_count} tracks)");
  });
});
