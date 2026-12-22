import { NeonAuthUIProvider } from "@neondatabase/auth/react/ui";
import { LucideProvider } from "lucide-react";
import { lazy, Suspense } from "react";
import {
  BrowserRouter,
  Navigate,
  Route,
  Link as RouterLink,
  Routes,
  useNavigate,
} from "react-router";

import { authClient, authEnabled } from "./api/auth";
import { AuthGuard } from "./components/auth/AuthGuard";
import { PageLayout } from "./components/layout/PageLayout";
import { Skeleton } from "./components/ui/skeleton";
import { Toaster } from "./components/ui/sonner";
import { TooltipProvider } from "./components/ui/tooltip";
import { OperationsProvider } from "./contexts/OperationsContext";
import { WorkflowExecutionProvider } from "./contexts/WorkflowExecutionContext";
import { AnnounceProvider } from "./hooks/useAnnounce";
import { UndoToastProvider } from "./hooks/useUndoToast";

const Login = lazy(() =>
  import("./pages/Login").then((m) => ({ default: m.Login })),
);

function PageSkeleton() {
  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-4 w-80" />
      </div>
      <Skeleton className="h-64 w-full rounded-lg" />
    </div>
  );
}

const Dashboard = lazy(() =>
  import("./pages/Dashboard").then((m) => ({ default: m.Dashboard })),
);
const Playlists = lazy(() =>
  import("./pages/Playlists").then((m) => ({ default: m.Playlists })),
);
const PlaylistDetail = lazy(() =>
  import("./pages/PlaylistDetail").then((m) => ({ default: m.PlaylistDetail })),
);
const Integrations = lazy(() =>
  import("./pages/settings/Integrations").then((m) => ({
    default: m.Integrations,
  })),
);
const Assistant = lazy(() =>
  import("./pages/settings/Assistant").then((m) => ({ default: m.Assistant })),
);
const Sync = lazy(() =>
  import("./pages/settings/Sync").then((m) => ({ default: m.Sync })),
);
const Account = lazy(() =>
  import("./pages/settings/Account").then((m) => ({ default: m.Account })),
);
const Tags = lazy(() =>
  import("./pages/settings/Tags").then((m) => ({ default: m.Tags })),
);
const ImportHistoryPage = lazy(() =>
  import("./pages/settings/ImportHistoryPage").then((m) => ({
    default: m.ImportHistoryPage,
  })),
);
const Library = lazy(() =>
  import("./pages/Library").then((m) => ({ default: m.Library })),
);
const Plays = lazy(() =>
  import("./pages/Plays").then((m) => ({ default: m.Plays })),
);
const TrackDetail = lazy(() =>
  import("./pages/TrackDetail").then((m) => ({ default: m.TrackDetail })),
);
const Artists = lazy(() =>
  import("./pages/Artists").then((m) => ({ default: m.Artists })),
);
const ArtistDetail = lazy(() =>
  import("./pages/ArtistDetail").then((m) => ({ default: m.ArtistDetail })),
);
const Workflows = lazy(() =>
  import("./pages/Workflows").then((m) => ({ default: m.Workflows })),
);
const WorkflowDetail = lazy(() =>
  import("./pages/WorkflowDetail").then((m) => ({
    default: m.WorkflowDetail,
  })),
);
const WorkflowRunDetail = lazy(() =>
  import("./pages/WorkflowRunDetail").then((m) => ({
    default: m.WorkflowRunDetail,
  })),
);
const WorkflowEditor = lazy(() => import("./pages/WorkflowEditor"));
const OAuthConsentPage = lazy(() =>
  import("./pages/OAuthConsentPage").then((m) => ({
    default: m.OAuthConsentPage,
  })),
);
const ChatPage = lazy(() =>
  import("./pages/ChatPage").then((m) => ({ default: m.ChatPage })),
);

function NeonAuthLink({
  href,
  children,
  ...props
}: {
  href: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <RouterLink to={href} {...props}>
      {children}
    </RouterLink>
  );
}

function AuthProvider({ children }: { children: React.ReactNode }) {
  const navigate = useNavigate();
  if (!authEnabled || !authClient) return children;

  return (
    <NeonAuthUIProvider
      authClient={authClient}
      credentials={{ confirmPassword: true }}
      navigate={navigate}
      Link={NeonAuthLink}
      redirectTo="/"
      defaultTheme="dark"
    >
      {children}
    </NeonAuthUIProvider>
  );
}

