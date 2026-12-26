import { fireEvent } from "@testing-library/react";
import { delay, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { answerAuth, signedOut } from "#/test/auth-service";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { DeleteAccount } from "./DeleteAccount";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

// jsdom can't load a page. That the page load comes is tested in the browser.
const loadPage = vi.hoisted(() => vi.fn());
vi.mock("#/lib/page-load", () => ({ loadPage }));

const ADDRESS = "ada@example.com";

const signsInWith = (...providers: string[]) =>
  answerAuth("/list-accounts", () =>
    HttpResponse.json(
      providers.map((providerId) => ({ id: providerId, providerId })),
    ),
  );

/** The service. It gives the answers in turn, and notes what each call sent. */
function answerDeletion(...answers: (() => Response | Promise<Response>)[]) {
  const sent: unknown[] = [];
  answerAuth("/delete-user", async ({ request }) => {
    sent.push(await request.json());
    const answer = answers[sent.length - 1];
    return answer
      ? answer()
      : HttpResponse.json({ success: true, message: "User deleted" });
  });
  return sent;
}

const refuse = (code: string) => () =>
  HttpResponse.json({ code }, { status: 400 });

const addressField = () => screen.getByLabelText(`Type ${ADDRESS} to confirm`);
const passwordField = () => screen.getByLabelText("Your password");
const button = (name: string) => screen.getByRole("button", { name });
const deleteButton = () => button("Delete account for good");

async function openDialog() {
  renderWithProviders(<DeleteAccount user={{ id: "u1", email: ADDRESS }} />);
  await userEvent.click(button("Delete account"));
}

async function fillIn(address = ADDRESS, password = "a-password-1") {
  await userEvent.type(addressField(), address);
  await userEvent.type(passwordField(), password);
}

describe("DeleteAccount", () => {
  beforeEach(() => {
    loadPage.mockReset();
    answerAuth("/get-session", signedOut);
    answerAuth("/sign-out", () => HttpResponse.json({ success: true }));
    signsInWith("credential", "apple");
  });

  it("needs the account's address and a password", async () => {
    await openDialog();
    expect(button("Cancel")).toHaveFocus();
    expect(deleteButton()).toBeDisabled();

    await userEvent.type(addressField(), ADDRESS);
    expect(deleteButton()).toBeDisabled();
    await userEvent.type(passwordField(), "a-password-1");
    expect(deleteButton()).toBeEnabled();

    await userEvent.type(addressField(), "x");
    expect(deleteButton()).toBeDisabled();
  });

  it("sends the password, then loads the sign-in page", async () => {
    const sent = answerDeletion();
    await openDialog();
    // A phone's keyboard can write a capital and add a space.
    await fillIn("Ada@example.com ");
    await userEvent.click(deleteButton());

    await waitFor(() => expect(loadPage).toHaveBeenCalledWith("/auth/sign-in"));
    expect(sent).toEqual([{ password: "a-password-1" }]);
  });

  it("sends nothing on Enter in a field", async () => {
    const sent = answerDeletion();
    await openDialog();
    await fillIn();
    await userEvent.type(passwordField(), "{Enter}");
    await userEvent.type(addressField(), "{Enter}");

    // The other password shows that this press made the only call.
    await userEvent.type(passwordField(), "2");
    await userEvent.click(deleteButton());
    await waitFor(() => expect(loadPage).toHaveBeenCalled());
    expect(sent).toEqual([{ password: "a-password-12" }]);
  });

  it("sends one call, however often the button is pressed", async () => {
    const sent = answerDeletion();
    await openDialog();
    await fillIn();
    fireEvent.click(deleteButton());
    fireEvent.click(deleteButton());

    // The sign-in page is still loading when the third press comes.
    await waitFor(() => expect(loadPage).toHaveBeenCalled());
    fireEvent.click(deleteButton());
    await delay(50);
    expect(sent).toHaveLength(1);
  });

  it("says that the password is wrong, and takes the next one", async () => {
    const sent = answerDeletion(refuse("INVALID_PASSWORD"));
    await openDialog();
    await fillIn(ADDRESS, "wrong");
    await userEvent.click(deleteButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That isn't this account's password. Check it, then try again.",
    );
    expect(loadPage).not.toHaveBeenCalled();

    await userEvent.clear(passwordField());
    await userEvent.type(passwordField(), "a-password-1");
    await userEvent.click(deleteButton());
    await waitFor(() => expect(loadPage).toHaveBeenCalled());
    expect(sent).toEqual([{ password: "wrong" }, { password: "a-password-1" }]);
  });

  it("forgets what was typed and said when it closes", async () => {
    answerDeletion(refuse("INVALID_PASSWORD"));
    await openDialog();
    await fillIn();
    await userEvent.click(deleteButton());
    await screen.findByRole("alert");

    await userEvent.click(button("Cancel"));
    await userEvent.click(button("Delete account"));

    expect(addressField()).toHaveValue("");
    expect(passwordField()).toHaveValue("");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("can't be closed once the deletion is on its way", async () => {
    const answered = Promise.withResolvers<Response>();
    answerDeletion(() => answered.promise);
    await openDialog();
    await fillIn();
    await userEvent.click(deleteButton());

    await waitFor(() => expect(button("Cancel")).toBeDisabled());
    await userEvent.keyboard("{Escape}");
    expect(deleteButton()).toBeDisabled();

    answered.resolve(refuse("INVALID_PASSWORD")());
    await screen.findByRole("alert");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("asks an account without a password for a recent sign-in", async () => {
    signsInWith("apple");
    const sent = answerDeletion(refuse("SESSION_EXPIRED"));
    await openDialog();
    await waitFor(() =>
      expect(screen.queryByLabelText("Your password")).not.toBeInTheDocument(),
    );
    await userEvent.type(addressField(), ADDRESS);
    await userEvent.click(deleteButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "You signed in too long ago for this. Sign out, sign in again, then try once more.",
    );
    expect(sent).toEqual([{}]);
  });

  it("asks for a password when it can't read how the user signs in", async () => {
    answerAuth("/list-accounts", () => HttpResponse.json({}, { status: 500 }));
    answerDeletion(refuse("CREDENTIAL_ACCOUNT_NOT_FOUND"));
    await openDialog();
    await fillIn();
    await userEvent.click(deleteButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This account has no password. Load the page again, then try once more.",
    );
  });
});
