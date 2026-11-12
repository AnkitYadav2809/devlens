import {
  AlertOctagon,
  Code2,
  Database,
  ExternalLink,
  FileText,
  GitCommitHorizontal,
  ListTodo,
  MessagesSquare,
  Plug,
  ScrollText,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";

import { api, type DocumentSummary, type Role } from "../api";
import { useAuth } from "../auth";
import { Alert, EmptyState } from "./ui";

const TYPE_ICON = {
  chat: MessagesSquare,
  log: ScrollText,
  code: Code2,
  doc: FileText,
  issue: ListTodo,
  error: AlertOctagon,
  commit: GitCommitHorizontal,
} as const;

export default function KnowledgePanel({ projectId, role }: { projectId: string; role: Role }) {
  const { user } = useAuth();
  const [documents, setDocuments] = useState<DocumentSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.listDocuments(projectId).then(setDocuments, (e) => setError(e.message));
  }, [projectId]);

  const remove = async (doc: DocumentSummary) => {
    if (!window.confirm(`Delete "${doc.title}" and all its chunks? This cannot be undone.`)) return;
    try {
      await api.deleteDocument(projectId, doc.id);
      setDocuments((ds) => ds?.filter((d) => d.id !== doc.id) ?? null);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  if (error) return <Alert kind="error">{error}</Alert>;
  if (documents === null) return <p className="muted">Loading…</p>;
  if (documents.length === 0)
    return (
      <EmptyState icon={Database} title="No documents yet">
        <p>Confirmed imports and synced sources appear here and become searchable in Chat and Debug.</p>
      </EmptyState>
    );

  return (
    <div className="table-wrap">
      <table className="table">
        <thead>
          <tr>
            <th>Title</th>
            <th>Type</th>
            <th>Chunks</th>
            <th>Imported</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {documents.map((d) => {
            const Icon = TYPE_ICON[d.source_type as keyof typeof TYPE_ICON] ?? FileText;
            return (
              <tr key={d.id}>
                <td>
                  <span className="row">
                    <Icon size={16} className="muted" />
                    <strong>{d.title}</strong>
                    {d.url && (
                      <a href={d.url} target="_blank" rel="noreferrer" className="muted" aria-label={`Open ${d.title} at its source`}>
                        <ExternalLink size={13} />
                      </a>
                    )}
                    {d.connector_id && (
                      <span className="badge" title="Synced by a connector">
                        <Plug size={11} /> synced
                      </span>
                    )}
                  </span>
                </td>
                <td>
                  <span className="badge">{d.source_type}</span>
                </td>
                <td>{d.chunk_count}</td>
                <td className="muted nowrap">{new Date(d.created_at).toLocaleDateString()}</td>
                <td style={{ textAlign: "right" }}>
                  {!d.connector_id && (role === "admin" || (role === "member" && d.created_by === user?.id)) && (
                    <button className="icon-btn danger" aria-label={`Delete ${d.title}`} onClick={() => remove(d)}>
                      <Trash2 size={16} />
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
