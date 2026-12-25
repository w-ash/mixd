import { describe, expect, it } from "vitest";

import { ConnectorMetadataSchemaName } from "#/api/generated/model";
import { renderWithProviders, screen } from "#/test/test-utils";

import { ConnectorIcon } from "./ConnectorIcon";

describe("ConnectorIcon", () => {
  it.each([
    ["apple", "Apple Music"],
    ["discogs", "Discogs"],
    ["lastfm", "Last.fm"],
    ["musicbrainz", "MusicBrainz"],
    ["spotify", "Spotify"],
    ["tidal", "TIDAL"],
  ])("shows the name and logo of %s", (name, label) => {
    renderWithProviders(<ConnectorIcon name={name} />);

    const icon = screen.getByTitle(label);
    expect(icon).toHaveTextContent(label);
    expect(icon.querySelector("svg")).toBeInTheDocument();
  });

  it("has a brand for every service that the API can return", () => {
    for (const name of Object.values(ConnectorMetadataSchemaName)) {
      const { container, unmount } = renderWithProviders(
        <ConnectorIcon name={name} />,
      );
      expect(container.querySelector("svg"), name).toBeInTheDocument();
      unmount();
    }
  });

  it("returns null for unknown connector", () => {
    const { container } = renderWithProviders(
      <ConnectorIcon name="unknown_service" />,
    );

    expect(container.firstChild).toBeNull();
  });
});
