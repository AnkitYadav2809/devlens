import {
  AlertOctagon,
  CheckCircle2,
  LogIn,
  FolderCode,
  GitBranch,
  HardDrive,
  ListTodo,
  Loader2,
  MessagesSquare,
  Pencil,
  Plug,
  PlugZap,
  Plus,
  RefreshCw,
  Trash2,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import {
  api,
  atLeast,
  type Connector,
  type ConnectorKind,
  type ConnectorKinds,
  type OAuthGrant,
  type Role,
} from "../api";
import { pendingSignIn, signIn, type SignInResult } from "../oauth";
import { Alert, EmptyState } from "./ui";

interface Field {
  key: string;
  label: string;
  placeholder?: string;
  hint?: string;
  secret?: boolean;
  multiline?: boolean;
  optional?: boolean;
  checkbox?: boolean;
  /** Typed as comma-separated text, stored as a list. */
  list?: boolean;
}

interface KindInfo {
  icon: LucideIcon;
  blurb: string;
  fields: Field[];
  setup: ReactNode;
}

const KINDS: Record<ConnectorKind, KindInfo> = {
  slack: {
    icon: MessagesSquare,
    blurb: "Channel messages and threads, one document per channel per day.",
    fields: [
      { key: "channels", label: "Channels", placeholder: "#incidents, #backend", list: true },
      { key: "token", label: "Bot token", placeholder: "xoxb-…", secret: true },
    ],
    setup: (
      <ol>
        <li>
          Go to <a href="https://api.slack.com/apps" target="_blank" rel="noreferrer">api.slack.com/apps</a> → Create
          New App → From scratch, and pick your workspace.
        </li>
        <li>
          OAuth &amp; Permissions → Bot Token Scopes: add <code>channels:history</code>, <code>channels:read</code>,{" "}
          <code>groups:history</code>, <code>groups:read</code>, <code>users:read</code>.
        </li>
        <li>Install to Workspace, then copy the Bot User OAuth Token (starts with xoxb-).</li>
        <li>
          In each channel, type <code>/invite @YourAppName</code>.
        </li>
      </ol>
    ),
  },
  github: {
    icon: GitBranch,
    blurb: "Issues, pull requests and comments, recent commits, and the code itself.",
    fields: [
      { key: "repo", label: "Repository", placeholder: "owner/name" },
      { key: "branch", label: "Branch", placeholder: "default branch", optional: true },
      { key: "index_code", label: "Index the code (so answers can point at files and lines)", checkbox: true },
      { key: "token", label: "Access token", placeholder: "github_pat_…", secret: true },
    ],
    setup: (
      <ol>
        <li>
          GitHub → Settings → Developer settings →{" "}
          <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noreferrer">
            Fine-grained tokens
          </a>{" "}
          → Generate new token.
        </li>
        <li>Repository access: Only select repositories → pick this repository.</li>
        <li>
          Permissions (all Read-only): <code>Contents</code>, <code>Issues</code>, <code>Pull requests</code>,{" "}
          <code>Metadata</code>.
        </li>
        <li>For an organization's repository, an org owner may need to approve the token.</li>
      </ol>
    ),
  },
  jira: {
    icon: ListTodo,
    blurb: "Issues matching a JQL query, with their descriptions and comments.",
    fields: [
      { key: "site", label: "Jira site", placeholder: "https://your-team.atlassian.net" },
      { key: "jql", label: "Which issues (JQL)", placeholder: "project = OPS", optional: true, hint: "Leave empty for every issue created in the last 90 days." },
      { key: "email", label: "Your Atlassian email", placeholder: "you@company.com", secret: true },
      { key: "token", label: "API token", secret: true },
    ],
    setup: (
      <ol>
        <li>
          Open{" "}
          <a href="https://id.atlassian.com/manage-profile/security/api-tokens" target="_blank" rel="noreferrer">
            id.atlassian.com → Security → API tokens
          </a>{" "}
          → Create API token.
        </li>
        <li>Use the email of the same Atlassian account. DevLens only reads; it sees what that account can see.</li>
      </ol>
    ),
  },
  sentry: {
    icon: AlertOctagon,
    blurb: "Unresolved errors from the last 14 days, with the stack trace of the latest event.",
    fields: [
      { key: "org", label: "Organization slug", placeholder: "my-company" },
      { key: "projects", label: "Project slugs", placeholder: "backend, web", list: true },
      { key: "base_url", label: "Sentry URL", placeholder: "https://sentry.io", optional: true, hint: "Only for EU (https://de.sentry.io) or self-hosted Sentry." },
      { key: "token", label: "Auth token", placeholder: "sntrys_…", secret: true },
    ],
    setup: (
      <ol>
        <li>
          Sentry → Settings → <strong>Auth Tokens</strong> (or Developer Settings → Custom Integrations → Internal
          Integration).
        </li>
        <li>
          Give it the <code>project:read</code> and <code>event:read</code> scopes.
        </li>
        <li>The slugs are in your Sentry URLs: sentry.io/organizations/<em>org</em>/projects/<em>project</em>/.</li>
      </ol>
    ),
  },
  gdrive: {
    icon: HardDrive,
    blurb: "Google Docs, Sheets, Slides and text files in one shared folder.",
    fields: [
      { key: "folder", label: "Folder link", placeholder: "https://drive.google.com/drive/folders/…" },
      { key: "service_account_json", label: "Service account key (JSON)", secret: true, multiline: true, placeholder: '{"type": "service_account", …}' },
    ],
    setup: (
      <ol>
        <li>
          In <a href="https://console.cloud.google.com/" target="_blank" rel="noreferrer">Google Cloud Console</a>,
          create a project (no billing needed) and enable the <strong>Google Drive API</strong>.
        </li>
        <li>IAM &amp; Admin → Service accounts → Create. Then Keys → Add key → JSON, and paste the file here.</li>
        <li>
          In Drive, share the folder with the service account's email (…@….iam.gserviceaccount.com) as a{" "}
          <strong>Viewer</strong>.
        </li>
      </ol>
    ),
  },
  code: {
    icon: FolderCode,
    blurb: "A code folder on the DevLens server, read in place. Nothing leaves the machine.",
    fields: [{ key: "path", label: "Folder path", placeholder: "/home/you/projects/my-app" }],
    setup: (
      <ol>
        <li>Clone or keep the repository on the machine running DevLens.</li>
        <li>
          Only folders under <code>CODE_ROOTS</code> in the backend's .env can be read. In a git repository, files in
          .gitignore are skipped; so are secrets files like .env.
        </li>
      </ol>
    ),
  },
};

const STATUS: Record<Connector["status"], { label: string; cls: string }> = {
  idle: { label: "Not synced", cls: "" },
  queued: { label: "Queued", cls: "warn" },
  syncing: { label: "Syncing", cls: "warn" },
  ok: { label: "Synced", cls: "ok" },
  error: { label: "Error", cls: "status-error" },
};

function ago(iso: string | null): string {
  if (!iso) return "never";
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  return new Date(iso).toLocaleDateString();
}

function configText(value: unknown): string {
  return Array.isArray(value) ? value.join(", ") : typeof value === "string" ? value : "";
}

/** Jira's site is picked after signing in, so its URL field is only for tokens. */
const TOKEN_ONLY_FIELDS = new Set(["site"]);

function OptionPicker({
  grant,
  value,
  onChange,
}: {
  grant: OAuthGrant;
  value: string;
  onChange: (value: string, config?: Record<string, string>) => void;
}) {
  if (grant.multiple) {
    const chosen = new Set(value.split(",").map((v) => v.trim()).filter(Boolean));
    const toggle = (v: string) => {
      const next = new Set(chosen);
      if (next.has(v)) next.delete(v);
      else next.add(v);
      onChange([...next].join(", "));
    };
    return (
      <fieldset className="option-list">
        <legend>Channels to sync</legend>
        {grant.options.length === 0 && <p className="hint">No channels found.</p>}
        {grant.options.map((o) => (
          <label key={o.value} className="switch">
            <input type="checkbox" checked={chosen.has(o.value)} onChange={() => toggle(o.value)} />
            <span>{o.label}</span>
          </label>
        ))}
      </fieldset>
    );
  }
  const label = { repo: "Repository", cloud_id: "Jira site", folder: "Folder" }[grant.field] ?? "Choose";
  return (
    <label>
      {label}
      <select
        required
        value={value}
        onChange={(e) => onChange(e.target.value, grant.options.find((o) => o.value === e.target.value)?.config)}
      >
        <option value="" disabled>
          {grant.options.length ? "Choose…" : "Nothing available"}
        </option>
        {grant.options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function ConnectorForm({
  projectId,
  kinds,
  existing,
  returned,
  onSaved,
  onCancel,
}: {
  projectId: string;
  kinds: ConnectorKinds;
  existing?: Connector;
  /** Back from a provider's sign-in page. */
  returned?: SignInResult;
  onSaved: (c: Connector) => void;
  onCancel: () => void;
}) {
  const [kind, setKind] = useState<ConnectorKind | null>(existing?.kind ?? returned?.kind ?? null);
  const [name, setName] = useState(existing?.name ?? returned?.name ?? "");
  const [values, setValues] = useState<Record<string, string | boolean>>(() => {
    const v: Record<string, string | boolean> = { index_code: true };
    for (const [k, val] of Object.entries(existing?.config ?? {})) v[k] = typeof val === "boolean" ? val : configText(val);
    return v;
  });
  // Extra settings that come with a picked option (a Jira site's URL).
  const [extra, setExtra] = useState<Record<string, string>>({});
  const [autoSync, setAutoSync] = useState(existing?.auto_sync ?? true);
  const [mode, setMode] = useState<"oauth" | "token">(existing?.auth === "token" ? "token" : "oauth");
  const grantId = returned?.grant;
  const [grant, setGrant] = useState<OAuthGrant | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(returned?.error ?? null);

  useEffect(() => {
    if (grantId) api.oauthGrant(projectId, grantId).then(setGrant, (e) => setError(e.message));
  }, [projectId, grantId]);

  if (!kind)
    return (
      <div className="card stack">
        <h2>Connect a source</h2>
        <p className="hint">
          Everything synced passes the Privacy Gateway before it's stored. There's no review step, so pick channels and
          folders you're happy for this project to search.
        </p>
        <div className="kind-grid">
          {(Object.keys(KINDS) as ConnectorKind[]).map((k) => {
            const Icon = KINDS[k].icon;
            const disabled = k === "code" && kinds.code_roots.length === 0;
            return (
              <button
                key={k}
                type="button"
                className="kind-tile"
                disabled={disabled}
                onClick={() => {
                  setKind(k);
                  setName(kinds.kinds[k].label);
                }}
              >
                <Icon size={20} />
                <strong>{kinds.kinds[k].label}</strong>
                <span className="hint">
                  {disabled ? "Turned off: set CODE_ROOTS in the backend .env." : KINDS[k].blurb}
                  {kinds.oauth[k] && " Sign in to connect."}
                </span>
              </button>
            );
          })}
        </div>
        <div>
          <button type="button" className="secondary" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </div>
    );

  const info = KINDS[kind];
  const label = kinds.kinds[kind].label;
  const oauth = Boolean(kinds.oauth[kind]) && mode === "oauth";
  // With sign-in, fields appear once there's an account to configure.
  const signedIn = Boolean(grant) || existing?.auth === "oauth";
  const showFields = !oauth || signedIn;

  const startSignIn = async () => {
    setBusy(true);
    setError(null);
    try {
      await signIn({ projectId, kind, name: name || label, connectorId: existing?.id });
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  const installGitHubApp = () => {
    pendingSignIn.set({ projectId, kind, name: name || label, connectorId: existing?.id });
    window.location.assign(grant!.install_url!);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const config: Record<string, unknown> = {};
    const secret: Record<string, string> = {};
    for (const f of info.fields) {
      const v = values[f.key];
      if (f.secret) {
        if (!oauth && typeof v === "string" && v.trim()) secret[f.key] = v;
      } else if (oauth && TOKEN_ONLY_FIELDS.has(f.key)) continue;
      else if (f.checkbox) config[f.key] = Boolean(v);
      else if (typeof v === "string" && v.trim()) config[f.key] = f.list ? v.split(",").map((x) => x.trim()).filter(Boolean) : v.trim();
    }
    if (grant) {
      const v = String(values[grant.field] ?? "");
      config[grant.field] = grant.multiple ? v.split(",").map((x) => x.trim()).filter(Boolean) : v;
    }
    if (oauth) Object.assign(config, extra);
    const grant_id = oauth && grantId ? grantId : undefined;
    try {
      onSaved(
        existing
          ? await api.updateConnector(projectId, existing.id, { name, config, secret, auto_sync: autoSync, grant_id })
          : await api.createConnector(projectId, { kind, name, config, secret, auto_sync: autoSync, grant_id }),
      );
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  const Icon = info.icon;
  return (
    <form className="card stack" onSubmit={submit}>
      <h2 className="row" style={{ gap: "0.45rem" }}>
        <Icon size={18} /> {existing ? `Edit ${existing.name}` : `Connect ${label}`}
      </h2>
      {!oauth && (
        <details className="setup" open={!existing}>
          <summary>How to set it up (free on every plan)</summary>
          {info.setup}
          {kind === "code" && kinds.code_roots.length > 0 && (
            <p className="hint">Allowed folders on this server: {kinds.code_roots.join(", ")}</p>
          )}
        </details>
      )}

      {oauth && !signedIn && (
        <div className="signin-box stack">
          <button type="button" className="signin" onClick={startSignIn} disabled={busy || Boolean(grantId)}>
            {busy || grantId ? <Loader2 size={16} className="spin" /> : <LogIn size={16} />} Connect with {label}
          </button>
          <p className="hint">
            You'll sign in on {label}'s own page and approve read-only access. DevLens never sees your password, and you
            can revoke access there at any time.
          </p>
        </div>
      )}
      {oauth && grant && (
        <div className="success" role="status">
          <CheckCircle2 size={16} />
          <div>
            Signed in to {label} as <strong>{grant.account}</strong>.{" "}
            <button type="button" className="link" onClick={startSignIn} disabled={busy}>
              Use a different account
            </button>
          </div>
        </div>
      )}
      {oauth && existing?.auth === "oauth" && !grant && (
        <p className="hint row wrap">
          <CheckCircle2 size={14} /> Connected by signing in to {label}.
          <button type="button" className="link" onClick={startSignIn} disabled={busy}>
            Reconnect
          </button>
        </p>
      )}

      {showFields && (
        <>
          <label>
            Name
            <input required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          {grant && kind === "github" && grant.options.length === 0 ? (
            <Alert kind="notice">
              The DevLens app isn't installed on any of your GitHub repositories yet.{" "}
              <button type="button" className="link" onClick={installGitHubApp}>
                Install it on GitHub
              </button>{" "}
              and choose the repositories; you'll come straight back here.
            </Alert>
          ) : (
            grant && (
              <>
                <OptionPicker
                  grant={grant}
                  value={String(values[grant.field] ?? "")}
                  onChange={(v, config) => {
                    setValues({ ...values, [grant.field]: v });
                    if (config) setExtra(config);
                  }}
                />
                {kind === "github" && (
                  <p className="hint">
                    Repository missing?{" "}
                    <button type="button" className="link" onClick={installGitHubApp}>
                      Give the app access to more repositories
                    </button>
                  </p>
                )}
              </>
            )
          )}
          {info.fields.map((f) => {
            if (oauth && (f.secret || TOKEN_ONLY_FIELDS.has(f.key) || f.key === grant?.field)) return null;
            return f.checkbox ? (
              <label key={f.key} className="switch">
                <input
                  type="checkbox"
                  checked={Boolean(values[f.key])}
                  onChange={(e) => setValues({ ...values, [f.key]: e.target.checked })}
                />
                <span>{f.label}</span>
              </label>
            ) : (
              <label key={f.key}>
                <span>
                  {f.label}
                  {f.optional && <span className="muted"> (optional)</span>}
                </span>
                {f.multiline ? (
                  <textarea
                    rows={5}
                    required={!f.optional && !(f.secret && existing)}
                    placeholder={f.secret && existing ? "Saved. Paste a new key to replace it." : f.placeholder}
                    value={(values[f.key] as string) ?? ""}
                    onChange={(e) => setValues({ ...values, [f.key]: e.target.value })}
                  />
                ) : (
                  <input
                    type={f.secret && f.key !== "email" ? "password" : "text"}
                    autoComplete="off"
                    required={!f.optional && !(f.secret && existing)}
                    placeholder={f.secret && existing ? "Saved. Enter a new one to replace it." : f.placeholder}
                    value={(values[f.key] as string) ?? ""}
                    onChange={(e) => setValues({ ...values, [f.key]: e.target.value })}
                  />
                )}
                {f.hint && <span className="hint">{f.hint}</span>}
              </label>
            );
          })}
          <label className="switch">
            <input type="checkbox" checked={autoSync} onChange={(e) => setAutoSync(e.target.checked)} />
            <span>Sync automatically every {kinds.sync_minutes} minutes</span>
          </label>
        </>
      )}

      {error && <Alert kind="error">{error}</Alert>}
      <div className="row wrap">
        {showFields && (
          <button type="submit" disabled={busy}>
            {busy ? <Loader2 size={16} className="spin" /> : <PlugZap size={16} />}
            {busy ? "Checking the connection…" : existing ? "Save" : "Connect and sync"}
          </button>
        )}
        <button
          type="button"
          className="secondary"
          onClick={existing || returned ? onCancel : () => setKind(null)}
          disabled={busy}
        >
          {existing || returned ? "Cancel" : "Back"}
        </button>
        {kinds.oauth[kind] && (
          <button
            type="button"
            className="link"
            onClick={() => {
              setMode(mode === "oauth" ? "token" : "oauth");
              setError(null);
            }}
          >
            {mode === "oauth" ? "Use a token instead" : `Sign in with ${label} instead`}
          </button>
        )}
      </div>
    </form>
  );
}

function ConnectorCard({
  connector: c,
  projectId,
  role,
  onChange,
  onEdit,
}: {
  connector: Connector;
  projectId: string;
  role: Role;
  onChange: (c: Connector | null) => void;
  onEdit: () => void;
}) {
  const [message, setMessage] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const info = KINDS[c.kind];
  const Icon = info.icon;
  const status = STATUS[c.status];
  const running = c.status === "queued" || c.status === "syncing";
  const admin = role === "admin";

  const act = async (action: () => Promise<void>) => {
    setBusy(true);
    setMessage(null);
    try {
      await action();
    } catch (err) {
      setMessage({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const target = configText(c.config.repo ?? c.config.channels ?? c.config.site ?? c.config.projects ?? c.config.path ?? c.config.folder);

  return (
    <article className="card stack connector">
      <div className="row wrap">
        <span className="tile sm">
          <Icon size={16} />
        </span>
        <div className="grow">
          <strong>{c.name}</strong>
          <div className="hint">{target}</div>
        </div>
        <span className={`badge ${status.cls}`}>
          {running && <Loader2 size={12} className="spin" />} {status.label}
        </span>
      </div>
      <div className="hint">
        {c.documents.toLocaleString()} document{c.documents === 1 ? "" : "s"} · last synced {ago(c.last_synced_at)}
        {c.auth === "oauth" ? " · signed in" : c.auth === "token" ? " · token" : ""}
        {c.auto_sync ? " · syncs automatically" : " · manual sync only"}
        {c.progress && <> · {c.progress}</>}
      </div>
      {c.last_error && <Alert kind="error">{c.last_error}</Alert>}
      {message && <Alert kind={message.kind}>{message.text}</Alert>}
      <div className="row wrap">
        {atLeast(role, "member") && (
          <button
            className="secondary"
            disabled={busy || running}
            onClick={() => act(async () => onChange(await api.syncConnector(projectId, c.id)))}
          >
            <RefreshCw size={15} /> Sync now
          </button>
        )}
        {admin && (
          <>
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                act(async () => setMessage({ kind: "success", text: (await api.testConnector(projectId, c.id)).message }))
              }
            >
              <Plug size={15} /> Test
            </button>
            <button className="secondary" disabled={busy} onClick={onEdit}>
              <Pencil size={15} /> Edit
            </button>
            <button
              className="secondary danger"
              disabled={busy}
              onClick={() => {
                if (!window.confirm(`Remove ${c.name} and the ${c.documents} documents it synced?`)) return;
                act(async () => {
                  await api.deleteConnector(projectId, c.id);
                  onChange(null);
                });
              }}
            >
              <Trash2 size={15} /> Remove
            </button>
          </>
        )}
      </div>
    </article>
  );
}

export default function ConnectorsPanel({ projectId, role }: { projectId: string; role: Role }) {
  const [connectors, setConnectors] = useState<Connector[] | null>(null);
  const [kinds, setKinds] = useState<ConnectorKinds | null>(null);
  const [editing, setEditing] = useState<Connector | "new" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const location = useLocation();
  const navigate = useNavigate();
  // Back from a provider's sign-in page (see OAuthReturnPage): reopen the form it came from.
  const [returned, setReturned] = useState<SignInResult | undefined>(
    () => (location.state as { signIn?: SignInResult } | null)?.signIn,
  );

  useEffect(() => {
    if (!returned) return;
    // Forget it in history, so a reload doesn't reuse a spent sign-in.
    navigate(location.pathname, { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!returned || connectors === null || editing) return;
    setEditing(connectors.find((c) => c.id === returned.connectorId) ?? "new");
  }, [returned, connectors, editing]);

  const load = useCallback(
    () => api.connectors(projectId).then(setConnectors, (e) => setError(e.message)),
    [projectId],
  );

  useEffect(() => {
    load();
    api.connectorKinds(projectId).then(setKinds, (e) => setError(e.message));
  }, [projectId, load]);

  // Follow syncs while they run.
  const running = connectors?.some((c) => c.status === "queued" || c.status === "syncing");
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(load, 3000);
    return () => window.clearInterval(timer);
  }, [running, load]);

  const replace = (id: string, c: Connector | null) =>
    setConnectors((cs) => (c ? cs?.map((x) => (x.id === id ? c : x)) : cs?.filter((x) => x.id !== id)) ?? null);

  if (error) return <Alert kind="error">{error}</Alert>;
  if (connectors === null || kinds === null) return <p className="muted">Loading…</p>;

  const admin = role === "admin";
  return (
    <div className="stack">
      {editing && (
        <ConnectorForm
          projectId={projectId}
          kinds={kinds}
          existing={editing === "new" ? undefined : editing}
          returned={returned}
          onCancel={() => {
            setEditing(null);
            setReturned(undefined);
          }}
          onSaved={(c) => {
            setConnectors((cs) => (cs?.some((x) => x.id === c.id) ? cs.map((x) => (x.id === c.id ? c : x)) : [...(cs ?? []), c]));
            setEditing(null);
            setReturned(undefined);
          }}
        />
      )}
      {!editing && admin && (
        <div>
          <button
            onClick={() => {
              setReturned(undefined);
              setEditing("new");
            }}
          >
            <Plus size={16} /> Connect a source
          </button>
        </div>
      )}
      {connectors.length === 0 && !editing ? (
        <EmptyState icon={Plug} title="No sources connected">
          <p>
            Connect Slack, GitHub, Jira, Sentry, Google Drive or a code folder, and DevLens keeps this project's knowledge
            up to date by itself.
            {!admin && " Ask a project admin to add one."}
          </p>
        </EmptyState>
      ) : (
        connectors.map((c) => (
          <ConnectorCard
            key={c.id}
            connector={c}
            projectId={projectId}
            role={role}
            onChange={(next) => replace(c.id, next)}
            onEdit={() => {
              setReturned(undefined);
              setEditing(c);
            }}
          />
        ))
      )}
      <p className="hint">
        Synced items show up in <Link to="../knowledge">Knowledge</Link> with a link back to where they came from.
        Tokens are stored encrypted and never shown again.
      </p>
    </div>
  );
}
