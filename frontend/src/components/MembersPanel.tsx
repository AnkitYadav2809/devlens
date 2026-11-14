import { LogOut, Mail, Send, UserMinus, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import { api, type Invite, type Member, type Role } from "../api";
import { useAuth } from "../auth";
import { Alert, Avatar } from "./ui";

const ROLE_HELP: Record<Role, string> = {
  admin: "Everything, including invites, roles, settings and the audit log",
  member: "Import knowledge, ask questions, delete their own data",
  viewer: "Read knowledge and ask questions; no imports",
};

export default function MembersPanel({
  projectId,
  role,
  onChange,
}: {
  projectId: string;
  role: Role;
  onChange: () => void;
}) {
  const { user } = useAuth();
  const navigate = useNavigate();
  const isAdmin = role === "admin";
  const [members, setMembers] = useState<Member[] | null>(null);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [email, setEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<Role>("member");
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    api.listMembers(projectId).then(setMembers, (e) => setError(e.message));
    if (isAdmin) api.listInvites(projectId).then(setInvites, () => {});
  }, [projectId, isAdmin]);

  const run = async (action: () => Promise<void>) => {
    setError(null);
    setMessage(null);
    try {
      await action();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const invite = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      const created = await api.invite(projectId, email.trim(), inviteRole);
      setInvites((is) => [created, ...is.filter((i) => i.email !== created.email)]);
      setMessage(`Invite sent to ${created.email}.`);
      setEmail("");
    });
  };

  const changeRole = (m: Member, newRole: Role) =>
    run(async () => {
      const updated = await api.changeRole(projectId, m.user_id, newRole);
      setMembers((ms) => ms?.map((x) => (x.user_id === m.user_id ? updated : x)) ?? null);
      if (m.user_id === user?.id) onChange();
    });

  const remove = (m: Member) => {
    const self = m.user_id === user?.id;
    if (!window.confirm(self ? "Leave this project?" : `Remove ${m.email} from this project?`)) return;
    run(async () => {
      await api.removeMember(projectId, m.user_id);
      if (self) navigate("/");
      else setMembers((ms) => ms?.filter((x) => x.user_id !== m.user_id) ?? null);
    });
  };

  const revoke = (i: Invite) =>
    run(async () => {
      await api.revokeInvite(projectId, i.id);
      setInvites((is) => is.filter((x) => x.id !== i.id));
    });

  return (
    <div className="stack">
      {isAdmin && (
        <form className="card stack" onSubmit={invite}>
          <div>
            <h2>Invite someone</h2>
            <p className="hint">They don't need an account yet; the link works for 7 days.</p>
          </div>
          <div className="row">
            <input
              type="email"
              placeholder="Email address"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
            <select className="role-select" value={inviteRole} onChange={(e) => setInviteRole(e.target.value as Role)}>
              <option value="viewer">Viewer</option>
              <option value="member">Member</option>
              <option value="admin">Admin</option>
            </select>
            <button type="submit">
              <Send size={15} /> Send invite
            </button>
          </div>
          <p className="hint">
            <strong className="muted">{inviteRole[0].toUpperCase() + inviteRole.slice(1)}:</strong>{" "}
            {ROLE_HELP[inviteRole]}.
          </p>
        </form>
      )}
      {error && <Alert kind="error">{error}</Alert>}
      {message && <Alert kind="success">{message}</Alert>}

      <h2>Members {members && <span className="badge">{members.length}</span>}</h2>
      {members === null ? (
        <p className="muted">Loading…</p>
      ) : (
        <ul className="list">
          {members.map((m) => (
            <li key={m.user_id} className="list-item wrap">
              <Avatar label={m.display_name || m.email} />
              <span className="grow">
                {m.display_name ? (
                  <>
                    <strong>{m.display_name}</strong> <span className="muted small">{m.email}</span>
                  </>
                ) : (
                  m.email
                )}
                {m.user_id === user?.id && <span className="muted"> (you)</span>}
              </span>
              {isAdmin ? (
                <select
                  aria-label={`Role for ${m.email}`}
                  value={m.role}
                  onChange={(e) => changeRole(m, e.target.value as Role)}
                >
                  <option value="viewer">Viewer</option>
                  <option value="member">Member</option>
                  <option value="admin">Admin</option>
                </select>
              ) : (
                <span className={`badge role-${m.role}`} title={ROLE_HELP[m.role]}>
                  {m.role}
                </span>
              )}
              {(isAdmin || m.user_id === user?.id) && (
                <button className="ghost danger sm" onClick={() => remove(m)}>
                  {m.user_id === user?.id ? <LogOut size={14} /> : <UserMinus size={14} />}
                  {m.user_id === user?.id ? "Leave" : "Remove"}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      {isAdmin && invites.length > 0 && (
        <>
          <h2>Pending invites</h2>
          <ul className="list">
            {invites.map((i) => (
              <li key={i.id} className="list-item wrap">
                <span className="avatar">
                  <Mail size={15} />
                </span>
                <span className="grow">{i.email}</span>
                <span className={`badge role-${i.role}`}>{i.role}</span>
                <span className="muted small">expires {new Date(i.expires_at).toLocaleDateString()}</span>
                <button className="ghost danger sm" onClick={() => revoke(i)}>
                  <X size={14} /> Revoke
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
