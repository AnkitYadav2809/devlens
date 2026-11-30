import {
  CheckCircle2,
  Clock,
  ExternalLink,
  FileText,
  KeyRound,
  Loader2,
  LogIn,
  Pencil,
  Rocket,
  Plug,
  PlugZap,
  Plus,
  RefreshCw,
  ShieldCheck,
  Check,
  Trash2,
  Unplug,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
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
import { openSignIn, SignInCancelled, type SignInHandle, type SignInResult } from "../oauth";
import { RepoCi, useCi } from "./CiStatus";
import { Dialog, DialogHeader } from "./Dialog";
import FolderPicker from "./FolderPicker";
import SourceLogo, { LogoPlate } from "./SourceLogo";
import { Alert } from "./ui";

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
  /** A folder on the server, picked by browsing. */
  browse?: boolean;
}

interface KindInfo {
  blurb: string;
  fields: Field[];
  setup: ReactNode;
}

const KINDS: Record<ConnectorKind, KindInfo> = {
  slack: {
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
          <code>channels:join</code>, <code>groups:history</code>, <code>groups:read</code>, <code>users:read</code>.
        </li>
        <li>Install to Workspace, then copy the Bot User OAuth Token (starts with xoxb-).</li>
        <li>
          DevLens joins the public channels you list by itself. For private channels, type{" "}
          <code>/invite @YourAppName</code> in each.
        </li>
      </ol>
    ),
  },
  github: {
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
          <code>Metadata</code>, and for the CI/CD view <code>Actions</code> and <code>Deployments</code>.
        </li>
        <li>For an organization's repository, an org owner may need to approve the token.</li>
      </ol>
    ),
  },
  jira: {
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
  gdrive: {
    blurb: "Google Docs, Sheets and Slides, PDFs, Word, Excel and PowerPoint files, and text files in one shared folder.",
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
    blurb: "A code folder on the DevLens server, read in place. Nothing leaves the machine.",
    fields: [{ key: "path", label: "Folder", browse: true }],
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

/** The CI/CD view for one GitHub connector. */
function CiDialog({ projectId, connector, onClose }: { projectId: string; connector: Connector; onClose: () => void }) {
  const { data, error, loading, reload } = useCi(projectId);
  const status = data?.find((s) => s.connector_id === connector.id);
  return (
    <Dialog label={`CI/CD for ${connector.name}`} onClose={onClose}>
      <DialogHeader
        title="CI/CD"
        subtitle={`${String(connector.config.repo ?? connector.name)} · GitHub Actions runs and deployments`}
        kind="github"
        onClose={onClose}
      />
      {error && <Alert kind="error">{error}</Alert>}
      {!data && !error && (
        <p className="muted row">
          <Loader2 size={15} className="spin" /> Loading…
        </p>
      )}
      {data && !status && <Alert kind="notice">This connector isn't connected to GitHub right now.</Alert>}
      {status && <RepoCi status={status} projectId={projectId} />}
      <div className="dialog-footer">
        <span className="hint">Read-only. Synced runs and deploys also become knowledge, so Debug can cite them.</span>
        <button type="button" className="secondary" onClick={reload} disabled={loading}>
          <RefreshCw size={15} className={loading ? "spin" : undefined} /> Refresh
        </button>
      </div>
    </Dialog>
  );
}

function ConnectorForm({
  projectId,
  kinds,
  existing,
  returned,
  initialKind,
  onSaved,
  onCancel,
}: {
  projectId: string;
  kinds: ConnectorKinds;
  existing?: Connector;
  /** Picked from the gallery: skip the "which source" step. */
  initialKind?: ConnectorKind;
  /** Back from a provider's sign-in page. */
  returned?: SignInResult;
  onSaved: (c: Connector) => void;
  onCancel: () => void;
}) {
  const [kind, setKind] = useState<ConnectorKind | null>(existing?.kind ?? returned?.kind ?? initialKind ?? null);
  const [name, setName] = useState(existing?.name ?? returned?.name ?? (initialKind ? kinds.kinds[initialKind].label : ""));
  const [values, setValues] = useState<Record<string, string | boolean>>(() => {
    const v: Record<string, string | boolean> = { index_code: true };
    for (const [k, val] of Object.entries(existing?.config ?? {})) v[k] = typeof val === "boolean" ? val : configText(val);
    return v;
  });
  // Extra settings that come with a picked option (a Jira site's URL).
  const [extra, setExtra] = useState<Record<string, string>>({});
  // Reconnecting turns syncing back on; Disconnect had switched it off.
  const [autoSync, setAutoSync] = useState(
    existing && !(existing.auth === "none" && existing.kind !== "code") ? existing.auto_sync : true,
  );
  const [mode, setMode] = useState<"oauth" | "token">(existing?.auth === "token" ? "token" : "oauth");
  const [grantId, setGrantId] = useState<string | undefined>(returned?.grant);
  const [grant, setGrant] = useState<OAuthGrant | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(returned?.error ?? null);
  // The provider's sign-in popup, while it's open.
  const [waiting, setWaiting] = useState<SignInHandle | null>(null);
  const waitingRef = useRef<SignInHandle | null>(null);
  waitingRef.current = waiting;
  useEffect(() => () => waitingRef.current?.cancel(), []);
  const disconnected = existing?.auth === "none" && existing.kind !== "code";
  // The name the folder picker last filled in, so picking again can update it.
  const lastAutoName = useRef<string | null>(null);

  useEffect(() => {
    setGrant(null);
    if (grantId) api.oauthGrant(projectId, grantId).then(setGrant, (e) => setError(e.message));
  }, [projectId, grantId]);

  if (!kind)
    return (
      <Dialog label="Connect a source" onClose={onCancel}>
        <DialogHeader
          title="Connect a source"
          subtitle="Everything synced passes the Privacy Gateway before it's stored. There's no review step, so pick channels and folders you're happy for this project to search."
          onClose={onCancel}
        />
        <div className="kind-grid">
          {(Object.keys(KINDS) as ConnectorKind[]).map((k) => {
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
                <span className="kind-tile-head">
                  <LogoPlate kind={k} />
                  {kinds.oauth[k] && (
                    <span className="kind-chip">
                      <LogIn size={12} /> Sign in
                    </span>
                  )}
                  {k === "code" && !disabled && <span className="kind-chip">Local</span>}
                </span>
                <strong>{kinds.kinds[k].label}</strong>
                <span className="hint">
                  {disabled ? "Turned off: set CODE_ROOTS in the backend .env." : KINDS[k].blurb}
                </span>
              </button>
            );
          })}
        </div>
      </Dialog>
    );

  const info = KINDS[kind];
  const label = kinds.kinds[kind].label;
  const oauth = Boolean(kinds.oauth[kind]) && mode === "oauth";
  // With sign-in, fields appear once there's an account to configure.
  const signedIn = Boolean(grant) || existing?.auth === "oauth";
  const showFields = !oauth || signedIn;

  /** Opens the provider's page in a popup; the form stays here and fills in when it reports back. */
  const startSignIn = (url?: string) => {
    setError(null);
    waiting?.cancel();
    const handle = openSignIn(
      { projectId, kind, name: name || label, connectorId: existing?.id },
      url ? async () => url : async () => (await api.oauthStart(projectId, kind)).url,
    );
    setWaiting(handle);
    handle.result
      .then(
        (r) => {
          if (r.error) setError(r.error);
          else if (r.grant) setGrantId(r.grant);
        },
        (err: Error) => {
          if (!(err instanceof SignInCancelled)) setError(err.message);
        },
      )
      .finally(() => setWaiting((w) => (w === handle ? null : w)));
  };

  // Installing the GitHub App happens in the popup too; GitHub then signs in again by itself.
  const installGitHubApp = () => startSignIn(grant!.install_url!);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const unpicked = info.fields.find((f) => f.browse && !f.optional && !String(values[f.key] ?? "").trim());
    if (unpicked) {
      setError("Choose a folder first.");
      return;
    }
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

  const title = disconnected ? `Reconnect ${existing!.name}` : existing ? `Edit ${existing.name}` : `Connect ${label}`;
  const subtitle = existing
    ? `${label} · ${existing.auth === "oauth" ? "connected by signing in" : existing.auth === "token" ? "connected with a token" : "not connected"}`
    : info.blurb;
  return (
    <Dialog label={title} onClose={busy ? () => {} : onCancel}>
      <form className="connector-form" onSubmit={submit}>
        <DialogHeader title={title} subtitle={subtitle} kind={kind} onClose={onCancel} disabled={busy} />

        {!oauth && (
          <details className="setup" open={!existing || disconnected}>
            <summary>How to set it up (free on every plan)</summary>
            {info.setup}
            {kind === "code" && kinds.code_roots.length > 0 && (
              <p className="hint">Allowed folders on this server: {kinds.code_roots.join(", ")}</p>
            )}
          </details>
        )}

        {oauth && !signedIn && (
          <div className="signin-box">
            {waiting ? (
              <>
                <Loader2 size={22} className="spin signin-spinner" />
                <div>
                  <strong>Waiting for {label}…</strong>
                  <p className="hint">Finish signing in in the popup window. This form fills in by itself.</p>
                </div>
                <div className="row wrap signin-actions">
                  <button type="button" className="secondary sm" onClick={waiting.focus}>
                    <ExternalLink size={14} /> Show the window
                  </button>
                  <button type="button" className="ghost sm" onClick={waiting.cancel}>
                    Cancel
                  </button>
                </div>
              </>
            ) : (
              <>
                <div>
                  <strong>Sign in with {label}</strong>
                  <p className="hint">
                    A {label} window opens where you approve read-only access. DevLens never sees your password, and you
                    can disconnect at any time.
                  </p>
                </div>
                <button type="button" className="signin" onClick={() => startSignIn()} disabled={busy || Boolean(grantId)}>
                  {grantId ? <Loader2 size={16} className="spin" /> : <LogIn size={16} />}
                  {grantId ? "Loading your account…" : `Connect with ${label}`}
                </button>
              </>
            )}
            <ul className="signin-points">
              <li>
                <ShieldCheck size={14} /> Read-only
              </li>
              <li>
                <KeyRound size={14} /> Stored encrypted
              </li>
              <li>
                <Unplug size={14} /> Disconnect any time
              </li>
            </ul>
          </div>
        )}
        {oauth && grant && (
          <div className="success" role="status">
            <CheckCircle2 size={16} />
            <div>
              Signed in to {label} as <strong>{grant.account}</strong>.{" "}
              <button type="button" className="link" onClick={() => startSignIn()} disabled={busy || Boolean(waiting)}>
                Use a different account
              </button>
            </div>
          </div>
        )}
        {oauth && existing?.auth === "oauth" && !grant && (
          <div className="success" role="status">
            <CheckCircle2 size={16} />
            <div>
              Connected by signing in to {label}.{" "}
              <button type="button" className="link" onClick={() => startSignIn()} disabled={busy || Boolean(waiting)}>
                {waiting ? "Waiting for the popup…" : "Sign in again"}
              </button>
            </div>
          </div>
        )}

        {showFields && (
          <div className="form-fields">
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
                and choose the repositories; this form fills in when you're done.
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
              if (f.browse)
                return (
                  <div key={f.key} className="field">
                    <span className="field-label">{f.label}</span>
                    <FolderPicker
                      projectId={projectId}
                      roots={kinds.code_roots}
                      value={String(values[f.key] ?? "")}
                      onChange={(path) => {
                        setValues((v) => ({ ...v, [f.key]: path }));
                        setError(null);
                        // Name it after the folder, unless the admin already named it.
                        const base = path.split("/").filter(Boolean).pop();
                        if (base && (!name || name === label || name === lastAutoName.current)) {
                          lastAutoName.current = base;
                          setName(base);
                        }
                      }}
                    />
                  </div>
                );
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
                      required={!f.optional && !(f.secret && existing && !disconnected)}
                      placeholder={f.secret && existing && !disconnected ? "Saved. Paste a new key to replace it." : f.placeholder}
                      value={(values[f.key] as string) ?? ""}
                      onChange={(e) => setValues({ ...values, [f.key]: e.target.value })}
                    />
                  ) : (
                    <input
                      type={f.secret && f.key !== "email" ? "password" : "text"}
                      autoComplete="off"
                      required={!f.optional && !(f.secret && existing && !disconnected)}
                      placeholder={f.secret && existing && !disconnected ? "Saved. Enter a new one to replace it." : f.placeholder}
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
          </div>
        )}

        {error && <Alert kind="error">{error}</Alert>}
        <div className="dialog-footer">
          {kinds.oauth[kind] ? (
            <button
              type="button"
              className="link subtle"
              onClick={() => {
                setMode(mode === "oauth" ? "token" : "oauth");
                setError(null);
              }}
            >
              {mode === "oauth" ? (
                <>
                  <KeyRound size={14} /> Use a token instead
                </>
              ) : (
                <>
                  <LogIn size={14} /> Sign in with {label} instead
                </>
              )}
            </button>
          ) : (
            <span />
          )}
          <div className="row">
            <button
              type="button"
              className="secondary"
              onClick={existing || returned ? onCancel : () => setKind(null)}
              disabled={busy}
            >
              {existing || returned ? "Cancel" : "Back"}
            </button>
            {showFields && (
              <button type="submit" disabled={busy}>
                {busy ? <Loader2 size={16} className="spin" /> : <PlugZap size={16} />}
                {busy ? "Checking…" : disconnected ? "Reconnect and sync" : existing ? "Save" : "Connect and sync"}
              </button>
            )}
          </div>
        </div>
      </form>
    </Dialog>
  );
}

function ConnectorCard({
  connector: c,
  projectId,
  role,
  onChange,
  onEdit,
  syncMinutes,
}: {
  connector: Connector;
  projectId: string;
  role: Role;
  onChange: (c: Connector | null) => void;
  onEdit: () => void;
  syncMinutes: number;
}) {
  const [message, setMessage] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [showCi, setShowCi] = useState(false);
  const status = STATUS[c.status];
  const running = c.status === "queued" || c.status === "syncing";
  const admin = role === "admin";
  const disconnected = c.auth === "none" && c.kind !== "code";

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

  const disconnect = () => {
    if (
      !window.confirm(
        `Disconnect ${c.name}? DevLens deletes its saved sign-in and stops syncing. ` +
          `The ${c.documents} documents already synced stay searchable (Remove deletes them).`,
      )
    )
      return;
    act(async () => {
      const { connector, message } = await api.disconnectConnector(projectId, c.id);
      onChange(connector);
      setMessage({ kind: "success", text: message });
    });
  };

  const remove = () => {
    if (!window.confirm(`Remove ${c.name} and the ${c.documents} documents it synced?`)) return;
    act(async () => {
      await api.deleteConnector(projectId, c.id);
      onChange(null);
    });
  };

  return (
    <article className={`card connector src-${c.kind}${disconnected ? " is-disconnected" : ""}`}>
      <header className="connector-head">
        <LogoPlate kind={c.kind} />
        <div className="connector-title">
          <strong>{c.name}</strong>
          {target && <span className="hint">{target}</span>}
        </div>
        {disconnected ? (
          <span className="badge">
            <Unplug size={12} /> Disconnected
          </span>
        ) : (
          <span className={`badge ${status.cls}`}>
            {running && <Loader2 size={12} className="spin" />} {status.label}
          </span>
        )}
      </header>

      <ul className="connector-meta">
        <li>
          <FileText size={13} /> {c.documents.toLocaleString()} document{c.documents === 1 ? "" : "s"}
        </li>
        <li title={c.auto_sync ? `Syncs every ${syncMinutes} minutes` : "Syncs only when you press Sync now"}>
          <Clock size={13} />
          {disconnected
            ? "No longer syncing"
            : `Synced ${ago(c.last_synced_at)}${c.auto_sync ? "" : " · manual"}`}
        </li>
        {c.auth !== "none" && (
          <li>
            {c.auth === "oauth" ? <LogIn size={13} /> : <KeyRound size={13} />} {c.auth === "oauth" ? "Signed in" : "Token"}
          </li>
        )}
        {c.kind === "github" && !disconnected && (
          <li className="meta-action">
            <button type="button" onClick={() => setShowCi(true)}>
              <Rocket size={13} /> CI/CD
            </button>
          </li>
        )}
      </ul>
      {c.progress && <p className="hint">{c.progress}</p>}
      {c.last_error && <Alert kind="error">{c.last_error}</Alert>}
      {message && <Alert kind={message.kind}>{message.text}</Alert>}

      {(atLeast(role, "member") || admin) && (
        <footer className="connector-actions">
          <div className="row wrap">
            {admin && disconnected && (
              <button className="sm" disabled={busy} onClick={onEdit}>
                <PlugZap size={14} /> Reconnect
              </button>
            )}
            {atLeast(role, "member") && !disconnected && (
              <button className="secondary sm" disabled={busy || running} onClick={() => act(async () => onChange(await api.syncConnector(projectId, c.id)))}>
                <RefreshCw size={14} /> Sync now
              </button>
            )}
            {admin && !disconnected && (
              <>
                <button
                  className="ghost sm"
                  disabled={busy}
                  onClick={() =>
                    act(async () => setMessage({ kind: "success", text: (await api.testConnector(projectId, c.id)).message }))
                  }
                >
                  <Plug size={14} /> Test
                </button>
                <button className="ghost sm" disabled={busy} onClick={onEdit}>
                  <Pencil size={14} /> Edit
                </button>
              </>
            )}
          </div>
          {admin && (
            <div className="row">
              {!disconnected && c.kind !== "code" && (
                <button
                  className="icon-btn"
                  aria-label={`Disconnect ${c.name}`}
                  disabled={busy || c.status === "syncing"}
                  title={c.status === "syncing" ? "Wait for the sync to finish" : "Disconnect: stop syncing and delete the saved sign-in"}
                  onClick={disconnect}
                >
                  <Unplug size={16} />
                </button>
              )}
              <button
                className="icon-btn danger"
                aria-label={`Remove ${c.name}`}
                disabled={busy}
                title="Remove: delete this source and everything it synced"
                onClick={remove}
              >
                <Trash2 size={16} />
              </button>
            </div>
          )}
        </footer>
      )}
      {showCi && <CiDialog projectId={projectId} connector={c} onClose={() => setShowCi(false)} />}
    </article>
  );
}

export default function ConnectorsPanel({ projectId, role }: { projectId: string; role: Role }) {
  const [connectors, setConnectors] = useState<Connector[] | null>(null);
  const [kinds, setKinds] = useState<ConnectorKinds | null>(null);
  const [editing, setEditing] = useState<Connector | "new" | null>(null);
  const [newKind, setNewKind] = useState<ConnectorKind | undefined>(undefined);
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
          initialKind={editing === "new" ? newKind : undefined}
          onCancel={() => {
            setEditing(null);
            setNewKind(undefined);
            setReturned(undefined);
          }}
          onSaved={(c) => {
            setConnectors((cs) => (cs?.some((x) => x.id === c.id) ? cs.map((x) => (x.id === c.id ? c : x)) : [...(cs ?? []), c]));
            setEditing(null);
            setReturned(undefined);
          }}
        />
      )}
      {connectors.length > 0 && (
        <section className="stack">
          <div className="section-title">
            <h2>Connected</h2>
            <span className="badge">{connectors.length}</span>
            <span className="hint">
              {connectors.reduce((n, c) => n + c.documents, 0).toLocaleString()} documents kept in sync
            </span>
          </div>
          <div className="connector-grid">
            {connectors.map((c) => (
              <ConnectorCard
                key={c.id}
                connector={c}
                projectId={projectId}
                role={role}
                syncMinutes={kinds.sync_minutes}
                onChange={(next) => replace(c.id, next)}
                onEdit={() => {
                  setReturned(undefined);
                  setEditing(c);
                }}
              />
            ))}
          </div>
        </section>
      )}

      <section className="stack">
        <div className="section-title">
          <h2>{connectors.length ? "Add another source" : "Connect your first source"}</h2>
          <span className="hint">DevLens keeps this project's knowledge up to date by itself, every {kinds.sync_minutes} minutes.</span>
        </div>
        <div className="source-gallery">
          {(Object.keys(KINDS) as ConnectorKind[]).map((k) => {
            const count = connectors.filter((c) => c.kind === k).length;
            const unavailable = k === "code" && kinds.code_roots.length === 0;
            return (
              <article key={k} className={`source-card src-${k}`}>
                <div className="source-card-top">
                  <span className="source-logo"><SourceLogo kind={k} size={30} /></span>
                  <span className="source-badges">
                    {count > 0 && <span className="source-count"><Check size={12} /> {count} connected</span>}
                    {kinds.oauth[k] && <span className="source-oauth"><LogIn size={11} /> One-click sign-in</span>}
                  </span>
                </div>
                <strong>{kinds.kinds[k].label}</strong>
                <p>{KINDS[k].blurb}</p>
                <div className="source-card-foot">
                  {admin ? (
                    <button
                      className="source-connect"
                      disabled={unavailable}
                      title={unavailable ? "Set CODE_ROOTS in the backend's .env first" : undefined}
                      onClick={() => {
                        setReturned(undefined);
                        setNewKind(k);
                        setEditing("new");
                      }}
                    >
                      <Plus size={14} /> {count ? "Connect another" : "Connect"}
                    </button>
                  ) : (
                    <span className="hint">Admins connect sources</span>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      </section>
      <p className="hint">
        Synced items show up in <Link to="../knowledge">Knowledge</Link> with a link back to where they came from.
        Tokens are stored encrypted and never shown again.
      </p>
    </div>
  );
}
