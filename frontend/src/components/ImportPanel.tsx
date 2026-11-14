import { Check, FileUp, Loader2, ShieldCheck, Trash2, UploadCloud } from "lucide-react";
import { useEffect, useState, type DragEvent, type FormEvent } from "react";

import { api, type ImportPreview } from "../api";
import Redacted from "./Redacted";
import { Alert } from "./ui";

const ACCEPT = ".txt,.md,.log,.json,.pdf,.docx,.xlsx,.pptx";

export default function ImportPanel({ projectId }: { projectId: string }) {
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [title, setTitle] = useState("");
  const [sourceType, setSourceType] = useState("");
  const [pending, setPending] = useState<ImportPreview[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    api.listImports(projectId).then(setPending, (e) => setError(e.message));
  }, [projectId]);

  const run = async (label: string, action: () => Promise<void>) => {
    setError(null);
    setMessage(null);
    setBusy(label);
    try {
      await action();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    const dropped = e.dataTransfer.files[0];
    if (dropped) setFile(dropped);
  };

  const upload = (e: FormEvent) => {
    e.preventDefault();
    if (!file) return;
    run("upload", async () => {
      const preview = await api.uploadImport(projectId, file, title.trim(), sourceType);
      setPending((p) => [preview, ...p]);
      setFile(null);
      setTitle("");
    });
  };

  const confirm = (p: ImportPreview) =>
    run(p.id, async () => {
      const res = await api.confirmImport(projectId, p.id);
      setPending((ps) => ps.filter((x) => x.id !== p.id));
      setMessage(`Imported "${p.title}" as ${res.chunk_count} searchable chunk${res.chunk_count === 1 ? "" : "s"}.`);
    });

  const discard = (p: ImportPreview) =>
    run(p.id, async () => {
      await api.discardImport(projectId, p.id);
      setPending((ps) => ps.filter((x) => x.id !== p.id));
    });

  return (
    <div className="stack">
      <form className="card stack" onSubmit={upload}>
        <label
          className={dragging ? "dropzone dragging" : "dropzone"}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
        >
          <input type="file" accept={ACCEPT} onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <span className="empty-icon">{file ? <FileUp size={20} /> : <UploadCloud size={20} />}</span>
          <strong>{file ? file.name : "Drop a file here, or click to browse"}</strong>
          <span className="hint">
            .txt, .md, .log, a JSON / WhatsApp chat export (up to 1 MB), or PDF, Word, Excel and PowerPoint files (up to 25 MB)
          </span>
        </label>
        <div className="row">
          <input
            placeholder="Title (defaults to file name)"
            maxLength={300}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
          <select value={sourceType} onChange={(e) => setSourceType(e.target.value)} aria-label="Source type">
            <option value="">Detect type from file</option>
            <option value="chat">Chat</option>
            <option value="log">Log</option>
            <option value="code">Code</option>
            <option value="doc">Document</option>
          </select>
          <button type="submit" disabled={!file || busy !== null}>
            {busy === "upload" ? <Loader2 size={16} className="spin" /> : <ShieldCheck size={16} />}
            {busy === "upload" ? "Scanning…" : "Scan and preview"}
          </button>
        </div>
        <p className="hint">
          The raw file is never stored. Secrets and personal data are redacted first, and nothing is added until you
          review and confirm it.
        </p>
      </form>

      {error && <Alert kind="error">{error}</Alert>}
      {message && <Alert kind="success">{message}</Alert>}

      {pending.map((p) => {
        const findings = Object.entries(p.findings);
        return (
          <section key={p.id} className="card stack">
            <div className="card-header">
              <div>
                <h2>Review: {p.title}</h2>
                <p className="hint">
                  Expires {new Date(p.expires_at).toLocaleString()} if not confirmed.
                </p>
              </div>
              <span className="badge">{p.source_type}</span>
            </div>
            <div className="findings">
              {findings.length === 0 ? (
                <span className="badge">Nothing redacted — check the text below</span>
              ) : (
                findings.map(([type, n]) => (
                  <span key={type} className="badge warn">
                    {n} × {type.replace(/_/g, " ").toLowerCase()}
                  </span>
                ))
              )}
            </div>
            <pre className="preview">
              <Redacted text={p.sanitized_content} />
            </pre>
            <p className="hint">
              Automatic redaction can miss things. If anything sensitive is still visible, discard this and clean the
              file first.
            </p>
            <div className="row">
              <button onClick={() => confirm(p)} disabled={busy !== null}>
                {busy === p.id ? <Loader2 size={16} className="spin" /> : <Check size={16} />}
                {busy === p.id ? "Importing…" : "Confirm and import"}
              </button>
              <button className="secondary" onClick={() => discard(p)} disabled={busy !== null}>
                <Trash2 size={16} /> Discard
              </button>
            </div>
          </section>
        );
      })}
    </div>
  );
}
