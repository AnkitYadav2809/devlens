import { ArrowUp, ChevronRight, Folder, FolderGit2, Loader2, Pencil } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { api, type CodeFolders } from "../api";

/**
 * Picks a folder on the DevLens server (not the viewer's computer), by browsing the folders
 * CODE_ROOTS allows. Typing a path stays possible for long, known paths.
 */
export default function FolderPicker({
  projectId,
  value,
  onChange,
  roots,
}: {
  projectId: string;
  value: string;
  onChange: (path: string) => void;
  roots: string[];
}) {
  const [browsing, setBrowsing] = useState(!value);
  const [typing, setTyping] = useState(false);
  const [listing, setListing] = useState<CodeFolders | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = useCallback(
    (path?: string | null) => {
      setLoading(true);
      setError(null);
      api.codeFolders(projectId, path).then(
        (l) => {
          setListing(l);
          setLoading(false);
        },
        (e: Error) => {
          setError(e.message);
          setLoading(false);
        },
      );
    },
    [projectId],
  );

  // Start where the current choice is, so "Change" doesn't lose your place.
  useEffect(() => {
    if (browsing && !listing && !loading) open(value || null);
  }, [browsing, listing, loading, value, open]);

  if (typing)
    return (
      <div className="folder-picker">
        <input
          autoFocus
          required
          className="mono-input"
          placeholder={roots[0] ? `${roots[0]}/my-app` : "/home/you/projects/my-app"}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
        <button type="button" className="link subtle" onClick={() => setTyping(false)}>
          <Folder size={14} /> Browse instead
        </button>
      </div>
    );

  if (!browsing && value)
    return (
      <div className="folder-chosen">
        <Folder size={18} />
        <code className="grow">{value}</code>
        <button type="button" className="secondary sm" onClick={() => setBrowsing(true)}>
          Change
        </button>
      </div>
    );

  // Path segments under the root that contains this folder, for the breadcrumb.
  const root = listing?.path ? roots.find((r) => listing.path === r || listing.path!.startsWith(r + "/")) : undefined;
  const crumbs: { label: string; path: string | null }[] = [];
  if (roots.length > 1) crumbs.push({ label: "Allowed folders", path: null });
  if (listing?.path && root) {
    crumbs.push({ label: root, path: root });
    let at = root;
    for (const part of listing.path.slice(root.length).split("/").filter(Boolean)) {
      at = `${at}/${part}`;
      crumbs.push({ label: part, path: at });
    }
  }
  const canGoUp = Boolean(listing?.parent) || Boolean(listing?.has_root_list);

  return (
    <div className="folder-browser">
      <div className="folder-bar">
        <button
          type="button"
          className="icon-btn"
          aria-label="Up one folder"
          title="Up one folder"
          disabled={!canGoUp || loading}
          onClick={() => open(listing?.parent ?? null)}
        >
          <ArrowUp size={16} />
        </button>
        <nav className="crumbs" aria-label="Folder path">
          {crumbs.map((c, i) => (
            <span key={`${c.path}-${i}`} className="crumb">
              {i > 0 && <ChevronRight size={13} className="crumb-sep" />}
              <button
                type="button"
                className="link crumb-link"
                disabled={i === crumbs.length - 1 || loading}
                onClick={() => open(c.path)}
              >
                {c.label}
              </button>
            </span>
          ))}
        </nav>
        {loading && <Loader2 size={15} className="spin muted" />}
      </div>

      <div className="folder-list" role="list">
        {error && <p className="folder-empty error-text">{error}</p>}
        {!error && listing && listing.folders.length === 0 && (
          <p className="folder-empty">No folders inside. You can use this one.</p>
        )}
        {listing?.folders.map((f) => (
          <button key={f.path} type="button" role="listitem" className="folder-row" onClick={() => open(f.path)}>
            {f.git ? <FolderGit2 size={16} className="folder-icon git" /> : <Folder size={16} className="folder-icon" />}
            <span className="grow">{f.name}</span>
            {f.git && <span className="kind-chip">git</span>}
            <ChevronRight size={15} className="muted" />
          </button>
        ))}
        {listing?.truncated && <p className="folder-empty">Showing the first 500 folders.</p>}
      </div>

      <div className="folder-foot">
        <span className="hint grow">
          {listing?.path
            ? listing.is_git
              ? "A git repository: its recent commits are synced too."
              : "Files in this folder and its subfolders are read."
            : "Pick one of the folders this server allows."}
        </span>
        <button type="button" className="link subtle" onClick={() => setTyping(true)}>
          <Pencil size={13} /> Type a path
        </button>
        {value && (
          <button type="button" className="ghost sm" onClick={() => setBrowsing(false)}>
            Cancel
          </button>
        )}
        <button
          type="button"
          className="sm"
          disabled={!listing?.path || loading}
          onClick={() => {
            onChange(listing!.path!);
            setBrowsing(false);
          }}
        >
          Use this folder
        </button>
      </div>
    </div>
  );
}
