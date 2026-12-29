import { HttpResponse, http } from "msw";
import { Route, Routes, useParams } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { Button } from "#/components/ui/button";
import { toasts } from "#/lib/toasts";
import { APPLE, SPOTIFY, serveConnectors } from "#/test/connector-list";
import { makeConnectorMetadata } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { TemplateGalleryDialog } from "./TemplateGalleryDialog";

const NEW_ID = "33333333-3333-3333-3333-333333333333";

/** Stands in for the editor route so the test can see where Use lands. */
function EditorRouteProbe() {
  const { id } = useParams();
  return <p>Editor for {id}</p>;
}

function renderGallery() {
  return renderWithProviders(
    <TemplateGalleryDialog trigger={<Button>From template</Button>} />,
  );
}

const templates = [
  {
    id: "current_obsessions",
    name: "Current Obsessions",
    description: "Tracks with 8+ plays in last 30 days",
    task_count: 4,
    node_types: [
      "source.preferred_tracks",
      "filter.play_count",
      "destination.playlist",
    ],
  },
  {
    id: "fresh_finds",
    name: "Fresh Finds",
    description: "Recently added, never played",
    task_count: 2,
    node_types: ["source.preferred_tracks", "destination.playlist"],
  },
];

describe("TemplateGalleryDialog", () => {
  it("lists templates from the gallery endpoint when opened", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/workflows/templates", () =>
        HttpResponse.json(templates, { status: 200 }),
      ),
    );

    renderGallery();

    await user.click(screen.getByRole("button", { name: "From template" }));

    await waitFor(() => {
      expect(screen.getByText("Current Obsessions")).toBeInTheDocument();
    });
    expect(screen.getByText("Fresh Finds")).toBeInTheDocument();
  });

  it.each([
    {
      case: "no service is signed in",
      connectors: [makeConnectorMetadata({ name: "spotify" })],
      pick: null,
      connector: null,
    },
    {
      case: "one service is",
      connectors: [SPOTIFY],
      pick: null,
      connector: "spotify",
    },
    {
      case: "several are, so it asks",
      connectors: [APPLE, SPOTIFY],
      pick: "Make its playlists on Apple Music",
      connector: "apple",
    },
  ])(
    "opens a template in the editor: $case",
    async ({ connectors, pick, connector }) => {
      const user = userEvent.setup();
      const toastSuccess = vi
        .spyOn(toasts, "success")
        .mockImplementation(() => {});
      const requests: unknown[] = [];
      serveConnectors(...connectors);
      server.use(
        http.get("*/api/v1/workflows/templates", () =>
          HttpResponse.json(templates),
        ),
        http.post(
          "*/api/v1/workflows/templates/:templateId/use",
          async ({ params, request }) => {
            requests.push([params.templateId, await request.json()]);
            return HttpResponse.json(
              {
                id: NEW_ID,
                name: "Current Obsessions",
                description: null,
                definition_version: 1,
                task_count: 4,
                node_types: ["source.preferred_tracks"],
                updated_at: "2026-05-30T00:00:00Z",
                definition: {
                  id: NEW_ID,
                  name: "Current Obsessions",
                  description: "",
                  version: "1.0",
                  tasks: [],
                },
              },
              { status: 201 },
            );
          },
        ),
      );

      renderWithProviders(
        <Routes>
          <Route
            path="/workflows"
            element={
              <TemplateGalleryDialog trigger={<Button>From template</Button>} />
            }
          />
          <Route path="/workflows/:id/edit" element={<EditorRouteProbe />} />
        </Routes>,
        { routerProps: { initialEntries: ["/workflows"] } },
      );

      await user.click(screen.getByRole("button", { name: "From template" }));
      await user.click(await screen.findByText("Current Obsessions"));
      if (pick) {
        await user.click(await screen.findByRole("menuitem", { name: pick }));
      }

      expect(
        await screen.findByText(`Editor for ${NEW_ID}`),
      ).toBeInTheDocument();
      expect(requests).toEqual([["current_obsessions", { connector }]]);
      expect(toastSuccess).toHaveBeenCalledWith(
        "Workflow created from template",
      );
      toastSuccess.mockRestore();
    },
  );

  it("shows an empty state when the gallery has no templates", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/workflows/templates", () =>
        HttpResponse.json([], { status: 200 }),
      ),
    );

    renderGallery();

    await user.click(screen.getByRole("button", { name: "From template" }));

    await waitFor(() => {
      expect(screen.getByText("No templates available")).toBeInTheDocument();
    });
  });
});
