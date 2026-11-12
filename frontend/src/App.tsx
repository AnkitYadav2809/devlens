import { Navigate, Route, Routes } from "react-router-dom";

import { useAuth } from "./auth";
import TopBar from "./components/TopBar";
import InvitePage from "./pages/InvitePage";
import LoginPage from "./pages/LoginPage";
import OAuthReturnPage from "./pages/OAuthReturnPage";
import InsightsPage from "./pages/InsightsPage";
import { ConfirmEmailPage, ForgotPasswordPage, ResetPasswordPage } from "./pages/PasswordPages";
import ProfilePage from "./pages/ProfilePage";
import ProjectPage from "./pages/ProjectPage";
import ProjectsPage from "./pages/ProjectsPage";

export default function App() {
  const { user, loading } = useAuth();

  if (loading) return <div className="center muted">Loading…</div>;

  return (
    <Routes>
      {/* Reachable signed in or out: they come from emailed links. */}
      <Route path="/forgot-password" element={<ForgotPasswordPage />} />
      <Route path="/reset-password/:token" element={<ResetPasswordPage />} />
      <Route path="/invite/:token" element={<InvitePage />} />
      <Route path="/confirm-email/:token" element={<ConfirmEmailPage />} />
      {!user ? (
        <Route path="*" element={<LoginPage />} />
      ) : (
        <>
          <Route
            path="/"
            element={
              <>
                <TopBar />
                <main className="page">
                  <ProjectsPage />
                </main>
              </>
            }
          />
          <Route path="/projects/:projectId/*" element={<ProjectPage />} />
          <Route path="/insights/*" element={<InsightsPage />} />
          <Route path="/profile" element={<ProfilePage />} />
          <Route path="/oauth/return" element={<OAuthReturnPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </>
      )}
    </Routes>
  );
}
