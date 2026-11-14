import { CheckCircle2, Loader2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { api } from "../api";
import { Alert } from "../components/ui";
import { pendingSignIn, reportToOpener, type SignInResult } from "../oauth";

/**
 * Where providers' sign-ins come back to. In the usual popup, it reports to the Connectors form
 * that opened it and closes; after a full-page sign-in, it reopens that form.
 */
export default function OAuthReturnPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  // React's development mode runs effects twice; the pending sign-in must be used once.
  const handled = useRef(false);

  useEffect(() => {
    if (handled.current) return;
    handled.current = true;
    const pending = pendingSignIn.get();
    if (!pending) {
      setError(params.get("error") ?? "This sign-in wasn't started from DevLens, or it was cancelled. Start again from Connectors.");
      return;
    }
    // Just installed the GitHub App: sign in again so DevLens sees the new installation.
    if (params.get("installed")) {
      api.oauthStart(pending.projectId, pending.kind).then(
        ({ url }) => window.location.assign(url),
        (e: Error) => setError(e.message),
      );
      return;
    }
    pendingSignIn.set(null);
    const grant = params.get("grant") ?? undefined;
    const failure = params.get("error") ?? undefined;
    if (pending.popup) {
      reportToOpener({ kind: pending.kind, grant, error: failure });
      setDone(true);
      window.close();
      return;
    }
    const result: SignInResult = { kind: pending.kind, name: pending.name, connectorId: pending.connectorId, grant, error: failure };
    navigate(`/projects/${pending.projectId}/connectors`, { replace: true, state: { signIn: result } });
  }, [params, navigate]);

  return (
    <main className="page" style={{ maxWidth: 560 }}>
      {error ? (
        <div className="stack">
          <Alert kind="error">{error}</Alert>
          <Link to="/">Back to projects</Link>
        </div>
      ) : done ? (
        <p className="muted row">
          <CheckCircle2 size={16} /> Done. You can close this window.
        </p>
      ) : (
        <p className="muted row">
          <Loader2 size={16} className="spin" /> Finishing sign-in…
        </p>
      )}
    </main>
  );
}
