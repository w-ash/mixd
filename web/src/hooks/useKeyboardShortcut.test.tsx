import { fireEvent } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Dialog, DialogContent, DialogTitle } from "#/components/ui/dialog";
import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { useKeyboardShortcut } from "./useKeyboardShortcut";

type Options = Parameters<typeof useKeyboardShortcut>[2];

function Shortcut({
  keys,
  onRun,
  options,
}: {
  keys: string[];
  onRun: () => void;
  options?: Options;
}) {
  useKeyboardShortcut(keys, onRun, options);
  return (
    <>
      <input aria-label="Name" />
      <input type="checkbox" aria-label="Done" />
    </>
  );
}

function setup(keys: string[], options?: Options) {
  const onRun = vi.fn();
  const view = renderWithProviders(
    <Shortcut keys={keys} onRun={onRun} options={options} />,
  );
  return { ...view, onRun, user: userEvent.setup() };
}

afterEach(() => vi.restoreAllMocks());

describe("useKeyboardShortcut", () => {
  it("runs only when exactly the listed modifiers are down", async () => {
    const { onRun, user } = setup(["alt", "ArrowUp"]);

    await user.keyboard("{ArrowUp}");
    await user.keyboard("{Alt>}{Shift>}{ArrowUp}{/Shift}{/Alt}");
    await user.keyboard("{Alt>}{Control>}{ArrowUp}{/Control}{/Alt}");
    await user.keyboard("{Alt>}{Meta>}{ArrowUp}{/Meta}{/Alt}");
    expect(onRun).not.toHaveBeenCalled();

    await user.keyboard("{Alt>}{ArrowUp}{/Alt}");
    expect(onRun).toHaveBeenCalledTimes(1);
  });

  it("takes a punctuation key with or without Shift, as the layout needs", async () => {
    const { onRun, user } = setup(["/"]);

    await user.keyboard("/");
    await user.keyboard("{Shift>}/{/Shift}");
    expect(onRun).toHaveBeenCalledTimes(2);
  });

  it("reads cmd as Ctrl off a Mac", async () => {
    const { onRun, user } = setup(["cmd", "z"]);

    await user.keyboard("{Meta>}z{/Meta}");
    expect(onRun).not.toHaveBeenCalled();
    await user.keyboard("{Control>}z{/Control}");
    expect(onRun).toHaveBeenCalledTimes(1);
  });

  it("reads cmd as Meta on a Mac", async () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue(
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    );
    const { onRun, user } = setup(["cmd", "z"]);

    await user.keyboard("{Control>}z{/Control}");
    expect(onRun).not.toHaveBeenCalled();
    await user.keyboard("{Meta>}z{/Meta}");
    expect(onRun).toHaveBeenCalledTimes(1);
  });

  it("does nothing in a text field, and still works on a checkbox", async () => {
    const { onRun, user } = setup(["/"]);

    await user.click(screen.getByLabelText("Name"));
    await user.keyboard("/");
    expect(onRun).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Name")).toHaveValue("/");

    await user.click(screen.getByLabelText("Done"));
    await user.keyboard("/");
    expect(onRun).toHaveBeenCalledTimes(1);
  });

  it("takes a key that an extension sends to the document itself", () => {
    const { onRun } = setup(["/"]);

    fireEvent.keyDown(document, { key: "/" });
    expect(onRun).toHaveBeenCalledTimes(1);
  });

  it("runs in a text field with inFields", async () => {
    const { onRun, user } = setup(["Escape"], { inFields: true });

    await user.click(screen.getByLabelText("Name"));
    await user.keyboard("{Escape}");
    expect(onRun).toHaveBeenCalledTimes(1);
  });

  it("lets Escape in a dialog close only the dialog", async () => {
    const onRun = vi.fn();
    const onOpenChange = vi.fn();
    renderWithProviders(
      <>
        <Shortcut
          keys={["Escape"]}
          onRun={onRun}
          options={{ inFields: true }}
        />
        <Dialog open onOpenChange={onOpenChange}>
          <DialogContent aria-describedby={undefined}>
            <DialogTitle>Delete playlist</DialogTitle>
          </DialogContent>
        </Dialog>
      </>,
    );

    await userEvent.keyboard("{Escape}");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(onRun).not.toHaveBeenCalled();
  });

  it("does nothing while a native dialog is open, unless inDialogs is set", async () => {
    const outside = vi.fn();
    const inside = vi.fn();
    renderWithProviders(
      <>
        <Shortcut keys={["k"]} onRun={outside} />
        <Shortcut keys={["j"]} onRun={inside} options={{ inDialogs: true }} />
        <dialog open>Filters</dialog>
      </>,
    );

    await userEvent.keyboard("kj");
    expect(outside).not.toHaveBeenCalled();
    expect(inside).toHaveBeenCalledTimes(1);
  });

  it("leaves a key alone that another handler already used", async () => {
    const { onRun, user } = setup(["cmd", "z"]);
    const editorUndo = (event: Event) => event.preventDefault();
    document.addEventListener("keydown", editorUndo);

    await user.keyboard("{Control>}z{/Control}");
    document.removeEventListener("keydown", editorUndo);
    expect(onRun).not.toHaveBeenCalled();
  });
});
