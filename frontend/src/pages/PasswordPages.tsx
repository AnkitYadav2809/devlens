import { ArrowLeft, MailCheck } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../api";
import { useAuth } from "../auth";
import { Alert } from "../components/ui";
import { AuthLayout } from "./LoginPage";

function BackToSignIn() {
  return (
    <Link to="/" className="small row">
      <ArrowLeft size={14} /> Back to sign in
    </Link>
  );
}

export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await api.forgotPassword(email);
      setSent(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthLayout>
      {sent ? (
        <>
          <div className="auth-title">
            <MailCheck size={28} className="muted" />
            <h1>Check your email</h1>
            <p>
              If an account exists for <strong>{email}</strong>, a reset link is on its way. It works once and expires
              in 30 minutes.
            </p>
          </div>
          <BackToSignIn />
        </>
      ) : (
        <>
          <div className="auth-title">
            <h1>Reset your password</h1>
            <p>Enter your email and we'll send you a link to choose a new one.</p>
          </div>
          <form className="stack" onSubmit={submit}>
            <label>
              Email
              <input
                type="email"
                autoComplete="email"
                placeholder="you@company.com"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </label>
            {error && <Alert kind="error">{error}</Alert>}
            <button type="submit" disabled={busy}>
              {busy ? "Sending…" : "Send reset link"}
            </button>
          </form>
          <BackToSignIn />
        </>
      )}
    </AuthLayout>
  );
}

export function ResetPasswordPage() {
  const { token = "" } = useParams();
  const { startSession } = useAuth();
  const navigate = useNavigate();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (password !== confirm) {
      setError("Passwords don't match.");
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await startSession((await api.resetPassword(token, password)).access_token);
      navigate("/", { replace: true });
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <AuthLayout>
      <div className="auth-title">
        <h1>Choose a new password</h1>
        <p>This signs you out on every other device.</p>
      </div>
      <form className="stack" onSubmit={submit}>
        <label>
          New password
          <input
            type="password"
            autoComplete="new-password"
            placeholder="At least 12 characters"
            required
            minLength={12}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        <label>
          Confirm password
          <input
            type="password"
            autoComplete="new-password"
            required
            minLength={12}
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
          />
        </label>
        {error && <Alert kind="error">{error}</Alert>}
        <button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Set password"}
        </button>
      </form>
      <Link to="/forgot-password" className="small">
        Need a new link?
      </Link>
    </AuthLayout>
  );
}

export function ConfirmEmailPage() {
  const { token = "" } = useParams();
  const { user, setUser } = useAuth();
  const [state, setState] = useState<"working" | "done" | "error">("working");
  const [message, setMessage] = useState("");

  useEffect(() => {
    api.confirmEmail(token).then(
      (updated) => {
        if (user && user.id === updated.id) setUser({ ...user, email: updated.email });
        setMessage(updated.email);
        setState("done");
      },
      (e) => {
        setMessage(e.message);
        setState("error");
      },
    );
    // Run once per link.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  return (
    <AuthLayout>
      <div className="auth-title">
        <h1>{state === "done" ? "Email confirmed" : state === "error" ? "Couldn't confirm" : "Confirming…"}</h1>
        {state === "done" && <p>Your DevLens email is now <strong>{message}</strong>.</p>}
      </div>
      {state === "error" && <Alert kind="error">{message}</Alert>}
      <BackToSignIn />
    </AuthLayout>
  );
}
