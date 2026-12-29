import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { toasts } from "#/lib/toasts";
import { APPLE, SPOTIFY, serveConnectors } from "#/test/connector-list";
import { server } from "#/test/setup";
import { renderWithProviders } from "#/test/test-utils";

import { SaveFiltersAsWorkflowDialog } from "./SaveFiltersAsWorkflowDialog";

const mockNavigate = vi.fn();
vi.mock("react-router", async () => {
  const actual =
    await vi.importActual<typeof import("react-router")>("react-router");
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

describe("SaveFiltersAsWorkflowDialog", () => {
  beforeEach(() => serveConnectors(SPOTIFY));

  it("disables Save until a name is entered", async () => {
    renderWithProviders(
      <SaveFiltersAsWorkflowDialog
        open
        onOpenChange={vi.fn()}
        filters={{ preference: "star" }}
      />,
    );

    const save = screen.getByRole("button", { name: /Save & open editor/ });
    expect(save).toBeDisabled();

    await userEvent.type(screen.getByLabelText("Name"), "My Mix");
    await waitFor(() => expect(save).toBeEnabled());
  });

  it("POSTs the serialized workflow and navigates to the editor on success", async () => {
    mockNavigate.mockReset();
    const toastSuccess = vi
      .spyOn(toasts, "success")
      .mockImplementation(() => {});
    const capturedBody: unknown[] = [];
    server.use(
      http.post("*/api/v1/workflows", async ({ request }) => {
        capturedBody.push(await request.json());
        return HttpResponse.json(
          {
            id: "wf_new_123",
            name: "My Mix",
            definition: { id: "my_mix", name: "My Mix", tasks: [] },
          },
          { status: 201 },
        );
      }),
    );

    const onOpenChange = vi.fn();
    renderWithProviders(
      <SaveFiltersAsWorkflowDialog
        open
        onOpenChange={onOpenChange}
        filters={{ preference: "star", tags: ["mood:chill"], tagMode: "and" }}
      />,
    );

    await userEvent.type(screen.getByLabelText("Name"), "My Mix");
    await userEvent.click(
      screen.getByRole("button", { name: /Save & open editor/ }),
    );

    // The POST should fire with a serialized definition derived from the filter state.
    await vi.waitFor(() => {
      expect(capturedBody).toHaveLength(1);
    });
    const body = capturedBody[0] as {
      definition: {
        name: string;
        tasks: { type: string; config: Record<string, unknown> }[];
      };
    };
    expect(body.definition.name).toBe("My Mix");
    const taskTypes = body.definition.tasks.map((t) => t.type);
    expect(taskTypes).toContain("source.preferred_tracks");
    expect(taskTypes).toContain("filter.by_tag");
    expect(body.definition.tasks.at(-1)?.config.connector).toBe("spotify");

    // On success, dialog closes and navigation fires.
    await vi.waitFor(() => {
      expect(onOpenChange).toHaveBeenCalledWith(false);
      expect(mockNavigate).toHaveBeenCalledWith("/workflows/wf_new_123/edit");
      expect(toastSuccess).toHaveBeenCalledWith('Saved "My Mix"');
    });
    toastSuccess.mockRestore();
  });

  it("shows an inline error on failed save and leaves the dialog open", async () => {
    server.use(
      http.post("*/api/v1/workflows", () =>
        HttpResponse.json({ detail: "boom" }, { status: 500 }),
      ),
    );

    const onOpenChange = vi.fn();
    renderWithProviders(
      <SaveFiltersAsWorkflowDialog
        open
        onOpenChange={onOpenChange}
        filters={{ preference: "yah" }}
      />,
    );

    await userEvent.type(screen.getByLabelText("Name"), "Fail Mix");
    await userEvent.click(
      screen.getByRole("button", { name: /Save & open editor/ }),
    );

    await vi.waitFor(() => {
      expect(screen.getByText(/Couldn't save workflow/)).toBeInTheDocument();
    });
    // Dialog wasn't told to close.
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
  });

  it("says where the workflow starts, and that the other filters stay behind", () => {
    renderWithProviders(
      <SaveFiltersAsWorkflowDialog
        open
        onOpenChange={vi.fn()}
        filters={{ tags: ["mood:chill"] }}
        isPartial
      />,
    );
    expect(
      screen.getByText(
        /search, source and play filters are not part of it.*starts from the songs you rated Yah or Star/,
      ),
    ).toBeInTheDocument();
  });

  it("says how many songs the workflow takes, and which ones", () => {
    renderWithProviders(
      <SaveFiltersAsWorkflowDialog
        open
        onOpenChange={vi.fn()}
        filters={{ preference: "star" }}
      />,
    );

    expect(
      screen.getByText(/It takes the 100 songs that you rated last\./),
    ).toHaveTextContent("Saved filter: rating=star.");
  });

  it("asks for the service of the new playlists where there is a choice", async () => {
    serveConnectors(APPLE, SPOTIFY);
    const saved: { definition: { tasks: { config: unknown }[] } }[] = [];
    server.use(
      http.post("*/api/v1/workflows", async ({ request }) => {
        saved.push((await request.json()) as (typeof saved)[number]);
        return HttpResponse.json({ detail: "boom" }, { status: 500 });
      }),
    );
    renderWithProviders(
      <SaveFiltersAsWorkflowDialog
        open
        onOpenChange={vi.fn()}
        filters={{ preference: "star" }}
      />,
    );

    await userEvent.type(screen.getByLabelText("Name"), "My Mix");
    const save = screen.getByRole("button", { name: "Save & open editor" });
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    expect(saved).toEqual([]);

    await userEvent.click(
      screen.getByRole("menuitem", {
        name: "Make its playlists on Apple Music",
      }),
    );
    await waitFor(() =>
      expect(saved[0]?.definition.tasks.at(-1)?.config).toMatchObject({
        connector: "apple",
      }),
    );
  });
});
