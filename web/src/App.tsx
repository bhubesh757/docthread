import { Loader2 } from "lucide-react";
import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AppShell } from "./components/layout/AppShell";
import { useAuth } from "./lib/auth";
import { ChatPage } from "./pages/Chat";
import { SignInPage } from "./pages/SignIn";

// Heavier admin pages are split into their own chunks.
const KnowledgePage = lazy(() => import("./pages/Knowledge").then((m) => ({ default: m.KnowledgePage })));
const SearchPage = lazy(() => import("./pages/SearchPlayground").then((m) => ({ default: m.SearchPage })));
const AdminPage = lazy(() => import("./pages/Admin").then((m) => ({ default: m.AdminPage })));
const InsightsPage = lazy(() => import("./pages/Insights").then((m) => ({ default: m.InsightsPage })));
const EvaluationPage = lazy(() => import("./pages/Evaluation").then((m) => ({ default: m.EvaluationPage })));
const SettingsPage = lazy(() => import("./pages/Settings").then((m) => ({ default: m.SettingsPage })));

function FullPageSpinner() {
  return (
    <div className="grid h-full place-items-center" role="status" aria-label="Loading">
      <Loader2 className="h-6 w-6 animate-spin text-primary" />
    </div>
  );
}

function RequireAuth({ children }: { children: ReactNode }) {
  const { token, loading } = useAuth();
  const location = useLocation();
  if (!token) return <Navigate to="/signin" replace state={{ from: location.pathname }} />;
  if (loading) return <FullPageSpinner />;
  return <>{children}</>;
}

function AdminOnly({ children }: { children: ReactNode }) {
  const { isAdmin } = useAuth();
  return isAdmin ? <>{children}</> : <Navigate to="/chat" replace />;
}

export function App() {
  return (
    <Routes>
      <Route path="/signin" element={<SignInPage />} />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route index element={<Navigate to="/chat" replace />} />
        <Route path="/chat" element={<ChatPage />} />
        <Route
          path="/knowledge"
          element={
            <Suspense fallback={<FullPageSpinner />}>
              <KnowledgePage />
            </Suspense>
          }
        />
        <Route
          path="/search"
          element={
            <Suspense fallback={<FullPageSpinner />}>
              <SearchPage />
            </Suspense>
          }
        />
        <Route
          path="/insights"
          element={
            <AdminOnly>
              <Suspense fallback={<FullPageSpinner />}>
                <InsightsPage />
              </Suspense>
            </AdminOnly>
          }
        />
        <Route
          path="/evaluation"
          element={
            <AdminOnly>
              <Suspense fallback={<FullPageSpinner />}>
                <EvaluationPage />
              </Suspense>
            </AdminOnly>
          }
        />
        <Route
          path="/admin"
          element={
            <AdminOnly>
              <Suspense fallback={<FullPageSpinner />}>
                <AdminPage />
              </Suspense>
            </AdminOnly>
          }
        />
        <Route
          path="/settings"
          element={
            <Suspense fallback={<FullPageSpinner />}>
              <SettingsPage />
            </Suspense>
          }
        />
      </Route>
      <Route path="*" element={<Navigate to="/chat" replace />} />
    </Routes>
  );
}
