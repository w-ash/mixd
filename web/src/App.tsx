import { NeonAuthUIProvider } from "@neondatabase/auth/react/ui";
import { LucideProvider } from "lucide-react";
import { type ComponentType, lazy, Suspense } from "react";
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

/** A route's element: the page, or its skeleton while the code loads. */
const page = (Page: ComponentType) => (
  <Suspense fallback={<PageSkeleton />}>
    <Page />
  </Suspense>
);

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
const Albums = lazy(() =>
  import("./pages/Albums").then((m) => ({ default: m.Albums })),
);
const AlbumDetail = lazy(() =>
  import("./pages/AlbumDetail").then((m) => ({ default: m.AlbumDetail })),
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
                      <Route path="auth/:pathname" element={page(Login)} />
                    </>
                  )}
                  {/* OAuth consent (v0.9.5): auth-guarded but chrome-free —
                      a focused decision card, not an app page. */}
                  <Route
                    path="oauth/consent"
                    element={
                      authEnabled ? (
                        <AuthGuard>{page(OAuthConsentPage)}</AuthGuard>
                      ) : (
                        page(OAuthConsentPage)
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
                    <Route index element={page(Dashboard)} />
                    <Route
                      path="imports"
                      element={<Navigate to="/settings/sync" replace />}
                    />
                    <Route path="playlists" element={page(Playlists)} />
                    <Route
                      path="playlists/:id"
                      element={page(PlaylistDetail)}
                    />
                    <Route path="workflows" element={page(Workflows)} />
                    <Route
                      path="workflows/new"
                      element={page(WorkflowEditor)}
                    />
                    <Route
                      path="workflows/:id/edit"
                      element={page(WorkflowEditor)}
                    />
                    <Route
                      path="workflows/:id"
                      element={page(WorkflowDetail)}
                    />
                    <Route
                      path="workflows/:id/runs/:runId"
                      element={page(WorkflowRunDetail)}
                    />
                    <Route path="library" element={page(Library)} />
                    <Route path="library/plays" element={page(Plays)} />
                    <Route path="library/:id" element={page(TrackDetail)} />
                    <Route path="artists" element={page(Artists)} />
                    <Route path="artists/:id" element={page(ArtistDetail)} />
                    <Route path="albums" element={page(Albums)} />
                    <Route path="albums/:id" element={page(AlbumDetail)} />
                    <Route
                      path="settings"
                      element={<Navigate to="integrations" replace />}
                    />
                    <Route
                      path="settings/integrations"
                      element={page(Integrations)}
                    />
                    <Route path="settings/sync" element={page(Sync)} />
                    <Route path="settings/tags" element={page(Tags)} />
                    <Route
                      path="settings/imports"
                      element={page(ImportHistoryPage)}
                    />
                    <Route
                      path="settings/assistant"
                      element={page(Assistant)}
                    />
                    {authEnabled && (
                      <Route path="settings/account" element={page(Account)} />
                    )}
                    <Route path="chat" element={page(ChatPage)} />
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