function AppProviders({ children }: { children: React.ReactNode }) {
  return (
    <AnnounceProvider>
      <UndoToastProvider>
        <OperationsProvider>{children}</OperationsProvider>
      </UndoToastProvider>
    </AnnounceProvider>
  );
}

export function App() {
  return (
    <LucideProvider size={16} strokeWidth={2}>
      <TooltipProvider>
        <WorkflowExecutionProvider>
          <BrowserRouter>
            <AuthProvider>
              <AppProviders>
                <Routes>
                  {authEnabled && (
                    <>
                      <Route
                        path="login"
                        element={<Navigate to="/auth/sign-in" replace />}
                      />
                      <Route
                        path="auth/:pathname"
                        element={
                          <Suspense fallback={<PageSkeleton />}>
                            <Login />
                          </Suspense>
                        }
                      />
                    </>
                  )}
                  {/* OAuth consent (v0.9.5): auth-guarded but chrome-free —
                      a focused decision card, not an app page. */}
                  <Route
                    path="oauth/consent"
                    element={
                      authEnabled ? (
                        <AuthGuard>
                          <Suspense fallback={<PageSkeleton />}>
                            <OAuthConsentPage />
                          </Suspense>
                        </AuthGuard>
                      ) : (
                        <Suspense fallback={<PageSkeleton />}>
                          <OAuthConsentPage />
                        </Suspense>
                      )
                    }
                  />
                  <Route
                    element={
                      authEnabled ? (
                        <AuthGuard>
                          <PageLayout />
                        </AuthGuard>
                      ) : (
                        <PageLayout />
                      )
                    }
                  >
                    <Route
                      index
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Dashboard />
                        </Suspense>
                      }
                    />
                    <Route
                      path="imports"
                      element={<Navigate to="/settings/sync" replace />}
                    />
                    <Route
                      path="playlists"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Playlists />
                        </Suspense>
                      }
                    />
                    <Route
                      path="playlists/:id"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <PlaylistDetail />
                        </Suspense>
                      }
                    />
                    <Route
                      path="workflows"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Workflows />
                        </Suspense>
                      }
                    />
                    <Route
                      path="workflows/new"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <WorkflowEditor />
                        </Suspense>
                      }
                    />
                    <Route
                      path="workflows/:id/edit"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <WorkflowEditor />
                        </Suspense>
                      }
                    />
                    <Route
                      path="workflows/:id"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <WorkflowDetail />
                        </Suspense>
                      }
                    />
                    <Route
                      path="workflows/:id/runs/:runId"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <WorkflowRunDetail />
                        </Suspense>
                      }
                    />
                    <Route
                      path="library"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Library />
                        </Suspense>
                      }
                    />
                    <Route
                      path="library/plays"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Plays />
                        </Suspense>
                      }
                    />
                    <Route
                      path="library/:id"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <TrackDetail />
                        </Suspense>
                      }
                    />
                    <Route
                      path="artists"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Artists />
                        </Suspense>
                      }
                    />
                    <Route
                      path="artists/:id"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <ArtistDetail />
                        </Suspense>
                      }
                    />
                    <Route
                      path="settings"
                      element={<Navigate to="integrations" replace />}
                    />
                    <Route
                      path="settings/integrations"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Integrations />
                        </Suspense>
                      }
                    />
                    <Route
                      path="settings/sync"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Sync />
                        </Suspense>
                      }
                    />
                    <Route
                      path="settings/tags"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Tags />
                        </Suspense>
                      }
                    />
                    <Route
                      path="settings/imports"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <ImportHistoryPage />
                        </Suspense>
                      }
                    />
                    <Route
                      path="settings/assistant"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <Assistant />
                        </Suspense>
                      }
                    />
                    {authEnabled && (
                      <Route
                        path="settings/account"
                        element={
                          <Suspense fallback={<PageSkeleton />}>
                            <Account />
                          </Suspense>
                        }
                      />
                    )}
                    <Route
                      path="chat"
                      element={
                        <Suspense fallback={<PageSkeleton />}>
                          <ChatPage />
                        </Suspense>
                      }
                    />
                    <Route path="*" element={<Navigate to="/" replace />} />
                  </Route>
                </Routes>
              </AppProviders>
              <Toaster />
            </AuthProvider>
          </BrowserRouter>
        </WorkflowExecutionProvider>
      </TooltipProvider>
    </LucideProvider>
  );
}
