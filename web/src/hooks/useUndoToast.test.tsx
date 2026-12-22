import { act, fireEvent } from "@testing-library/react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Dialog, DialogContent, DialogTitle } from "#/components/ui/dialog";
import { Toaster } from "#/components/ui/sonner";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { CannotUndoError, useUndoToast } from "./useUndoToast";

type Offer = Parameters<ReturnType<typeof useUndoToast>["show"]>[0];

function Page({ offers }: { offers: Offer[] }) {
  const { show } = useUndoToast();
  return (
    <>
      {offers.map((offer) => (
        <button
          key={offer.message}
          type="button"
          onClick={() => show(offer)}
        >{`Do ${offer.message}`}</button>
      ))}
      <input aria-label="Search" />
      <Link to="/elsewhere">Leave</Link>
      <Link to="?page=2">Next page</Link>
      <Toaster />
    </>
  );
}

function setup(...offers: Offer[]) {
  // The toasts count down on the fake clock, which also runs in real time.
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  renderWithProviders(<Page offers={offers} />);
  const act_ = async (message: string) => {
    await user.click(screen.getByRole("button", { name: `Do ${message}` }));
    await screen.findByText(message);
  };
  return { user, make: act_ };
}

const undoKey = "{Control>}z{/Control}";
const passTime = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
afterEach(async () => {
  toast.dismiss();
  await passTime(1_000);
  vi.useRealTimers();
});

