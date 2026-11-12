import { ArrowRight, FolderOpen, Plus } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api, type Project } from "../api";
import { Alert, EmptyState, PageHeader } from "../components/ui";

export default function ProjectsPage() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.listProjects().then(setProjects, (e) => setError(e.message));
  }, []);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const project = await api.createProject(name.trim());
      setProjects((ps) => [project, ...(ps ?? [])]);
      setName("");
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <>
      <PageHeader title="Projects" description="Each project has its own knowledge, members and history.">
        <form className="create-project" onSubmit={create}>
          <input
            placeholder="New project name"
            aria-label="New project name"
            required
            maxLength={200}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <button type="submit" disabled={!name.trim()}>
            <Plus size={16} /> Create project
          </button>
        </form>
      </PageHeader>
      {error && <Alert kind="error">{error}</Alert>}

      {projects === null ? (
        <p className="muted">Loading…</p>
      ) : projects.length === 0 ? (
        <EmptyState icon={FolderOpen} title="No projects yet">
          <p>Create a project, import your team's chats and logs, then start asking questions.</p>
        </EmptyState>
      ) : (
        <div className="project-grid">
          {projects.map((p) => (
            <Link key={p.id} to={`/projects/${p.id}`} className="project-card">
              <div className="row spread">
                <span className="tile">{p.name.slice(0, 2)}</span>
                <span className={`badge role-${p.role}`}>{p.role}</span>
              </div>
              <strong>{p.name}</strong>
              <div className="meta">
                <span>Created {new Date(p.created_at).toLocaleDateString()}</span>
                <ArrowRight size={15} />
              </div>
            </Link>
          ))}
        </div>
      )}
    </>
  );
}
