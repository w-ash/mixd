import { HttpResponse } from "msw";
import { Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { toasts } from "#/lib/toasts";
import {
  answerAuth,
  answerSession,
  neverAnswers,
  signedIn,
  signedOut,
} from "#/test/auth-service";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { Account } from "./Account";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

function renderAccount(url = "/settings/account") {
  return renderWithProviders(
    <Routes>
      <Route path="/settings/account" element={<Account />} />
      <Route path="/auth/sign-in" element={<p>Sign-in page</p>} />
    </Routes>,
    { routerProps: { initialEntries: [url] } },
  );
}

async function openDeleteDialog(typed: string) {
  await userEvent.click(
    screen.getByRole("button", { name: /delete account/i }),
  );
  await userEvent.type(screen.getByPlaceholderText("DELETE"), typed);
  return screen.getByRole("button", { name: "Delete account permanently" });
}

describe("Account", () => {
  beforeEach(() => answerSession(signedIn));

  it("renders skeleton while loading", async () => {
    await answerSession(neverAnswers);
    renderAccount();

    const skeletons = document.querySelectorAll('[data-slot="skeleton"]');
    expect(skeletons.length).toBeGreaterThan(0);
    expect(screen.queryByText("Ada Lovelace")).not.toBeInTheDocument();
  });

  it("renders profile with user name, email and initials", () => {
    renderAccount();

    expect(screen.getByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByText("ada@example.com")).toBeInTheDocument();
    expect(screen.getByText("AL")).toBeInTheDocument();
  });

  it("renders avatar image when provided", async () => {
    await answerSession(async (info) => {
      const answer = await (signedIn(info) as HttpResponse<string>).json();
      return HttpResponse.json({
        ...answer,
        user: { ...answer.user, image: "https://example.com/avatar.jpg" },
      });
    });
    renderAccount();

    const img = screen.getByRole("img", { name: "Ada Lovelace" });
    expect(img).toHaveAttribute("src", "https://example.com/avatar.jpg");
  });

  it("signs out and lands on the sign-in page", async () => {
    let calls = 0;
    answerAuth("/sign-out", () => {
      calls += 1;
      answerAuth("/get-session", signedOut);
      return HttpResponse.json({ success: true });
    });
    renderAccount();

    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));

    expect(await screen.findByText("Sign-in page")).toBeInTheDocument();
    expect(calls).toBe(1);
  });

  it("stays, and says so, when signing out fails", async () => {
    answerAuth("/sign-out", () => HttpResponse.json({}, { status: 500 }));
    const toast = vi.spyOn(toasts, "message").mockImplementation(() => {});
    renderAccount();

    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));

    await waitFor(() =>
      expect(toast).toHaveBeenCalledWith("Failed to sign out", {
        description:
          "The sign-in service had a problem. Try again in a moment.",
      }),
    );
    expect(screen.queryByText("Sign-in page")).not.toBeInTheDocument();
    toast.mockRestore();
  });

  it("keeps delete button disabled until DELETE is typed", async () => {
    renderAccount();

    const confirm = await openDeleteDialog("delete");
    expect(confirm).toBeDisabled();

    const input = screen.getByPlaceholderText("DELETE");
    await userEvent.clear(input);
    await userEvent.type(input, "DELETE");
    expect(confirm).toBeEnabled();
  });

  it("deletes the account and lands on the sign-in page", async () => {
    let calls = 0;
    answerAuth("/delete-user", () => {
      calls += 1;
      answerAuth("/get-session", signedOut);
      return HttpResponse.json({ success: true });
    });
    renderAccount();

    await userEvent.click(await openDeleteDialog("DELETE"));

    expect(await screen.findByText("Sign-in page")).toBeInTheDocument();
    expect(calls).toBe(1);
  });

  it("shows an error toast and keeps the dialog open when deletion fails", async () => {
    answerAuth("/delete-user", () =>
      HttpResponse.json({ message: "Password required" }, { status: 400 }),
    );
    const errorSpy = vi.spyOn(toasts, "error").mockImplementation(() => {});
    renderAccount();

    const confirm = await openDeleteDialog("DELETE");
    await userEvent.click(confirm);

    await waitFor(() => {
      expect(errorSpy).toHaveBeenCalledWith(
        "Failed to delete account",
        expect.objectContaining({ message: "Password required" }),
      );
    });
    // The user can retry: the dialog stays open and the button re-enables.
    expect(screen.getByText("Delete your account")).toBeInTheDocument();
    expect(confirm).toBeEnabled();
    errorSpy.mockRestore();
  });
});