describe("useUndoToast", () => {
  it("undoes from the button, and says so", async () => {
    const undo = vi.fn(async () => {});
    const onExpire = vi.fn();
    const { user, make } = setup({ message: "Moved A", undo, onExpire });

    await make("Moved A");
    await user.click(screen.getByRole("button", { name: "Undo" }));

    expect(await screen.findByText("Undone")).toBeInTheDocument();
    expect(undo).toHaveBeenCalledTimes(1);
    await passTime(30_000);
    expect(onExpire).not.toHaveBeenCalled();
  });

  it("undoes once on Ctrl+Z, however often it is pressed while it runs", async () => {
    let finish = () => {};
    const undo = vi.fn(
      () => new Promise<void>((resolve) => (finish = resolve)),
    );
    const { user, make } = setup({ message: "Moved A", undo });

    await make("Moved A");
    await user.keyboard(undoKey);
    await screen.findByText("Undoing…");
    await user.keyboard(undoKey);
    await user.click(screen.getByRole("button", { name: "Undo" }));
    finish();
    await screen.findByText("Undone");
    await user.keyboard(undoKey);

    expect(undo).toHaveBeenCalledTimes(1);
  });

  it("leaves Ctrl+Z to a text field", async () => {
    const undo = vi.fn(async () => {});
    const { user, make } = setup({ message: "Moved A", undo });

    await make("Moved A");
    await user.click(screen.getByLabelText("Search"));
    await user.keyboard(undoKey);

    expect(undo).not.toHaveBeenCalled();
  });

  it("undoes on Ctrl+Z from inside a dialog", async () => {
    const undo = vi.fn(async () => {});
    const { user, make } = setup({ message: "Moved A", undo });
    renderWithProviders(<dialog open>Import</dialog>);

    await make("Moved A");
    await user.keyboard(undoKey);

    expect(await screen.findByText("Undone")).toBeInTheDocument();
  });

  it("leaves a dialog open when its Undo is clicked", async () => {
    const onOpenChange = vi.fn();
    const undo = vi.fn(async () => {});
    const { user, make } = setup({ message: "Moved A", undo });
    await make("Moved A");
    renderWithProviders(
      <Dialog open onOpenChange={onOpenChange}>
        <DialogContent aria-describedby={undefined}>
          <DialogTitle>Import playlists</DialogTitle>
        </DialogContent>
      </Dialog>,
    );
    await passTime(100);

    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText("Undone")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Close toast" }));

    expect(undo).toHaveBeenCalledTimes(1);
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("lets a page end its own offer when it unmounts, and no newer one", async () => {
    const keepA = vi.fn();
    const keepB = vi.fn();
    function Row({ offer }: { offer: Offer }) {
      const { show } = useUndoToast();
      const end = useRef(() => {});
      useEffect(() => () => end.current(), []);
      return (
        <button
          type="button"
          onClick={() => {
            end.current = show(offer);
          }}
        >{`Do ${offer.message}`}</button>
      );
    }
    const undo = async () => {};
    const a = { message: "Removed A", undo, onExpire: keepA };
    const b = { message: "Removed B", undo, onExpire: keepB };
    function Rows() {
      const [shown, setShown] = useState([a, b]);
      return (
        <>
          {shown.map((offer) => (
            <Row key={offer.message} offer={offer} />
          ))}
          <button type="button" onClick={() => setShown([b])}>
            Drop A
          </button>
          <button type="button" onClick={() => setShown([])}>
            Drop B
          </button>
        </>
      );
    }
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithProviders(<Rows />);

    await user.click(screen.getByRole("button", { name: "Do Removed A" }));
    await user.click(screen.getByRole("button", { name: "Do Removed B" }));
    expect(keepA).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Drop A" }));
    expect(keepA).toHaveBeenCalledTimes(1);
    expect(keepB).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Drop B" }));
    expect(keepB).toHaveBeenCalledTimes(1);
  });

  it("replaces an older Undo, whose change then stands", async () => {
    const undoA = vi.fn(async () => {});
    const undoB = vi.fn(async () => {});
    const keepA = vi.fn();
    const { user, make } = setup(
      { message: "Moved A", undo: undoA, onExpire: keepA },
      { message: "Moved B", undo: undoB },
    );

    await make("Moved A");
    await make("Moved B");
    expect(keepA).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.queryByText("Moved A")).not.toBeInTheDocument(),
    );
    await user.keyboard(undoKey);
    await screen.findByText("Undone");

    expect(undoB).toHaveBeenCalledTimes(1);
    expect(undoA).not.toHaveBeenCalled();
  });

  it("offers Try again after a failure", async () => {
    const undo = vi
      .fn(async () => {})
      .mockRejectedValueOnce(new Error("offline"));
    const { user, make } = setup({ message: "Moved A", undo });

    await make("Moved A");
    await user.keyboard(undoKey);
    await screen.findByText("Couldn't undo");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByText("Undone")).toBeInTheDocument();
    expect(undo).toHaveBeenCalledTimes(2);
  });

  it("holds the countdown on Try again while the focus stays on it", async () => {
    const onExpire = vi.fn();
    const { user, make } = setup({
      message: "Moved A",
      undo: () => Promise.reject(new Error("offline")),
      onExpire,
    });

    await make("Moved A");
    act(() => screen.getByRole("button", { name: "Undo" }).focus());
    await user.keyboard("{Enter}");
    expect(
      await screen.findByRole("button", { name: "Try again" }),
    ).toHaveFocus();
    await passTime(40_000);

    expect(onExpire).not.toHaveBeenCalled();
  });

  it("lets other toasts close after an Undo by keyboard", async () => {
    const { user, make } = setup({ message: "Moved A", undo: async () => {} });
    toast("Import complete", { duration: 10_000 });

    await make("Moved A");
    act(() => screen.getByRole("button", { name: "Undo" }).focus());
    await user.keyboard("{Enter}");
    await screen.findByText("Undone");
    await passTime(12_000);

    expect(screen.queryByText("Undone")).not.toBeInTheDocument();
    expect(screen.queryByText("Import complete")).not.toBeInTheDocument();
  });

  it("explains a change that can't be undone, and offers nothing", async () => {
    const onExpire = vi.fn();
    const { user, make } = setup({
      message: "Moved A",
      undo: async () => {
        throw new CannotUndoError(
          "Those tracks are no longer in the playlist.",
        );
      },
      onExpire,
    });

    await make("Moved A");
    await user.keyboard(undoKey);

    expect(
      await screen.findByText("Those tracks are no longer in the playlist."),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /undo|try again/i }),
    ).not.toBeInTheDocument();
    expect(onExpire).toHaveBeenCalledTimes(1);
  });

  it("closes when the page changes, and not when its query does", async () => {
    const undo = vi.fn(async () => {});
    const onExpire = vi.fn();
    const { user, make } = setup({ message: "Moved A", undo, onExpire });

    await make("Moved A");
    await user.click(screen.getByRole("link", { name: "Next page" }));
    expect(onExpire).not.toHaveBeenCalled();

    await user.click(screen.getByRole("link", { name: "Leave" }));
    await waitFor(() =>
      expect(screen.queryByText("Moved A")).not.toBeInTheDocument(),
    );
    await user.keyboard(undoKey);
    expect(undo).not.toHaveBeenCalled();
    expect(onExpire).toHaveBeenCalledTimes(1);
  });

  it("stands for 20 seconds, then lets the change stand", async () => {
    const undo = vi.fn(async () => {});
    const onExpire = vi.fn();
    const { user, make } = setup({ message: "Moved A", undo, onExpire });

    await make("Moved A");
    await passTime(18_000);
    expect(onExpire).not.toHaveBeenCalled();
    await passTime(3_000);
    expect(onExpire).toHaveBeenCalledTimes(1);

    await user.keyboard(undoKey);
    expect(undo).not.toHaveBeenCalled();
  });

  it.each(["pointer", "keyboard focus"])(
    "holds the countdown under the %s",
    async (kind) => {
      const onExpire = vi.fn();
      const { user, make } = setup({
        message: "Moved A",
        undo: async () => {},
        onExpire,
      });

      await make("Moved A");
      const button = screen.getByRole("button", { name: "Undo" });
      if (kind === "pointer") await user.hover(button);
      else act(() => button.focus());
      await passTime(40_000);
      expect(onExpire).not.toHaveBeenCalled();

      if (kind === "pointer") await user.unhover(button);
      else fireEvent.blur(button, { relatedTarget: document.body });
      await passTime(21_000);
      expect(onExpire).toHaveBeenCalledTimes(1);
    },
  );
});
