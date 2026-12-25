import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { useAuthCall } from "./useAuthCall";

function SignInButton() {
  const { mutate, isSuccess } = useAuthCall(async (_password: string) => {});
  return (
    <button type="button" onClick={() => mutate("a-password-1")}>
      {isSuccess ? "Sent" : "Send"}
    </button>
  );
}

describe("useAuthCall", () => {
  it("forgets the password once its form is gone", async () => {
    // The app's own client keeps a finished call for five minutes.
    const queryClient = new QueryClient();
    const { unmount } = renderWithProviders(<SignInButton />, { queryClient });
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByRole("button", { name: "Sent" });
    const held = () =>
      queryClient
        .getMutationCache()
        .getAll()
        .map(({ state }) => state.variables);
    expect(held()).toEqual(["a-password-1"]);

    unmount();

    await waitFor(() => expect(held()).toEqual([]));
  });
});
