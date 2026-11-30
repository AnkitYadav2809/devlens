import { FileSearch, Lock, ShieldCheck } from "lucide-react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { useAuth } from "../auth";
import { Alert, LogoMark } from "../components/ui";

const FEATURES = [
  {
    icon: ShieldCheck,
    title: "Privacy Gateway first",
    text: "Secrets, credentials and personal data are redacted before any model sees them.",
  },
  {
    icon: FileSearch,
    title: "Answers you can check",
    text: "Every finding cites the exact chat, log or document it came from.",
  },
  {
    icon: Lock,
    title: "Runs on your machine",
    text: "Local models via Ollama. Your team's conversations never leave your infrastructure.",
  },
];

/** Two-column auth layout shared by sign-in, password reset and invite pages. */
export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="auth">
      <aside className="auth-brand">
        <span className="brand">
          <LogoMark />
          DevLens
        </span>
        <div className="auth-hero">
          <img className="auth-logo" src="/logo.png" alt="" />
          <h1>Debug faster, without leaking a single secret.</h1>
          <p>Turn your team's chats, logs and docs into evidence-backed answers.</p>
          <div className="features">
            {FEATURES.map(({ icon: Icon, title, text }) => (
              <div className="feature" key={title}>
                <span className="feature-icon">
                  <Icon size={17} />
                </span>
                <div>
                  <strong>{title}</strong>
                  <span>{text}</span>
                </div>
              </div>
            ))}
          </div>
          <div className="auth-preview" aria-hidden>
            <div className="auth-preview-q">Why is checkout returning 500s since this afternoon?</div>
            <div className="auth-preview-a">
              <img src="/logo.png" alt="" />
              <div>
                <p>The deploy at 14:02 halved the database pool <mark>[1]</mark>, and requests queue until they time out <mark>[2]</mark>.</p>
                <span className="auth-preview-chips">
                  <span>#incidents · Slack</span><span>pool.py lines 40–75</span><span className="ok">2 secrets redacted</span>
                </span>
              </div>
            </div>
          </div>
        </div>
        <span className="auth-foot">Privacy-first debugging assistant · runs on your own machine</span>
      </aside>
      <main className="auth-main">
        <div className="auth-card">
          <span className="brand auth-only-brand">
            <LogoMark />
            DevLens
          </span>
          {children}
        </div>
      </main>
    </div>
  );
}

interface AuthFormProps {
  // Invite links know the address the account must use.
  email?: string;
  initialMode?: "login" | "register";
}

export function AuthForm({ email: fixedEmail, initialMode = "login" }: AuthFormProps) {
  const { login, register } = useAuth();
  const [mode, setMode] = useState(initialMode);
  // Invite pages pin the email and may always create an account; the plain sign-in page only
  // offers it when the server allows open sign-up.
  const [canRegister, setCanRegister] = useState(Boolean(fixedEmail));
  useEffect(() => {
    if (fixedEmail) return;
    api.authConfig().then((c) => setCanRegister(c.registration_open), () => setCanRegister(true));
  }, [fixedEmail]);
  const [email, setEmail] = useState(fixedEmail ?? "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await (mode === "login" ? login : register)(email, password);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="stack" onSubmit={submit}>
      <label>
        Email
        <input
          type="email"
          autoComplete="email"
          placeholder="you@company.com"
          required
          readOnly={fixedEmail !== undefined}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />
      </label>
      <label>
        <span className="label-row">
          Password
          {mode === "login" && <Link to="/forgot-password">Forgot password?</Link>}
        </span>
        <input
          type="password"
          autoComplete={mode === "login" ? "current-password" : "new-password"}
          placeholder={mode === "register" ? "At least 12 characters" : ""}
          required
          minLength={mode === "register" ? 12 : 1}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>

      {error && <Alert kind="error">{error}</Alert>}

      <button type="submit" disabled={busy}>
        {busy ? "Please wait…" : mode === "login" ? "Sign in" : "Create account"}
      </button>
      {mode === "login" && !canRegister ? (
        <p className="auth-switch">Sign-up is by invitation only: ask a project admin to invite you.</p>
      ) : (
      <p className="auth-switch">
        {mode === "login" ? "New to DevLens? " : "Already have an account? "}
        <button
          type="button"
          className="link"
          onClick={() => {
            setMode(mode === "login" ? "register" : "login");
            setError(null);
          }}
        >
          {mode === "login" ? "Create an account" : "Sign in"}
        </button>
      </p>
      )}
    </form>
  );
}

export default function LoginPage() {
  return (
    <AuthLayout>
      <div className="auth-title">
        <h1>Welcome back</h1>
        <p>Sign in to your workspace.</p>
      </div>
      <AuthForm />
    </AuthLayout>
  );
}
