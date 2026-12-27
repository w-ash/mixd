import { delay, HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
// The page shows the address of the session, so the whole page is rendered.
import { Account } from "#/pages/settings/Account";
import { answerAuth, answerSession, sessionOf } from "#/test/auth-service";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

// jsdom can't load a page. That the page load comes is tested in the browser.
const loadPage = vi.hoisted(() => vi.fn());
vi.mock("#/lib/page-load", () => ({ loadPage }));

const OLD = "ada@example.com";
const NEW = "ada@new.example";

const refuse = (status: number, code: string) =>
  HttpResponse.json({ error: { code, message: code } }, { status });

/** mixd's API and the sign-in service, which know the code 123456. */
function services({ providers = ["credential"] } = {}) {
  let address = OLD;
  const calls: unknown[] = [];
  answerAuth("/get-session", (info) => {
    calls.push("session");
    return sessionOf({ email: address })(info);
  });
  answerAuth("/list-accounts", () =>
    HttpResponse.json(
      providers.map((providerId) => ({ id: providerId, providerId })),
    ),
  );
  answerAuth("/email-otp/send-verification-otp", async ({ request }) => {
    calls.push(await request.json());
    return HttpResponse.json({ success: true });
  });
  answerAuth("/revoke-other-sessions", () => {
    calls.push("revoke");
    return HttpResponse.json({ status: true });
  });
  server.use(
    http.post("*/api/v1/account/address/check", async ({ request }) => {
      calls.push(await request.json());
      return new HttpResponse(null, { status: 204 });
    }),
    http.post("*/api/v1/account/address", async ({ request }) => {
      const body = (await request.json()) as { code: string };
      calls.push(body);
      if (body.code !== "123456") return refuse(422, "INVALID_OTP");
      address = NEW;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return calls;
}

const button = (name: string) => screen.getByRole("button", { name });

async function askForCode() {
  const page = renderWithProviders(<Account />);
  await userEvent.click(await screen.findByText("Change address"));
  await userEvent.type(screen.getByLabelText("New address"), `${NEW} `);
  await userEvent.click(button("Email me a code"));
  return page;
}

async function typeAndConfirm() {
  await userEvent.type(await screen.findByLabelText("Code"), "123456");
  await userEvent.type(screen.getByLabelText("Your password"), "a-password-1");
  await userEvent.click(button("Confirm address"));
}

describe("ChangeAddress", () => {
  beforeEach(async () => {
    loadPage.mockReset();
    await answerSession(sessionOf());
  });

  it("moves the account after the code and the password", async () => {
    const calls = services();
    await askForCode();
    await userEvent.type(await screen.findByLabelText("Code"), "123 456");
    expect(screen.getByText(OLD)).toBeInTheDocument();
    expect(
      screen.getByText(/your other devices have to sign in again/),
    ).toBeInTheDocument();
    expect(calls.filter((call) => call !== "session")).toEqual([
      { new_address: NEW },
      { email: NEW, type: "sign-in" },
    ]);
    calls.length = 0;

    await userEvent.type(
      screen.getByLabelText("Your password"),
      "a-password-1",
    );
    await userEvent.click(button("Confirm address"));

    expect(await screen.findByRole("status")).toHaveTextContent(
      `Your address is changed. From now on, sign in with ${NEW}. Your other devices have to sign in again.`,
    );
    expect(screen.getByText(NEW)).toBeInTheDocument();
    expect(screen.queryByText(OLD)).not.toBeInTheDocument();
    expect(calls.filter((call) => call !== "session")).toEqual([
      { new_address: NEW, code: "123456", password: "a-password-1" },
      "revoke",
    ]);
    expect(
      screen.getByRole("region", { name: "Change address" }),
    ).toHaveFocus();
  });

  it("takes a code from the current address when there is no password", async () => {
    const calls = services({ providers: ["apple"] });
    await askForCode();
    const current = await screen.findByLabelText(
      `Code from a second email, to ${OLD}`,
    );
    await userEvent.click(button("Send a new code"));
    await screen.findByText(/We sent a new code/);
    const both = [
      { email: NEW, type: "sign-in" },
      { email: OLD, type: "email-verification" },
    ];
    expect(calls.filter((call) => call !== "session")).toEqual([
      { new_address: NEW },
      ...both,
      ...both,
    ]);
    expect(current).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Your password")).not.toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Code"), "123456");
    await userEvent.type(screen.getByLabelText(/second email/), "654 321");
    await userEvent.click(button("Confirm address"));

    expect(await screen.findByRole("status")).toHaveTextContent(NEW);
    expect(calls).toContainEqual({
      new_address: NEW,
      code: "123456",
      current_code: "654321",
    });
  });

  it("sends no code to an address that mixd doesn't let in", async () => {
    const calls = services();
    server.use(
      http.post("*/api/v1/account/address/check", () =>
        refuse(422, "ADDRESS_NOT_ALLOWED"),
      ),
    );
    await askForCode();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /would lock you out. Ask the person who runs this mixd to let the address in/,
    );
    expect(calls.filter((call) => call !== "session")).toEqual([]);
    expect(screen.queryByLabelText("Code")).not.toBeInTheDocument();
  });

  it("stays on the old address after a wrong code, and takes the next", async () => {
    services();
    await askForCode();
    await userEvent.type(await screen.findByLabelText("Code"), "000000");
    await userEvent.type(
      screen.getByLabelText("Your password"),
      "a-password-1",
    );
    await userEvent.click(button("Confirm address"));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That isn't the code from our last email.",
    );
    expect(screen.getByText(OLD)).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Code"));
    await userEvent.type(screen.getByLabelText("Code"), "123456");
    await userEvent.click(button("Confirm address"));

    expect(await screen.findByRole("status")).toHaveTextContent(NEW);
  });

  it("reads the session of a change that ends after the user left", async () => {
    const calls = services();
    const answered = Promise.withResolvers<void>();
    const asked = vi.fn();
    server.use(
      http.post("*/api/v1/account/address", async () => {
        asked();
        await answered.promise;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const { unmount } = await askForCode();
    await userEvent.type(await screen.findByLabelText("Code"), "123456");
    await userEvent.type(
      screen.getByLabelText("Your password"),
      "a-password-1",
    );
    await userEvent.click(button("Confirm address"));
    await waitFor(() => expect(asked).toHaveBeenCalled());
    expect(button("Cancel")).toBeDisabled();
    unmount();
    await delay(50);
    calls.length = 0;
    answered.resolve();

    await waitFor(() => expect(calls).toContain("session"));
  });

  it("loads the page when the changed session can't be read", async () => {
    services();
    await askForCode();
    await userEvent.type(await screen.findByLabelText("Code"), "123456");
    await userEvent.type(
      screen.getByLabelText("Your password"),
      "a-password-1",
    );
    answerAuth("/get-session", () => HttpResponse.json({}, { status: 500 }));
    await userEvent.click(button("Confirm address"));

    await waitFor(() =>
      expect(loadPage).toHaveBeenCalledWith("/settings/account"),
    );
  });

  it("says so when the other devices stay signed in", async () => {
    services();
    answerAuth("/revoke-other-sessions", () =>
      HttpResponse.json({}, { status: 500 }),
    );
    await askForCode();
    await typeAndConfirm();

    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent(/sign in with ada@new.example/);
    expect(status).toHaveTextContent(/couldn't sign out your other devices/);
    expect(status).not.toHaveTextContent(/have to sign in again/);
  });

  describe("when the answer to the change gets lost", () => {
    /** The change is made, and the connection drops. `address` says to where. */
    function loseAnswer(address: string) {
      server.use(
        http.post("*/api/v1/account/address", () => {
          answerAuth("/get-session", sessionOf({ email: address }));
          return HttpResponse.error();
        }),
      );
    }

    it("finds the change in the session", async () => {
      const calls = services();
      loseAnswer(NEW);
      await askForCode();
      await typeAndConfirm();

      expect(await screen.findByRole("status")).toHaveTextContent(NEW);
      expect(calls).toContain("revoke");
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("says that it failed when the session has the old address", async () => {
      const calls = services();
      loseAnswer(OLD);
      await askForCode();
      await typeAndConfirm();

      expect(await screen.findByRole("alert")).toBeInTheDocument();
      expect(screen.getByText(OLD)).toBeInTheDocument();
      expect(calls).not.toContain("revoke");
    });

    it("finds it when the user starts over", async () => {
      services();
      server.use(
        http.post("*/api/v1/account/address/check", () => {
          answerAuth("/get-session", sessionOf({ email: NEW }));
          return refuse(422, "ADDRESS_UNCHANGED");
        }),
      );
      await askForCode();

      expect(await screen.findByRole("status")).toHaveTextContent(NEW);
    });
  });

  it("refuses the address that the account has", async () => {
    services();
    server.use(
      http.post("*/api/v1/account/address/check", () =>
        refuse(422, "ADDRESS_UNCHANGED"),
      ),
    );
    renderWithProviders(<Account />);
    await userEvent.click(await screen.findByText("Change address"));
    await userEvent.type(screen.getByLabelText("New address"), OLD);
    await userEvent.click(button("Email me a code"));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That is this account's address already.",
    );
  });

  it("waits for the list of sign-in ways before it sends codes", async () => {
    const calls = services();
    const answered = Promise.withResolvers<void>();
    answerAuth("/list-accounts", async () => {
      await answered.promise;
      return HttpResponse.json([{ id: "a", providerId: "apple" }]);
    });
    await askForCode();
    await waitFor(() => expect(calls).toContainEqual({ new_address: NEW }));
    await delay(50);
    expect(calls).not.toContainEqual({ email: NEW, type: "sign-in" });
    answered.resolve();

    expect(await screen.findByLabelText(/second email/)).toBeInTheDocument();
    expect(calls).toContainEqual({ email: OLD, type: "email-verification" });
  });

  it("sends no code when that list can't be read", async () => {
    const calls = services();
    answerAuth("/list-accounts", () => HttpResponse.json({}, { status: 500 }));
    await askForCode();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /The sign-in service had a problem/,
    );
    expect(calls).not.toContainEqual({ email: NEW, type: "sign-in" });
  });

  it("says when only one of two new codes went out", async () => {
    services({ providers: ["apple"] });
    await askForCode();
    await screen.findByLabelText("Code");
    answerAuth("/email-otp/send-verification-otp", async ({ request }) => {
      const { email } = (await request.json()) as { email: string };
      return email === NEW
        ? HttpResponse.json({ success: true })
        : HttpResponse.json({}, { status: 429 });
    });
    await userEvent.click(button("Send a new code"));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      `Only the email to ${NEW} went out. That was too many tries. Wait a minute, then try again.`,
    );
  });

  it.each(["address", "code"])("cancels the %s step", async (step) => {
    services();
    if (step === "code") {
      await askForCode();
      await screen.findByLabelText("Code");
    } else {
      renderWithProviders(<Account />);
      await userEvent.click(await screen.findByText("Change address"));
    }
    await userEvent.click(button("Cancel"));

    expect(button("Change address")).toBeInTheDocument();
    expect(
      screen.getByRole("region", { name: "Change address" }),
    ).toHaveFocus();
  });
});
