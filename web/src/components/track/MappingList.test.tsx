import { describe, expect, it } from "vitest";

import type { ConnectorMappingSchema } from "#/api/generated/model";
import { renderWithProviders, screen, within } from "#/test/test-utils";

import { MappingList } from "./MappingList";

function makeMapping(
  overrides: Partial<ConnectorMappingSchema> = {},
): ConnectorMappingSchema {
  return {
    mapping_id: "m1",
    connector_name: "spotify",
    connector_track_id: "sp-123",
    connector_track_title: "Paranoid Android",
    connector_track_artists: ["Radiohead"],
    match_method: "direct_import",
    confidence: 100,
    origin: "automatic",
    is_primary: true,
    external_url: "https://open.spotify.com/track/sp-123",
    ...overrides,
  };
}

function renderRows(connector_mappings: ConnectorMappingSchema[]) {
  renderWithProviders(
    <MappingList
      track={{ id: "t1", title: "Paranoid Android", connector_mappings }}
      confirmation={{ confirm: () => {}, isPending: false }}
    />,
  );
  return screen.getAllByRole("listitem");
}

const lastfm = (overrides: Partial<ConnectorMappingSchema> = {}) =>
  makeMapping({
    mapping_id: "m2",
    connector_name: "lastfm",
    connector_track_id: "lf-456",
    external_url: null,
    ...overrides,
  });

describe("MappingList", () => {
  it("opens the song at its service from the title, where there is a page", () => {
    const [spotify, other] = renderRows([makeMapping(), lastfm()]);

    expect(
      within(spotify).getByRole("link", { name: "Paranoid Android" }),
    ).toHaveAttribute("href", "https://open.spotify.com/track/sp-123");
    expect(within(other).queryByRole("link")).not.toBeInTheDocument();
  });

  it("puts a doubtful record first and says why it is one", () => {
    const [first, second] = renderRows([
      makeMapping(),
      lastfm({ connector_track_title: "Paranoid Android (Live)" }),
    ]);

    expect(first).toHaveTextContent("Different title");
    expect(second).not.toHaveTextContent("Different title");
  });

  it("calls a record that the user chose theirs, with no percentage", () => {
    const [row] = renderRows([
      makeMapping({ origin: "manual_override", confidence: 62 }),
    ]);

    expect(row).toHaveTextContent("Confirmed by you");
    expect(row).not.toHaveTextContent("62%");
  });

  it("speaks of a primary record only where a service has several", () => {
    const [main, spare, alone] = renderRows([
      makeMapping(),
      makeMapping({ mapping_id: "m3", is_primary: false }),
      lastfm(),
    ]);

    expect(within(main).getByText("Primary")).toBeInTheDocument();
    expect(
      within(spare).getByRole("button", { name: "Make primary" }),
    ).toBeInTheDocument();
    expect(alone).not.toHaveTextContent(/primary/i);
  });
});
