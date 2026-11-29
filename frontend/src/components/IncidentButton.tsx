import { Loader2, Siren } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";

import { api, type Incident, type IncidentSourceKind } from "../api";
import { Dialog, DialogHeader } from "./Dialog";
import { Alert } from "./ui";

type Links = Record<string, Record<string, { id: string; title: string; status: string }>>;

// One list per project of which things already belong to an incident, shared by every button.
const cache = new Map<string, { links: Links; loaded: boolean; listeners: Set<() => void> }>();

function entry(projectId: string) {
  let e = cache.get(projectId);
  if (!e) {
    e = { links: {}, loaded: false, listeners: new Set() };
    cache.set(projectId, e);
  }
  return e;
}

function refresh(projectId: string) {
  const e = entry(projectId);
  api.incidentLinks(projectId).then((links) => {
    e.links = links;
    e.loaded = true;
    e.listeners.forEach((l) => l());
  }, () => {});
}

function useLinks(projectId: string): Links {
  const e = entry(projectId);
  useEffect(() => {
    if (!e.loaded) {
      e.loaded = true;
      refresh(projectId);
    }
  }, [projectId, e]);
  return useSyncExternalStore(
    (l) => {
      e.listeners.add(l);
      return () => e.listeners.delete(l);
    },
    () => e.links,
  );
}

/**
 * "Open incident" for a debug run, chat answer, fix or failed CI run: a new incident, or added to
 * one already open. The timeline starts from what DevLens knows, and a linked fix keeps it
 * current. Once linked, the button opens the incident.
 */
export function IncidentButton({
  projectId,
  kind,
  refId,
  suggestedTitle,
  details,
  compact = false,
}: {
  projectId: string;
  kind: IncidentSourceKind;
  refId: string;
  suggestedTitle?: string;
  details?: Record<string, string | null | undefined>;
  compact?: boolean;
}) {
  const navigate = useNavigate();
  const linked = useLinks(projectId)[kind]?.[refId];
  const [open, setOpen] = useState(false);
  const go = (id: string) => navigate(`/projects/${projectId}/incidents/${id}`);

  if (linked)
    return (
      <button className={`incident-chip ${linked.status}`} onClick={() => go(linked.id)} title={linked.title}>
        <Siren size={13} /> Incident ({linked.status})
      </button>
    );
  return (
    <>
      <button onClick={() => setOpen(true)} title="Track this as an incident: a timeline that keeps itself up to date">
        <Siren size={14} /> {compact ? "Incident" : "Open incident"}
      </button>
      {open && (
        <IncidentDialog
          projectId={projectId}
          kind={kind}
          refId={refId}
          suggestedTitle={suggestedTitle}
          details={details}
          onClose={() => setOpen(false)}
          onDone={(incident) => {
            refresh(projectId);
            go(incident.id);
          }}
        />
      )}
    </>
  );
}

function IncidentDialog({
  projectId, kind, refId, suggestedTitle, details, onClose, onDone,
}: {
  projectId: string; kind: IncidentSourceKind; refId: string; suggestedTitle?: string;
  details?: Record<string, string | null | undefined>; onClose: () => void; onDone: (i: Incident) => void;
}) {
  const [openIncidents, setOpenIncidents] = useState<Incident[] | null>(null);
  const [target, setTarget] = useState<string>("new");
  const [title, setTitle] = useState((suggestedTitle ?? "").slice(0, 200));
  const [severity, setSeverity] = useState<Incident["severity"]>("medium");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.incidents(projectId, "open").then(setOpenIncidents, () => setOpenIncidents([]));
  }, [projectId]);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      onDone(await api.attachIncident(projectId, target === "new"
        ? { kind, ref_id: refId, title: title.trim() || undefined, severity, details }
        : { kind, ref_id: refId, incident_id: target, details }));
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <Dialog label="Open incident" onClose={onClose}>
      <DialogHeader title="Track as an incident" onClose={onClose} />
      <div className="stack">
        <p className="hint">
          The timeline starts from what DevLens already knows. Linked fixes add events as they're opened, merged and
          deployed, and a regression reopens it.
        </p>
        <label className={`incident-option ${target === "new" ? "on" : ""}`}>
          <input type="radio" name="incident-target" checked={target === "new"} onChange={() => setTarget("new")} />
          <span className="stack" style={{ gap: "0.4rem" }}>
            <b>New incident</b>
            {target === "new" && (
              <>
                <input value={title} maxLength={200} placeholder="What broke" onChange={(e) => setTitle(e.target.value)} />
                <select value={severity ?? ""} onChange={(e) => setSeverity((e.target.value || null) as Incident["severity"])}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                  <option value="critical">Critical</option>
                </select>
              </>
            )}
          </span>
        </label>
        {openIncidents === null ? (
          <p className="hint">Loading open incidents…</p>
        ) : (
          openIncidents.map((i) => (
            <label key={i.id} className={`incident-option ${target === i.id ? "on" : ""}`}>
              <input type="radio" name="incident-target" checked={target === i.id} onChange={() => setTarget(i.id)} />
              <span>
                <b>Add to:</b> {i.title}
                {i.severity && <span className="hint"> · {i.severity}</span>}
              </span>
            </label>
          ))
        )}
        {error && <Alert kind="error">{error}</Alert>}
        <div className="row spread">
          <button className="ghost" onClick={onClose}>Cancel</button>
          <button onClick={submit} disabled={busy || (target === "new" && title.trim().length < 3)}>
            {busy ? <Loader2 size={15} className="spin" /> : <Siren size={15} />}
            {target === "new" ? "Open incident" : "Add to incident"}
          </button>
        </div>
      </div>
    </Dialog>
  );
}
