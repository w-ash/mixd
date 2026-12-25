import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { authClient } from "#/api/auth";
import {
  answerSession,
  neverAnswers,
  signedIn,
  signedOut,
} from "#/test/auth-service";

import { SessionBoundary } from "./SessionBoundary";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

// jsdom can't load a page. That the page load comes is tested in the browser.
const loadPage = vi.hoisted(() => vi.fn());
vi.mock("#/lib/page-load", () => ({ loadPage }));

const renderApp = () =>
  render(<SessionBoundary>What the app holds</SessionBoundary>);

describe("SessionBoundary", () => {
  beforeEach(() => loadPage.mockReset());

  it("takes the app away when the session ends", async () => {
    await answerSession(signedIn);
    renderApp();
    expect(screen.getByText("What the app holds")).toBeInTheDocument();

    await act(() => answerSession(signedOut));

    expect(screen.queryByText("What the app holds")).not.toBeInTheDocument();
    expect(loadPage).toHaveBeenCalledWith("/auth/sign-in");
  });

  it("starts anew at home when another user takes the place of the first", async () => {
    await answerSession(signedIn);
    renderApp();

    // The client answers from memory for a minute, so the other user goes in here.
    act(() => {
      const session = authClient?.$store.atoms.session;
      const { data, ...rest } = session?.get() ?? {};
      session?.set({ ...rest, data: { ...data, user: { id: "user-456" } } });
    });

    expect(screen.queryByText("What the app holds")).not.toBeInTheDocument();
    expect(loadPage).toHaveBeenCalledWith("/");
    expect(loadPage).not.toHaveBeenCalledWith("/auth/sign-in");
  });

  it.each([
    ["the first user signs in", signedOut, signedIn],
    ["the session is read for the first time", neverAnswers, signedIn],
  ])("leaves the app alone when %s", async (_name, before, after) => {
    await answerSession(before);
    renderApp();

    await act(() => answerSession(after));

    expect(screen.getByText("What the app holds")).toBeInTheDocument();
    expect(loadPage).not.toHaveBeenCalled();
  });
});
