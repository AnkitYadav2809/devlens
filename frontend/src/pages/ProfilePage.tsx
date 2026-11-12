import { KeyRound, LogOut, Mail, Trash2, UserRound } from "lucide-react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, tokenStore, type MyProject } from "../api";
import { useAuth } from "../auth";
import TopBar from "../components/TopBar";
import { Alert, Avatar, PageHeader } from "../components/ui";

function Section({ icon, title, hint, children }: { icon: ReactNode; title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="card stack">
      <div>
        <h2 className="row" style={{ gap: "0.45rem" }}>
          {icon} {title}
        </h2>
        {hint && <p className="hint">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

/** Runs a form action and reports its outcome inline. */
function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const run = async (action: () => Promise<string | void>) => {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const message = await action();
      if (message) setDone(message);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const feedback = (
    <>
      {error && <Alert kind="error">{error}</Alert>}
      {done && <Alert kind="success">{done}</Alert>}
    </>
  );
  return { busy, run, feedback };
}

function ProfileSection() {
  const { user, setUser } = useAuth();
  const [name, setName] = useState(user?.display_name ?? "");
  const { busy, run, feedback } = useAction();
  const save = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      setUser(await api.updateProfile(name.trim() || null));
      return "Profile saved.";
    });
  };
  return (
    <Section icon={<UserRound size={17} />} title="Profile" hint="Your name is shown to members of your projects. It's never sent to a model.">
      <div className="row">
        <Avatar label={name || user?.email || "?"} />
        <div>
          <strong>{name || "No display name"}</strong>
          <div className="hint">
            {user?.email}
            {user?.created_at && ` · member since ${new Date(user.created_at).toLocaleDateString()}`}
          </div>
        </div>
      </div>
      <form className="row" onSubmit={save}>
        <input aria-label="Display name" placeholder="Display name" maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
        <button type="submit" disabled={busy || name === (user?.display_name ?? "")}>
          Save
        </button>
      </form>
      {feedback}
    </Section>
  );
}

function EmailSection() {
  const { user } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const { busy, run, feedback } = useAction();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      await api.changeEmail(email, password);
      setPassword("");
      return `We sent a confirmation link to ${email}. Your email changes when you open it. ${user?.email} was told too.`;
    });
  };
  return (
    <Section icon={<Mail size={17} />} title="Email" hint={`Currently ${user?.email}. A change takes effect once you confirm it from the new address.`}>
      <form className="stack" onSubmit={submit}>
        <div className="row">
          <input type="email" required aria-label="New email" placeholder="New email" value={email} onChange={(e) => setEmail(e.target.value)} />
          <input type="password" required aria-label="Current password" placeholder="Current password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
          <button type="submit" disabled={busy}>
            Send confirmation
          </button>
        </div>
      </form>
      {feedback}
    </Section>
  );
}

function PasswordSection() {
  const { startSession } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const { busy, run, feedback } = useAction();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      if (next !== confirm) throw new Error("New passwords don't match.");
      await startSession((await api.changePassword(current, next)).access_token);
      setCurrent("");
      setNext("");
      setConfirm("");
      return "Password changed. You've been signed out on every other device.";
    });
  };
  return (
    <Section icon={<KeyRound size={17} />} title="Password" hint="At least 12 characters. Changing it signs you out everywhere else.">
      <form className="stack" onSubmit={submit}>
        <input type="password" required aria-label="Current password" placeholder="Current password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
        <div className="row">
          <input type="password" required minLength={12} aria-label="New password" placeholder="New password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
          <input type="password" required minLength={12} aria-label="Confirm new password" placeholder="Confirm new password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
        </div>
        <div>
          <button type="submit" disabled={busy}>
            Change password
          </button>
        </div>
      </form>
      {feedback}
    </Section>
  );
}

function ProjectsSection() {
  const [projects, setProjects] = useState<MyProject[] | null>(null);
  const { run, feedback } = useAction();
  useEffect(() => {
    api.myProjects().then(setProjects, () => setProjects([]));
  }, []);
  const toggle = (p: MyProject) =>
    run(async () => {
      await api.setDigest(p.id, !p.digest);
      setProjects((ps) => ps?.map((x) => (x.id === p.id ? { ...x, digest: !p.digest } : x)) ?? null);
    });
  return (
    <Section icon={<Mail size={17} />} title="Projects & weekly digests" hint="Choose which projects email you a weekly summary.">
      {projects === null ? (
        <p className="muted">Loading…</p>
      ) : projects.length === 0 ? (
        <p className="hint">You're not in any projects yet.</p>
      ) : (
        <ul className="list">
          {projects.map((p) => (
            <li key={p.id} className="list-item wrap">
              <span className="tile sm">{p.name.slice(0, 2)}</span>
              <Link to={`/projects/${p.id}`} className="grow">
                {p.name}
              </Link>
              <span className={`badge role-${p.role}`}>{p.role}</span>
              <label className="switch">
                <input type="checkbox" checked={p.digest} onChange={() => toggle(p)} />
                <span>Weekly digest</span>
              </label>
            </li>
          ))}
        </ul>
      )}
      {feedback}
    </Section>
  );
}

function SessionsSection() {
  const { logout } = useAuth();
  const { busy, run, feedback } = useAction();
  const signOutEverywhere = () => {
    if (!window.confirm("Sign out of DevLens on every device, including this one?")) return;
    run(async () => {
      await api.logoutAll();
      tokenStore.set(null);
      logout();
    });
  };
  return (
    <Section icon={<LogOut size={17} />} title="Sessions" hint="Sessions last 30 days of use. Lost a laptop? End them all at once.">
      <div>
        <button className="secondary" onClick={signOutEverywhere} disabled={busy}>
          <LogOut size={15} /> Sign out everywhere
        </button>
      </div>
      {feedback}
    </Section>
  );
}

function DeleteSection() {
  const navigate = useNavigate();
  const { logout } = useAuth();
  const [password, setPassword] = useState("");
  const [sure, setSure] = useState(false);
  const { busy, run, feedback } = useAction();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      await api.deleteAccount(password);
      logout();
      navigate("/", { replace: true });
    });
  };
  return (
    <section className="card stack danger-zone">
      <div>
        <h2 className="row" style={{ gap: "0.45rem" }}>
          <Trash2 size={17} /> Delete account
        </h2>
        <p className="hint">
          Deletes your account and any project where you're the only member. If you're the last admin of a shared
          project, make someone else an admin first.
        </p>
      </div>
      <form className="stack" onSubmit={submit}>
        <label className="switch">
          <input type="checkbox" checked={sure} onChange={(e) => setSure(e.target.checked)} />
          <span>I understand this can't be undone</span>
        </label>
        <div className="row">
          <input type="password" required aria-label="Password to confirm" placeholder="Password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
          <button type="submit" className="danger-solid" disabled={busy || !sure}>
            Delete my account
          </button>
        </div>
      </form>
      {feedback}
    </section>
  );
}

export default function ProfilePage() {
  return (
    <>
      <TopBar />
      <main className="page" style={{ maxWidth: 760 }}>
        <PageHeader title="Profile & settings" description="Your account, security and email preferences." />
        <div className="stack" style={{ gap: "1rem" }}>
          <ProfileSection />
          <ProjectsSection />
          <EmailSection />
          <PasswordSection />
          <SessionsSection />
          <DeleteSection />
        </div>
      </main>
    </>
  );
}
