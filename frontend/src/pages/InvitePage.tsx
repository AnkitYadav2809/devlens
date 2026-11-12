import { UserPlus } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api, type InvitePreview } from "../api";
import { useAuth } from "../auth";
import { Alert } from "../components/ui";
import { AuthForm, AuthLayout } from "./LoginPage";

export default function InvitePage() {
  const { token = "" } = useParams();
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [invite, setInvite] = useState<InvitePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.previewInvite(token).then(setInvite, (e) => setError(e.message));
  }, [token]);

  const accept = async () => {
    setBusy(true);
    setError(null);
    try {
      const { project_id } = await api.acceptInvite(token);
      navigate(`/projects/${project_id}`, { replace: true });
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  let body;
  if (!invite) {
    body = error ? <Alert kind="error">{error}</Alert> : <p className="muted">Loading invite…</p>;
  } else if (!user) {
    body = (
      <>
        <p className="muted">
          {invite.account_exists ? "Sign in" : "Create an account"} with <strong>{invite.email}</strong> to accept.
        </p>
        <AuthForm email={invite.email} initialMode={invite.account_exists ? "login" : "register"} />
      </>
    );
  } else if (user.email !== invite.email) {
    body = (
      <>
        <Alert kind="error">
          You're signed in as {user.email}, but this invite is for {invite.email}.
        </Alert>
        <button className="secondary" onClick={logout}>
          Sign out and switch account
        </button>
      </>
    );
  } else {
    body = (
      <>
        {error && <Alert kind="error">{error}</Alert>}
        <button onClick={accept} disabled={busy}>
          <UserPlus size={16} />
          {busy ? "Joining…" : `Join ${invite.project_name}`}
        </button>
      </>
    );
  }

  return (
    <AuthLayout>
      <div className="auth-title">
        <h1>{invite ? `Join ${invite.project_name}` : "Project invite"}</h1>
        {invite && (
          <p>
            {invite.invited_by ?? "Someone"} invited you as{" "}
            <span className={`badge role-${invite.role}`}>{invite.role}</span>
          </p>
        )}
      </div>
      {body}
      <Link to="/" className="small">
        Go to DevLens
      </Link>
    </AuthLayout>
  );
}
