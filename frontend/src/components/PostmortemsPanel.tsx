import {
  BookOpenCheck,
  CheckCircle2,
  ClipboardCopy,
  Globe,
  Lightbulb,
  Loader2,
  Plus,
  Save,
  Search,
  Siren,
  Sparkles,
  Trash2,
  Undo2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import {
  api,
  atLeast,
  type ActionItem,
  type Postmortem,
  type PostmortemMatch,
  type PostmortemPatch,
  type Role,
  type Severity,
} from "../api";
import { useAuth } from "../auth";
import { IssueButton, useIssueLinks } from "./Issues";
import Redacted from "./Redacted";
import { Alert, EmptyState } from "./ui";

const SEVERITIES: Severity[] = ["low", "medium", "high", "critical"];

const SECTIONS: { key: "summary" | "impact" | "root_cause" | "resolution" | "lessons"; label: string; hint: string }[] = [
  { key: "summary", label: "Summary", hint: "What happened and how it ended, in two or three sentences." },
  { key: "impact", label: "Impact", hint: "Who or what was affected, and for how long." },
  { key: "root_cause", label: "Root cause", hint: "The underlying cause. Shown to whoever hits this again." },
  { key: "resolution", label: "Resolution (the fix)", hint: "What fixed it. Shown as the suggested fix." },
  { key: "lessons", label: "Lessons", hint: "What went well or badly in spotting and handling it." },
];

const path = (projectId: string, id = "") => `/projects/${projectId}/postmortems${id ? `/${id}` : ""}`;

// ---------- Find a fix ----------

/** Past postmortems matching a problem, with their cause and fix. Also used on the Debug page. */
export function MatchList({ projectId, matches }: { projectId: string; matches: PostmortemMatch[] }) {
  return (
    <ul className="match-list">
      {matches.map((m) => (
        <li key={m.id} className={`match ${m.confidence}`}>
          <div className="match-head">
            <Link to={path(projectId, m.id)} className="match-title">
              <Redacted text={m.title} />
            </Link>
            <span className={`badge ${m.confidence === "strong" ? "ok" : ""}`} title={`Similarity ${Math.round(m.similarity * 100)}%`}>
              {m.confidence === "strong" ? "Strong match" : "Possibly related"}
            </span>
          </div>
          {m.root_cause && (
            <p>
              <span className="match-label">Cause</span> <Redacted text={m.root_cause} />
            </p>
          )}
          {m.resolution && (
            <p>
              <span className="match-label fix">Fix</span> <Redacted text={m.resolution} />
            </p>
          )}
          {m.action_items.length > 0 && (
            <p className="hint">
              Follow-ups: {m.action_items.slice(0, 3).map((a) => a.text).join(" · ")}
              {m.action_items.length > 3 && " …"}
            </p>
          )}
          <div className="match-foot hint">
            {m.severity && <span className="badge">{m.severity}</span>}
            {m.tags.map((t) => (
              <span key={t} className="tag">
                {t}
              </span>
            ))}
            {m.published_at && <span>· {new Date(m.published_at).toLocaleDateString()}</span>}
          </div>
        </li>
      ))}
    </ul>
  );
}

function FindAFix({ projectId, published }: { projectId: string; published: number }) {
  const [problem, setProblem] = useState("");
  const [matches, setMatches] = useState<PostmortemMatch[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const search = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setMatches(await api.findFix(projectId, problem.trim()));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="card stack find-fix" onSubmit={search}>
      <div className="row" style={{ gap: "0.6rem" }}>
        <span className="find-fix-icon">
          <Lightbulb size={18} />
        </span>
        <div className="grow">
          <h2>Find a fix</h2>
          <p className="hint">
            Describe what's going wrong. DevLens checks it against {published} published postmortem
            {published === 1 ? "" : "s"} and shows how similar problems were fixed.
          </p>
        </div>
      </div>
      <div className="find-fix-row">
        <textarea
          rows={2}
          minLength={10}
          required
          placeholder="e.g. Checkout returns 500s and Postgres says too many connections"
          value={problem}
          onChange={(e) => setProblem(e.target.value)}
        />
        <button type="submit" disabled={busy || problem.trim().length < 10 || published === 0}>
          {busy ? <Loader2 size={16} className="spin" /> : <Search size={16} />} Find a fix
        </button>
      </div>
      {published === 0 && <p className="hint">Publish a postmortem first: only published ones are searched.</p>}
      {error && <Alert kind="error">{error}</Alert>}
      {matches &&
        (matches.length ? (
          <MatchList projectId={projectId} matches={matches} />
        ) : (
          <p className="muted">
            Nothing like this has happened before, as far as the postmortems know. Try{" "}
            <Link to={`/projects/${projectId}/debug`}>Debug</Link> to look for a cause in the project's chats, logs and code.
          </p>
        ))}
    </form>
  );
}

// ---------- list ----------

function PostmortemList({ projectId, role }: { projectId: string; role: Role }) {
  const navigate = useNavigate();
  const [items, setItems] = useState<Postmortem[] | null>(null);
  const [filter, setFilter] = useState<"all" | "draft" | "published">("all");
  const [creating, setCreating] = useState(false);
  const [title, setTitle] = useState("");
  const [severity, setSeverity] = useState<Severity | null>(null);
  const [error, setError] = useState<string | null>(null);
  const canEdit = atLeast(role, "member");

  useEffect(() => {
    api.postmortems(projectId).then(setItems, (e) => setError(e.message));
  }, [projectId]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const pm = await api.createPostmortem(projectId, { title: title.trim(), severity });
      navigate(pm.id);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const published = items?.filter((p) => p.status === "published").length ?? 0;
  const shown = items?.filter((p) => filter === "all" || p.status === filter) ?? [];

  return (
    <div className="stack">
      <FindAFix projectId={projectId} published={published} />

      <div className="filters" style={{ marginBottom: 0 }}>
        <div className="segmented" role="group" aria-label="Status">
          {(["all", "draft", "published"] as const).map((s) => (
            <button key={s} className={filter === s ? "on" : ""} aria-pressed={filter === s} onClick={() => setFilter(s)}>
              {s[0].toUpperCase() + s.slice(1)}
            </button>
          ))}
        </div>
        <span className="spacer" />
        {canEdit && !creating && (
          <button onClick={() => setCreating(true)}>
            <Plus size={16} /> New postmortem
          </button>
        )}
      </div>

      {creating && (
        <form className="card stack" onSubmit={create}>
          <div>
            <h2>New postmortem</h2>
            <p className="hint">
              To draft one from an incident's timeline, open the incident and choose <strong>Write postmortem</strong>.
            </p>
          </div>
          <div className="row">
            <input
              required
              minLength={3}
              maxLength={200}
              placeholder="What happened? e.g. Search API timing out"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
            <select aria-label="Severity" className="role-select" value={severity ?? ""} onChange={(e) => setSeverity((e.target.value || null) as Severity | null)}>
              <option value="">Severity</option>
              {SEVERITIES.map((s) => (
                <option key={s} value={s}>
                  {s[0].toUpperCase() + s.slice(1)}
                </option>
              ))}
            </select>
          </div>
          <div className="row">
            <button type="submit">Create</button>
            <button type="button" className="ghost" onClick={() => setCreating(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}

      {error && <Alert kind="error">{error}</Alert>}
      {items === null ? (
        <p className="muted">Loading…</p>
      ) : shown.length === 0 ? (
        <EmptyState icon={BookOpenCheck} title={items.length ? `No ${filter} postmortems` : "No postmortems yet"}>
          <p>
            Write down what broke, why, and how it was fixed. Published postmortems are suggested whenever someone hits a
            similar problem, in Chat, Debug and Find a fix.
          </p>
        </EmptyState>
      ) : (
        <ul className="list">
          {shown.map((p) => (
            <li key={p.id}>
              <Link to={p.id} className="list-item">
                <BookOpenCheck size={18} className={p.status === "published" ? "check-pass" : "muted"} />
                <span className="grow">
                  <strong>
                    <Redacted text={p.title} />
                  </strong>
                  <span className="hint" style={{ display: "block" }}>
                    {p.generation_status === "running"
                      ? "Writing a draft…"
                      : p.root_cause
                        ? p.root_cause.slice(0, 140) + (p.root_cause.length > 140 ? "…" : "")
                        : `Updated ${new Date(p.updated_at).toLocaleString()}`}
                  </span>
                </span>
                {p.tags.slice(0, 3).map((t) => (
                  <span key={t} className="tag">
                    {t}
                  </span>
                ))}
                {p.severity && <span className="badge">{p.severity}</span>}
                <span className={`badge ${p.status === "published" ? "ok" : ""}`}>{p.status}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------- editor ----------

type Form = Required<PostmortemPatch>;

const formOf = (p: Postmortem): Form => ({
  title: p.title,
  severity: p.severity,
  summary: p.summary ?? "",
  impact: p.impact ?? "",
  root_cause: p.root_cause ?? "",
  resolution: p.resolution ?? "",
  lessons: p.lessons ?? "",
  action_items: p.action_items,
  tags: p.tags,
});

function PostmortemEditor({ projectId, postmortemId, role }: { projectId: string; postmortemId: string; role: Role }) {
  const navigate = useNavigate();
  const { user } = useAuth();
  const [pm, setPm] = useState<Postmortem | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [newItem, setNewItem] = useState("");
  const [tagText, setTagText] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const canEdit = atLeast(role, "member");
  const { links: issues, add: addIssue } = useIssueLinks(projectId, "postmortem", postmortemId);

  const load = useCallback(
    () =>
      api.postmortem(projectId, postmortemId).then((p) => {
        setPm(p);
        setForm(formOf(p));
      }, (e) => setError(e.message)),
    [projectId, postmortemId],
  );
  useEffect(() => {
    load();
  }, [load]);

  const drafting = pm?.generation_status === "running";
  // Poll while the draft is being written; the form is read-only meanwhile, so nothing is lost.
  useEffect(() => {
    if (!drafting) return;
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [drafting, load]);

  const dirty = useMemo(() => !!pm && !!form && JSON.stringify(formOf(pm)) !== JSON.stringify(form), [pm, form]);

  const run = async (action: () => Promise<void>, done?: string) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await action();
      if (done) setMessage(done);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    const updated = await api.updatePostmortem(projectId, postmortemId, form!);
    setPm(updated);
    setForm(formOf(updated));
  };

  if (error && !pm) return <Alert kind="error">{error}</Alert>;
  if (!pm || !form) return <p className="muted">Loading…</p>;

  const set = <K extends keyof Form>(key: K, value: Form[K]) => setForm({ ...form, [key]: value });
  const readOnly = !canEdit || drafting || busy;
  const published = pm.status === "published";

  const addItem = () => {
    if (!newItem.trim()) return;
    set("action_items", [...form.action_items, { text: newItem.trim(), done: false }]);
    setNewItem("");
  };
  const addTags = () => {
    const more = tagText.split(",").map((t) => t.trim().toLowerCase()).filter(Boolean);
    if (more.length) set("tags", [...new Set([...form.tags, ...more])].slice(0, 8));
    setTagText("");
  };

  return (
    <div className="stack">
      <Link to=".." relative="path" className="small">
        ← All postmortems
      </Link>

      <section className="card stack">
        <div className="card-header">
          <div className="grow">
            <input
              className="title-input"
              aria-label="Title"
              value={form.title}
              readOnly={readOnly}
              onChange={(e) => set("title", e.target.value)}
            />
            <p className="hint">
              {published ? `Published ${new Date(pm.published_at!).toLocaleString()} · searchable in Chat, Debug and Find a fix` : "Draft · not searchable yet"}
              {pm.incident_id && (
                <>
                  {" · "}
                  <Link to={`/projects/${projectId}/incidents/${pm.incident_id}`}>
                    <Siren size={12} /> incident timeline
                  </Link>
                </>
              )}
            </p>
          </div>
          <span className={`badge ${published ? "ok" : ""}`}>{pm.status}</span>
        </div>

        <div className="row">
          {canEdit && (
            <>
              <button disabled={!dirty || readOnly} onClick={() => run(save, "Saved.")}>
                <Save size={15} /> Save
              </button>
              {pm.incident_id && (
                <button
                  className="secondary"
                  disabled={readOnly || dirty}
                  title={dirty ? "Save your changes first" : "Fills the empty sections from the incident's timeline"}
                  onClick={() => run(async () => setPm(await api.draftPostmortem(projectId, postmortemId)))}
                >
                  <Sparkles size={15} /> Draft empty sections with AI
                </button>
              )}
              {published ? (
                <button className="secondary" disabled={readOnly} onClick={() => run(async () => {
                  const p = await api.unpublishPostmortem(projectId, postmortemId);
                  setPm(p);
                }, "Unpublished: it's no longer suggested or cited.")}>
                  <Undo2 size={15} /> Unpublish
                </button>
              ) : (
                <button
                  className="secondary"
                  disabled={readOnly}
                  onClick={() =>
                    run(async () => {
                      if (dirty) await save();
                      const p = await api.publishPostmortem(projectId, postmortemId);
                      setPm(p);
                      setForm(formOf(p));
                    }, "Published: it's now suggested when someone describes a similar problem.")
                  }
                >
                  <Globe size={15} /> {dirty ? "Save and publish" : "Publish"}
                </button>
              )}
            </>
          )}
          <button
            className="secondary"
            onClick={() =>
              run(async () => {
                await navigator.clipboard.writeText(await api.postmortemMarkdown(projectId, postmortemId));
              }, "Copied as Markdown.")
            }
          >
            <ClipboardCopy size={15} /> Copy as Markdown
          </button>
          {(role === "admin" || pm.created_by === user?.id) && (
            <button
              className="ghost danger"
              disabled={busy}
              onClick={() =>
                window.confirm("Delete this postmortem? It will no longer be suggested.") &&
                run(async () => {
                  await api.deletePostmortem(projectId, postmortemId);
                  navigate("..", { relative: "path" });
                })
              }
            >
              <Trash2 size={15} /> Delete
            </button>
          )}
        </div>
        {drafting && (
          <p className="row hint">
            <Loader2 size={15} className="spin" /> Writing a draft from the incident's timeline. It fills only empty sections
            and takes about a minute on a local model.
          </p>
        )}
        {pm.generation_status === "error" && (
          <Alert kind="notice">The last draft didn't work out. Try again, or write the sections yourself.</Alert>
        )}
        {message && <Alert kind="success">{message}</Alert>}
        {error && <Alert kind="error">{error}</Alert>}
      </section>

      <div className="postmortem-layout">
        <section className="card stack">
          {SECTIONS.map((s) => (
            <label key={s.key} className="pm-section">
              <span className="pm-label">
                {s.label}
                {(s.key === "root_cause" || s.key === "resolution") && <span className="muted"> · needed to publish</span>}
              </span>
              <textarea
                rows={s.key === "summary" || s.key === "root_cause" || s.key === "resolution" ? 4 : 3}
                readOnly={readOnly}
                placeholder={s.hint}
                value={form[s.key] ?? ""}
                onChange={(e) => set(s.key, e.target.value)}
              />
            </label>
          ))}
        </section>

        <aside className="stack">
          <section className="card stack">
            <label className="pm-section">
              <span className="pm-label">Severity</span>
              <select disabled={readOnly} value={form.severity ?? ""} onChange={(e) => set("severity", (e.target.value || null) as Severity | null)}>
                <option value="">None</option>
                {SEVERITIES.map((s) => (
                  <option key={s} value={s}>
                    {s[0].toUpperCase() + s.slice(1)}
                  </option>
                ))}
              </select>
            </label>
            <div className="pm-section">
              <span className="pm-label">Services &amp; components</span>
              <div className="tag-row">
                {form.tags.map((t) => (
                  <span key={t} className="tag">
                    {t}
                    {!readOnly && (
                      <button type="button" className="tag-x" aria-label={`Remove ${t}`} onClick={() => set("tags", form.tags.filter((x) => x !== t))}>
                        <X size={11} />
                      </button>
                    )}
                  </span>
                ))}
                {form.tags.length === 0 && <span className="hint">None yet</span>}
              </div>
              {!readOnly && (
                <input
                  placeholder="Add: postgres, checkout (Enter)"
                  value={tagText}
                  onChange={(e) => setTagText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addTags();
                    }
                  }}
                  onBlur={addTags}
                />
              )}
            </div>
          </section>

          <section className="card stack">
            <span className="pm-label">Action items</span>
            {form.action_items.length === 0 && <p className="hint">Follow-ups that stop a repeat or catch it sooner.</p>}
            <ul className="action-items">
              {form.action_items.map((a: ActionItem, i) => (
                <li key={i}>
                  <label className="switch">
                    <input
                      type="checkbox"
                      disabled={readOnly}
                      checked={a.done}
                      onChange={() => set("action_items", form.action_items.map((x, j) => (j === i ? { ...x, done: !x.done } : x)))}
                    />
                    <span className={a.done ? "done" : ""}>
                      <Redacted text={a.text} />
                    </span>
                  </label>
                  {canEdit && !dirty && (
                    <IssueButton
                      projectId={projectId}
                      source={{ kind: "postmortem", id: postmortemId, item: i }}
                      links={issues}
                      onCreated={addIssue}
                      compact
                      label="Create an issue for this follow-up"
                    />
                  )}
                  {!readOnly && (
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label="Remove action item"
                      onClick={() => set("action_items", form.action_items.filter((_, j) => j !== i))}
                    >
                      <X size={14} />
                    </button>
                  )}
                </li>
              ))}
            </ul>
            {!readOnly && form.action_items.length < 10 && (
              <div className="row">
                <input
                  placeholder="Add a follow-up"
                  value={newItem}
                  onChange={(e) => setNewItem(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addItem();
                    }
                  }}
                />
                <button type="button" className="secondary sm" onClick={addItem} disabled={!newItem.trim()}>
                  <Plus size={14} /> Add
                </button>
              </div>
            )}
            {form.action_items.length > 0 && (
              <p className="hint">
                <CheckCircle2 size={12} /> {form.action_items.filter((a) => a.done).length} of {form.action_items.length} done
              </p>
            )}
          </section>
        </aside>
      </div>
    </div>
  );
}

export default function PostmortemsPanel({ projectId, role }: { projectId: string; role: Role }) {
  const { postmortemId } = useParams();
  return postmortemId ? (
    <PostmortemEditor projectId={projectId} postmortemId={postmortemId} role={role} />
  ) : (
    <PostmortemList projectId={projectId} role={role} />
  );
}
