import { Link, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";

import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { BackLink, useBackLinkState } from "./BackLink";

function List() {
  return (
    <Link to="/artists/1" state={useBackLinkState()}>
      Brian Eno
    </Link>
  );
}

/** Follow the list's link from `url`, and return the detail page's back link. */
async function backLinkFrom(url: string, name = "Artists") {
  renderWithProviders(
    <Routes>
      <Route
        path="/artists/:id"
        element={
          <BackLink to="/artists" origins={{ "/playlists/": "Playlist" }}>
            Artists
          </BackLink>
        }
      />
      <Route path="*" element={<List />} />
    </Routes>,
    { routerProps: { initialEntries: [url] } },
  );
  await userEvent.click(screen.getByRole("link", { name: "Brian Eno" }));
  return screen.getByRole("link", { name });
}

describe("BackLink", () => {
  it("links to the given path under the given label", () => {
    renderWithProviders(<BackLink to="/workflows/42">My Workflow</BackLink>);

    const link = screen.getByRole("link", { name: /My Workflow/ });
    expect(link).toHaveAttribute("href", "/workflows/42");
  });

  it("returns to the list as the user left it", async () => {
    expect(await backLinkFrom("/artists?favorites=1&page=3")).toHaveAttribute(
      "href",
      "/artists?favorites=1&page=3",
    );
  });

  it("returns to another page that links here, under that page's name", async () => {
    expect(
      await backLinkFrom("/playlists/7?q=eno", "Playlist"),
    ).toHaveAttribute("href", "/playlists/7?q=eno");
  });

  it("ignores where the user came from when that is another page", async () => {
    expect(await backLinkFrom("/library?q=eno")).toHaveAttribute(
      "href",
      "/artists",
    );
  });
});
