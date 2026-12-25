import { HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { toasts } from "#/lib/toasts";
import {
  answerAuth,
  answerSession,
  neverAnswers,
  offerApple,
  sessionOf,
  signedIn,
} from "#/test/auth-service";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { Account } from "./Account";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

// jsdom can't load a page. That the page load comes is tested in the browser.
const loadPage = vi.hoisted(() => vi.fn());
vi.mock("#/lib/page-load", () => ({ loadPage }));

function renderAccount(url = "/settings/account") {
  return renderWithProviders(<Account />, {
    routerProps: { initialEntries: [url] },
  });
}

async function openDeleteDialog(typed: string) {
  await userEvent.click(
    screen.getByRole("button", { name: /delete account/i }),
  );
  await userEvent.type(screen.getByPlaceholderText("DELETE"), typed);
  return screen.getByRole("button", { name: "Delete account permanently" });
}

describe("Account", () => {
  beforeEach(async () => {
    loadPage.mockReset();
    await answerSession(signedIn);
  });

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
    await answerSession(sessionOf({ image: "https://example.com/avatar.jpg" }));
    renderAccount();

    const img = screen.getByRole("img", { name: "Ada Lovelace" });
    expect(img).toHaveAttribute("src", "https://example.com/avatar.jpg");
  });

  it("signs out and loads the sign-in page", async () => {
    let calls = 0;
    answerAuth("/sign-out", () => {
      calls += 1;
      return HttpResponse.json({ success: true });
    });
    renderAccount();

    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));

    await waitFor(() => expect(loadPage).toHaveBeenCalledWith("/auth/sign-in"));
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
    expect(loadPage).not.toHaveBeenCalled();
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

  it("deletes the account and loads the sign-in page", async () => {
    let calls = 0;
    answerAuth("/delete-user", () => {
      calls += 1;
      return HttpResponse.json({ success: true });
    });
    renderAccount();

    await userEvent.click(await openDeleteDialog("DELETE"));

    await waitFor(() => expect(loadPage).toHaveBeenCalledWith("/auth/sign-in"));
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

  describe("Apple", () => {
    const linkedTo = (...providers: string[]) =>
      answerAuth("/list-accounts", () =>
        HttpResponse.json(
          providers.map((providerId) => ({ id: providerId, providerId })),
        ),
      );
    const button = { name: "Link Apple" };

    it("offers nothing until mixd is set up for Apple", async () => {
      const onAsk = vi.fn();
      offerApple(false, onAsk);
      linkedTo("credential");
      renderAccount();

      await waitFor(() => expect(onAsk).toHaveBeenCalled());
      expect(screen.queryByText("Sign in with Apple")).not.toBeInTheDocument();
    });

    it("links Apple to this account and comes back here", async () => {
      offerApple(true);
      linkedTo("credential");
      let sent: unknown;
      answerAuth("/link-social", async ({ request }) => {
        sent = await request.json();
        return HttpResponse.json({}, { status: 500 });
      });
      renderAccount();

      await userEvent.click(await screen.findByRole("button", button));

      await waitFor(() =>
        expect(sent).toEqual({
          provider: "apple",
          callbackURL: "http://localhost:3000/settings/account",
          errorCallbackURL: "http://localhost:3000/settings/account",
        }),
      );
    });

    it("says that Apple is linked", async () => {
      offerApple(true);
      linkedTo("credential", "apple");
      renderAccount();

      expect(await screen.findByText("Apple is linked")).toBeInTheDocument();
      expect(screen.queryByRole("button", button)).not.toBeInTheDocument();
    });

    it.each([
      [
        "email_does_not_match",
        /another address than this account's.*delete mixd.*share this account's address/,
      ],
      [
        "account_already_linked_to_different_user",
        /already opens another mixd account.*ask the person who runs this mixd to delete it/,
      ],
      [
        "unable_to_link_account",
        "Something went wrong between Apple and mixd. Try again, or use your password.",
      ],
    ])("explains %s, and lets the user try again", async (code, message) => {
      offerApple(true);
      linkedTo("credential");
      renderAccount(`/settings/account?error=${code}`);

      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      expect(screen.getByRole("button", button)).toBeEnabled();
    });

    it("explains a failed link when the linked accounts can't be read", async () => {
      offerApple(true);
      answerAuth("/list-accounts", () =>
        HttpResponse.json({}, { status: 429 }),
      );
      renderAccount("/settings/account?error=email_does_not_match");

      expect(await screen.findByRole("alert")).toHaveTextContent(
        /another address than this account's/,
      );
      expect(screen.getByRole("button", button)).toBeEnabled();
    });

    it("says nothing after the user cancelled", async () => {
      offerApple(true);
      linkedTo("credential");
      renderAccount("/settings/account?error=user_cancelled_authorize");

      expect(await screen.findByRole("button", button)).toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });
  });
});
