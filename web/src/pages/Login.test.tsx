import { onlineManager } from "@tanstack/react-query";
import { HttpResponse } from "msw";
import { Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import {
  answerAuth,
  answerSession,
  neverAnswers,
  offerApple,
  signedIn,
  signedOut,
} from "#/test/auth-service";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { Login } from "./Login";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

function renderLogin(path: string) {
  return renderWithProviders(
    <Routes>
      <Route path="auth/:pathname" element={<Login />} />
      <Route path="library" element={<div>Library page</div>} />
    </Routes>,
    { routerProps: { initialEntries: [`/auth/${path}`] } },
  );
}

const type = (label: string, value: string) =>
  userEvent.type(screen.getByLabelText(label), value);

const submit = (name: string) =>
  userEvent.click(screen.getByRole("button", { name }));

/** Takes the device offline, as the browser tells it. */
function goOffline() {
  onlineManager.setOnline(false);
  onTestFinished(() => onlineManager.setOnline(true));
}

const UNREACHABLE =
  "mixd can't reach its sign-in service. Check your connection and try again.";

describe("Login", () => {
  beforeEach(() => answerSession(signedOut));

  it("sends a signed-in user to the page they came for", async () => {
    await answerSession(signedIn);
    renderLogin("sign-in?redirectTo=%2Flibrary");

    expect(await screen.findByText("Library page")).toBeInTheDocument();
  });

  it("opens the sign-in view at an address that is no view", async () => {
    renderLogin("magic-link?redirectTo=%2Flibrary");

    expect(
      await screen.findByRole("button", { name: "Sign in" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Create an account" }),
    ).toHaveAttribute("href", "/auth/sign-up?redirectTo=%2Flibrary");
  });

  it.each([
    [
      401,
      { code: "INVALID_EMAIL_OR_PASSWORD" },
      "That email and password don't match an account. Check both, or reset your password.",
    ],
    [
      429,
      { message: "Too many requests. Please try again later." },
      "That was too many tries. Wait a minute, then try again.",
    ],
    [500, {}, "The sign-in service had a problem. Try again in a moment."],
  ])(
    "says what a %i answer means, and keeps the form",
    async (status, body, message) => {
      answerAuth("/sign-in/email", () => HttpResponse.json(body, { status }));
      renderLogin("sign-in");

      await type("Email", "ada@example.com");
      await type("Password", "a-password-1");
      await submit("Sign in");

      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      expect(screen.getByLabelText("Email")).toHaveValue("ada@example.com");
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    },
  );

  it("says when the service can't be reached", async () => {
    answerAuth("/sign-in/email", () => HttpResponse.error());
    renderLogin("sign-in");
    goOffline();

    await type("Email", "ada@example.com");
    await type("Password", "a-password-1");
    await submit("Sign in");

    expect(await screen.findByRole("alert")).toHaveTextContent(UNREACHABLE);
  });

  it("doesn't create an account with two different passwords", async () => {
    let calls = 0;
    answerAuth("/sign-up/email", () => {
      calls += 1;
      return HttpResponse.json({ token: null, user: {} });
    });
    renderLogin("sign-up");

    await type("Name", "Ada");
    await type("Email", "ada@example.com");
    await type("Password", "a-password-1");
    await type("Confirm password", "a-password-2");
    await submit("Create account");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The two passwords are different.",
    );
    expect(calls).toBe(0);
  });

  it("sends a new user without a session to their email", async () => {
    let sent: unknown;
    answerAuth("/sign-up/email", async ({ request }) => {
      sent = await request.json();
      return HttpResponse.json({ token: null, user: { id: "u" } });
    });
    renderLogin("sign-up?redirectTo=%2Flibrary");

    await type("Name", "Ada");
    await type("Email", "ada@example.com");
    await type("Password", "a-password-1");
    await type("Confirm password", "a-password-1");
    await submit("Create account");

    expect(await screen.findByRole("status")).toHaveTextContent(
      "Almost there: open the link in the email we sent to ada@example.com, then sign in.",
    );
    expect(sent).toMatchObject({
      callbackURL:
        "http://localhost:3000/auth/sign-in?confirmed=1&redirectTo=%2Flibrary",
    });
  });

  it("sends a new link to a user whose address isn't confirmed", async () => {
    answerAuth("/sign-in/email", () =>
      HttpResponse.json({ code: "EMAIL_NOT_VERIFIED" }, { status: 403 }),
    );
    let sent: unknown;
    answerAuth("/send-verification-email", async ({ request }) => {
      sent = await request.json();
      return HttpResponse.json({ status: true });
    });
    renderLogin(
      "sign-in?confirmed=1&redirectTo=%2Flibrary&error=TOKEN_EXPIRED",
    );
    await screen.findByRole("alert");

    await type("Email", "ada@example.com");
    await type("Password", "a-password-1");
    await submit("Sign in");

    expect(await screen.findByRole("status")).toHaveTextContent(
      "Your address isn't confirmed yet. Open the link in the email we just sent to ada@example.com, then sign in.",
    );
    expect(sent).toEqual({
      email: "ada@example.com",
      callbackURL:
        "http://localhost:3000/auth/sign-in?confirmed=1&redirectTo=%2Flibrary",
    });
    // The message about the old link has gone.
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  describe("after the link in the email to a new user", () => {
    it("asks for the first sign-in", async () => {
      renderLogin("sign-in?confirmed=1&redirectTo=%2Flibrary");

      expect(
        await screen.findByText(
          "Your address is confirmed. Sign in to continue.",
        ),
      ).toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Sign in" }),
      ).toBeInTheDocument();
    });

    it("says how to get a new link when that one has expired", async () => {
      renderLogin(
        "sign-in?confirmed=1&redirectTo=%2Flibrary&error=TOKEN_EXPIRED",
      );

      // One alert: it says nothing of Apple or of the browser.
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "The link in that email no longer works. Sign in, and we'll send you a new one if you still need it.",
      );
      expect(screen.queryByText(/is confirmed/)).not.toBeInTheDocument();
    });
  });

  it("offers a new link when a password link has no token", () => {
    renderLogin("reset-password?error=INVALID_TOKEN");

    expect(screen.getByRole("alert")).toHaveTextContent(
      "This link no longer works.",
    );
    expect(
      screen.getByRole("link", { name: "Send me a new one" }),
    ).toHaveAttribute("href", "/auth/forgot-password");
  });

  it("offers a new link when the service refuses the one in use", async () => {
    answerAuth("/reset-password", () =>
      HttpResponse.json({ code: "INVALID_TOKEN" }, { status: 400 }),
    );
    renderLogin("reset-password?token=t1");

    await type("New password", "a-password-1");
    await type("Confirm password", "a-password-1");
    await submit("Save password");

    expect(
      await screen.findByRole("link", { name: "Send me a new one" }),
    ).toHaveAttribute("href", "/auth/forgot-password");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "This link no longer works.",
    );
  });

  it("lets a signed-in user ask for a new password link", async () => {
    await answerSession(signedIn);
    renderLogin("forgot-password");

    expect(
      await screen.findByRole("button", { name: "Email me a link" }),
    ).toBeInTheDocument();
  });

  it("lets a signed-in user set a new password", async () => {
    await answerSession(signedIn);
    let sent: unknown;
    answerAuth("/reset-password", async ({ request }) => {
      sent = await request.json();
      return HttpResponse.json({ status: true });
    });
    renderLogin("reset-password?token=t1");

    await type("New password", "a-password-1");
    await type("Confirm password", "a-password-1");
    await submit("Save password");

    expect(await screen.findByRole("status")).toHaveTextContent(
      "Your new password is saved.",
    );
    expect(sent).toEqual({ newPassword: "a-password-1", token: "t1" });
  });

  describe("after a sign-in", () => {
    it("shows no form while the session is read", async () => {
      await answerSession(neverAnswers);
      renderLogin("sign-in?signedIn=1");

      expect(screen.getByText("Signing you in…")).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Sign in" }),
      ).not.toBeInTheDocument();
    });

    it("says when the browser did not keep the session", async () => {
      renderLogin("sign-in?signedIn=1&redirectTo=%2Flibrary");

      expect(await screen.findByRole("alert")).toHaveTextContent(
        /this browser did not keep the sign-in.*Safari needs version 26\.2 or later/,
      );
      expect(
        screen.getByRole("button", { name: "Sign in" }),
      ).toBeInTheDocument();
    });

    it("keeps the message and what was typed when the user comes back to the tab", async () => {
      renderLogin("sign-in?signedIn=1");
      await screen.findByText(/this browser did not keep the sign-in/);
      await type("Email", "ada@example.com");

      const onRead = vi.fn();
      answerAuth("/get-session", (info) => {
        onRead();
        return neverAnswers(info);
      });
      document.dispatchEvent(new Event("visibilitychange"));
      await waitFor(() => expect(onRead).toHaveBeenCalled());

      expect(screen.getByLabelText("Email")).toHaveValue("ada@example.com");
      expect(screen.getByRole("alert")).toHaveTextContent(
        /this browser did not keep the sign-in/,
      );
    });

    it("blames the service, not the browser, when the read fails", async () => {
      await answerSession(() => HttpResponse.json({}, { status: 500 }));
      renderLogin("sign-in?signedIn=1");

      await waitFor(() =>
        expect(screen.getByRole("alert")).toHaveTextContent(
          "The sign-in service had a problem. Try again in a moment.",
        ),
      );
    });
  });

  describe("with Apple", () => {
    const button = { name: "Sign in with Apple" };

    it("has no button until mixd is set up for Apple", async () => {
      const onAsk = vi.fn();
      offerApple(false, onAsk);
      renderLogin("sign-in");

      await waitFor(() => expect(onAsk).toHaveBeenCalled());
      expect(screen.queryByRole("button", button)).not.toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Sign in" }),
      ).toBeInTheDocument();
    });

    it.each(["sign-in", "sign-up"])(
      "leaves the %s view for Apple, and comes back to the page asked for",
      async (view) => {
        offerApple(true);
        // Each call starts a sign-in and ends one that waits in another tab.
        const calls: unknown[] = [];
        answerAuth("/sign-in/social", async ({ request }) => {
          calls.push(await request.json());
          return HttpResponse.json({}, { status: 500 });
        });
        renderLogin(`${view}?redirectTo=%2Flibrary`);

        await userEvent.click(await screen.findByRole("button", button));

        await waitFor(() =>
          expect(calls).toEqual([
            {
              provider: "apple",
              callbackURL:
                "http://localhost:3000/auth/sign-in?signedIn=1&redirectTo=%2Flibrary",
              errorCallbackURL:
                "http://localhost:3000/auth/sign-in?apple=1&redirectTo=%2Flibrary",
            },
          ]),
        );
        // It didn't get there, so the user can try again.
        expect(await screen.findByRole("alert")).toHaveTextContent(
          "The sign-in service had a problem. Try again in a moment.",
        );
        expect(screen.getByRole("button", button)).toBeEnabled();
      },
    );

    it("says when the service can't be reached", async () => {
      offerApple(true);
      answerAuth("/sign-in/social", () => HttpResponse.error());
      renderLogin("sign-in");
      const apple = await screen.findByRole("button", button);
      goOffline();

      await userEvent.click(apple);

      expect(await screen.findByRole("alert")).toHaveTextContent(UNREACHABLE);
    });

    it.each([
      [
        "account_not_linked",
        /already has a mixd account.*Sign in with your password, then choose Link Apple/,
      ],
      ["email_not_found", /Apple passed on no address/],
      [
        "invalid_code",
        "Something went wrong between Apple and mixd. Try again, or use your password.",
      ],
    ])("explains %s", async (code, message) => {
      renderLogin(`sign-in?apple=1&redirectTo=%2Flibrary&error=${code}`);

      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      expect(
        screen.getByRole("button", { name: "Sign in" }),
      ).toBeInTheDocument();
    });

    it("says nothing after the user cancelled", async () => {
      renderLogin("sign-in?apple=1&error=user_cancelled_authorize");

      expect(
        await screen.findByRole("button", { name: "Sign in" }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });
  });
});
