import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type RenderOptions, render } from "@testing-library/react";
import { type ReactElement, type ReactNode, useState } from "react";
import { MemoryRouter, type MemoryRouterProps } from "react-router";
import { vi } from "vitest";

import { TooltipProvider } from "#/components/ui/tooltip";
import { ThemeProvider } from "#/contexts/ThemeContext";
import { WorkflowExecutionProvider } from "#/contexts/WorkflowExecutionContext";
import { AnnounceProvider } from "#/hooks/useAnnounce";
import { UndoToastProvider } from "#/hooks/useUndoToast";

interface ProvidersProps {
  children: ReactNode;
  routerProps?: MemoryRouterProps;
  /** Supply your own client to assert on cache contents after a mutation. */
  queryClient?: QueryClient;
}

// `wasInvalidated` is deliberately not re-exported: it is an invalidation
// probe, not a rendering helper, so it is imported from `query-utils` directly.
export { createTestQueryClient } from "./query-utils";

import { createTestQueryClient } from "./query-utils";

function Providers({
  children,
  routerProps,
  queryClient: providedClient,
}: ProvidersProps) {
  const [fallbackClient] = useState(createTestQueryClient);
  const queryClient = providedClient ?? fallbackClient;
  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <WorkflowExecutionProvider>
          <TooltipProvider>
            <MemoryRouter {...routerProps}>
              <AnnounceProvider>
                <UndoToastProvider>{children}</UndoToastProvider>
              </AnnounceProvider>
            </MemoryRouter>
          </TooltipProvider>
        </WorkflowExecutionProvider>
      </QueryClientProvider>
    </ThemeProvider>
  );
}

interface ExtendedRenderOptions extends Omit<RenderOptions, "wrapper"> {
  routerProps?: MemoryRouterProps;
  queryClient?: QueryClient;
}

export function renderWithProviders(
  ui: ReactElement,
  { routerProps, queryClient, ...options }: ExtendedRenderOptions = {},
) {
  return render(ui, {
    wrapper: ({ children }) => (
      <Providers routerProps={routerProps} queryClient={queryClient}>
        {children}
      </Providers>
    ),
    ...options,
  });
}

function matchesQuery(query: string, width: number): boolean {
  const max = /\(\s*max-width\s*:\s*(\d+)px\s*\)/.exec(query);
  if (max) return width <= Number(max[1]);
  const min = /\(\s*min-width\s*:\s*(\d+)px\s*\)/.exec(query);
  if (min) return width >= Number(min[1]);
  return false;
}

/**
 * Per-test viewport mock for components that branch on `useIsMobile()` or
 * other `matchMedia` consumers. The default stub in `setup.ts` returns
 * `matches: false` for every query — call this in a test or `beforeEach`
 * to simulate a specific viewport width.
 *
 * Parses `(max-width: Npx)` and `(min-width: Npx)`; other media features
 * fall back to `false`.
 */
export function mockMatchMedia(width: number) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    configurable: true,
    value: (query: string) => ({
      matches: matchesQuery(query, width),
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
}

/**
 * Show lists as cards: jsdom measures every box as 0 wide, and this observer
 * never reports the desktop width that `setup.ts` does. The caller unstubs with
 * `vi.unstubAllGlobals()`.
 */
export function stubNarrowContainer() {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
}

export { screen, waitFor, within } from "@testing-library/react";
export { default as userEvent } from "@testing-library/user-event";
