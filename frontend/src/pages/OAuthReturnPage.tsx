import { Loader2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { Alert } from "../components/ui";
import { pendingSignIn, signIn, type SignInResult } from "../oauth";

/** Where providers' sign-ins come back to: reopens the Connectors form that started them. */
export default function OAuthReturnPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);
  // React's development mode runs effects twice; the pending sign-in must be used once.
  const handled = useRef(false);

  useEffect(() => {
    if (handled.current) return;
    handled.current = true;
    const pending = pendingSignIn.get();
    if (!pending) {
      setError(params.get("error") ?? "This sign-in wasn't started from this browser tab. Start again from Connectors.");
      return;
    }
    // Just installed the GitHub App: sign in again so DevLens sees the new installation.
    if (params.get("installed")) {
      signIn(pending).catch((e) => setError(e.message));
      return;
    }
    pendingSignIn.set(null);
    const result: SignInResult = {
      kind: pending.kind,
      name: pending.name,
      connectorId: pending.connectorId,
      grant: params.get("grant") ?? undefined,
      error: params.get("error") ?? undefined,
    };
    navigate(`/projects/${pending.projectId}/connectors`, { replace: true, state: { signIn: result } });
  }, [params, navigate]);

  return (
    <main className="page" style={{ maxWidth: 560 }}>
      {error ? (
        <div className="stack">
          <Alert kind="error">{error}</Alert>
          <Link to="/">Back to projects</Link>
        </div>
      ) : (
        <p className="muted row">
          <Loader2 size={16} className="spin" /> Finishing sign-in…
        </p>
      )}
    </main>
  );
}
