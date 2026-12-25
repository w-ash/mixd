import { onlineManager } from "@tanstack/react-query";
import { delay, HttpResponse } from "msw";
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

// jsdom can't load a page. That the page load comes is tested in the browser.
const loadPage = vi.hoisted(() => vi.fn());
vi.mock("#/lib/page-load", () => ({ loadPage }));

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
  beforeEach(async () => {
    loadPage.mockReset();
    await answerSession(signedOut);
  });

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

  describe("when the address isn't confirmed", () => {
    /** Refuses the password until the right code has come. */
    function confirmsByCode() {
      const calls: [string, unknown][] = [];
      let isConfirmed = false;
      const record = async (path: string, request: Request) => {
        const body = await request.json();
        calls.push([path, body]);
        return body;
      };
      answerAuth("/sign-in/email", async ({ request }) => {
        await record("sign-in", request);
        return isConfirmed
          ? HttpResponse.json({ token: "t", user: { id: "u" } })
          : HttpResponse.json({ code: "EMAIL_NOT_VERIFIED" }, { status: 403 });
      });
      answerAuth("/email-otp/send-verification-otp", async ({ request }) => {
        await record("send", request);
        return HttpResponse.json({ success: true });
      });
      answerAuth("/email-otp/verify-email", async ({ request }) => {
        const { otp } = await record("verify", request);
        isConfirmed = otp === "123456";
        return isConfirmed
          ? HttpResponse.json({ status: true, token: null })
          : HttpResponse.json({ code: "INVALID_OTP" }, { status: 400 });
      });
      return calls;
    }
    const ADA = { email: "ada@example.com", password: "a-password-1" };

    async function signInAsAda() {
      const view = renderLogin("sign-in");
      await type("Email", ADA.email);
      await type("Password", ADA.password);
      await submit("Sign in");
      return view;
    }

    it("emails a code, takes it, and signs in", async () => {
      const calls = confirmsByCode();
      await signInAsAda();

      const field = await screen.findByLabelText("Code");
      expect(field).toHaveFocus();
      expect(field).toHaveAccessibleDescription(
        /^We sent a code to ada@example\.com\./,
      );
      // A phone offers the code from the email.
      expect(field).toHaveAttribute("autocomplete", "one-time-code");
      expect(
        screen.getByText(/comes from auth@mail\.myneon\.app.*spam folder/),
      ).toBeInTheDocument();
      await type("Code", "123 456");
      await submit("Confirm address");

      await waitFor(() =>
        expect(calls).toEqual([
          ["sign-in", ADA],
          ["send", { email: ADA.email, type: "email-verification" }],
          ["verify", { email: ADA.email, otp: "123456" }],
          ["sign-in", ADA],
        ]),
      );
      await waitFor(() =>
        expect(loadPage.mock.calls).toEqual([
          ["http://localhost:3000/auth/sign-in?signedIn=1&redirectTo=%2F"],
        ]),
      );
    });

    async function signUpAsAda() {
      answerAuth("/sign-up/email", () =>
        HttpResponse.json({ token: null, user: { id: "u" } }),
      );
      renderLogin("sign-up");
      await type("Name", "Ada");
      await type("Email", ADA.email);
      await type("Password", ADA.password);
      await type("Confirm password", ADA.password);
      await submit("Create account");
    }

    it("emails a code to a new user too", async () => {
      const calls = confirmsByCode();
      await signUpAsAda();
      await userEvent.type(await screen.findByLabelText("Code"), "123456");
      await submit("Confirm address");

      await waitFor(() =>
        expect(calls).toEqual([
          ["sign-in", ADA],
          ["send", { email: ADA.email, type: "email-verification" }],
          ["verify", { email: ADA.email, otp: "123456" }],
          ["sign-in", ADA],
        ]),
      );
    });

    // The service answers a sign-up the same way when somebody has the address.
    // A code would confirm that account, which another password opens.
    it("emails no code when another password opens the account", async () => {
      const calls = confirmsByCode();
      answerAuth("/sign-in/email", () =>
        HttpResponse.json(
          { code: "INVALID_EMAIL_OR_PASSWORD" },
          { status: 401 },
        ),
      );
      await signUpAsAda();

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "That email and password don't match an account.",
      );
      expect(calls).toEqual([]);
    });

    it("goes on from the form when the sign-in after the code fails", async () => {
      const calls = confirmsByCode();
      await signInAsAda();
      await userEvent.type(await screen.findByLabelText("Code"), "123456");
      answerAuth("/sign-in/email", () =>
        HttpResponse.json({}, { status: 429 }),
      );
      await submit("Confirm address");

      await waitFor(() =>
        expect(loadPage.mock.calls).toEqual([
          ["http://localhost:3000/auth/sign-in?confirmed=1&redirectTo=%2F"],
        ]),
      );
      expect(calls.at(-1)?.[0]).toBe("verify");
    });

    it("opens the page asked for when the code signs in by itself", async () => {
      confirmsByCode();
      renderLogin("sign-in?redirectTo=%2Flibrary");
      await type("Email", ADA.email);
      await type("Password", ADA.password);
      await submit("Sign in");
      await userEvent.type(await screen.findByLabelText("Code"), "123456");
      answerAuth("/email-otp/verify-email", () => {
        answerAuth("/get-session", signedIn);
        return HttpResponse.json({ status: true, token: "t", user: {} });
      });
      // The page has opened before this sign-in ends.
      answerAuth("/sign-in/email", async () => {
        await delay(200);
        return HttpResponse.json({ token: "t2", user: { id: "u" } });
      });
      await submit("Confirm address");

      expect(await screen.findByText("Library page")).toBeInTheDocument();
      await delay(250);
      expect(loadPage).not.toHaveBeenCalled();
    });

    it("signs nobody in when the user leaves while the code is checked", async () => {
      const calls = confirmsByCode();
      const { unmount } = await signInAsAda();
      await userEvent.type(await screen.findByLabelText("Code"), "123456");
      const answered = Promise.withResolvers<void>();
      const checked = vi.fn();
      answerAuth("/email-otp/verify-email", async () => {
        checked();
        await answered.promise;
        return HttpResponse.json({ status: true, token: null });
      });
      await submit("Confirm address");
      await waitFor(() => expect(checked).toHaveBeenCalled());
      expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
      expect(
        screen.getByRole("button", { name: "Send a new code" }),
      ).toBeDisabled();

      unmount();
      answered.resolve();
      await delay(100);

      expect(calls.map(([path]) => path)).toEqual(["sign-in", "send"]);
      expect(loadPage).not.toHaveBeenCalled();
    });

    it.each([
      ["confirmed=1", /Your address is confirmed/],
      ["apple=1&error=account_not_linked", /Sign in with your password/],
      ["signedIn=1", /did not keep the sign-in/],
    ])("drops what %s said above the form", async (query, message) => {
      confirmsByCode();
      renderLogin(`sign-in?${query}&redirectTo=%2Flibrary`);
      expect(await screen.findByText(message)).toBeInTheDocument();
      await type("Email", ADA.email);
      await type("Password", ADA.password);
      await submit("Sign in");

      await screen.findByLabelText("Code");
      expect(screen.queryByText(message)).not.toBeInTheDocument();
    });

    it("says when a new code can't be sent", async () => {
      confirmsByCode();
      await signInAsAda();
      await screen.findByLabelText("Code");
      answerAuth("/email-otp/send-verification-otp", () =>
        HttpResponse.json({}, { status: 429 }),
      );
      await submit("Send a new code");

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "That was too many tries. Wait a minute, then try again.",
      );
    });

    it("starts over with a new code after a wrong one", async () => {
      const calls = confirmsByCode();
      await signInAsAda();
      await userEvent.type(await screen.findByLabelText("Code"), "000000");
      await submit("Confirm address");
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "That isn't the code from our last email. Check it, or send a new one.",
      );

      await submit("Send a new code");

      expect(
        await screen.findByText(/We sent a new code to ada@example.com/),
      ).toBeInTheDocument();
      expect(calls.filter(([path]) => path === "send")).toHaveLength(2);
      expect(screen.getByLabelText("Code")).toHaveValue("");
      expect(screen.getByLabelText("Code")).toHaveFocus();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("goes back to the form for another address", async () => {
      confirmsByCode();
      await signInAsAda();
      await screen.findByLabelText("Code");

      await submit("Cancel");

      expect(screen.getByLabelText("Email")).toHaveFocus();
    });
  });

  it("asks for the sign-in that did not follow a confirmed address", async () => {
    renderLogin("sign-in?confirmed=1&redirectTo=%2Flibrary");

    expect(
      await screen.findByText(
        "Your address is confirmed. Sign in to continue.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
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
