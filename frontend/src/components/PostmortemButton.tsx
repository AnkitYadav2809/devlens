import { BookCheck, Loader2, NotebookPen } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api, type PostmortemLink } from "../api";

/**
 * "Write postmortem" from a verified analysis or a fix pull request: drafted from what DevLens
 * verified (no model call), then opened to edit and publish. Published postmortems are what
 * "Seen before", Debug and Chat find next time. Once written, the button opens it instead.
 */
export function PostmortemButton({ projectId, source }: { projectId: string; source: { kind: "debug_run" | "fix"; id: string } }) {
  const navigate = useNavigate();
  const [link, setLink] = useState<PostmortemLink | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.postmortemLinks(projectId).then(
      (all) => setLink((source.kind === "fix" ? all.fixes : all.debug_runs)[source.id] ?? null),
      () => {},
    );
  }, [projectId, source.kind, source.id]);

  const open = (id: string) => navigate(`/projects/${projectId}/postmortems/${id}`);

  if (link)
    return (
      <button onClick={() => open(link.id)} title={link.title}>
        <BookCheck size={14} /> Postmortem ({link.status})
      </button>
    );
  return (
    <>
      <button
        disabled={busy}
        title="Record the cause and the fix. Published postmortems are found the next time something similar happens."
        onClick={async () => {
          setBusy(true);
          setError(null);
          try {
            open((await api.postmortemFrom(projectId, source)).id);
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? <Loader2 size={14} className="spin" /> : <NotebookPen size={14} />} Write postmortem
      </button>
      {error && <span className="hint" role="alert">{error}</span>}
    </>
  );
}
