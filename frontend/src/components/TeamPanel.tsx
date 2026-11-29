import { Bot, Check, CheckCircle2, Circle, Hash, Loader2, Plus, Send, UserPlus, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { api, atLeast, type Role, type TeamChannel, type TeamMessage, type TeamTask } from "../api";
import { useAuth } from "../auth";
import Redacted from "./Redacted";
import { Alert } from "./ui";

type Member = { id: string; name: string; agent?: boolean };

function time(iso: string | null) {
  if (!iso) return "";
  const d = new Date(iso);
  const today = new Date().toDateString() === d.toDateString();
  return today ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : d.toLocaleString([], { dateStyle: "short", timeStyle: "short" });
}

/** Message text with @mentions highlighted and redactions marked. */
function Body({ text, members }: { text: string; members: Member[] }) {
  const names = members.map((m) => m.name).sort((a, b) => b.length - a.length);
  if (!names.length) return <Redacted text={text} />;
  const pattern = new RegExp(`(@(?:${names.map((n) => n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")}))`, "gi");
  return (
    <>
      {text.split(pattern).map((part, i) =>
        i % 2 === 1 ? (
          <span key={i} className={`mention ${part.toLowerCase() === "@devlens" ? "agent" : ""}`}>{part}</span>
        ) : (
          <Redacted key={i} text={part} />
        ),
      )}
    </>
  );
}

function ActionCard({ projectId, message, canAct }: { projectId: string; message: TeamMessage; canAct: boolean }) {
  const action = message.action!;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const decide = async (confirm: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await api.decideTeamAction(projectId, message.id, confirm);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={`team-action ${action.status}`}>
      <span className="team-action-summary">
        <Bot size={14} /> <Redacted text={action.summary} />
      </span>
      {action.status === "pending" ? (
        canAct ? (
          <span className="row" style={{ gap: "0.4rem" }}>
            <button className="ghost" disabled={busy} onClick={() => decide(false)}><X size={14} /> Cancel</button>
            <button disabled={busy} onClick={() => decide(true)}>
              {busy ? <Loader2 size={14} className="spin" /> : <Check size={14} />} Confirm
            </button>
          </span>
        ) : (
          <span className="hint">Waiting for a member to confirm</span>
        )
      ) : (
        <span className="hint">
          {action.status === "done" && (
            <>
              <CheckCircle2 size={13} /> {action.result?.text ?? "Done"}
              {action.result?.link && <> · <Link to={action.result.link}>Open</Link></>}
            </>
          )}
          {action.status === "cancelled" && "Cancelled"}
          {action.status === "running" && "Doing it…"}
          {action.status === "failed" && `Didn't work: ${action.result?.text ?? ""}`}
        </span>
      )}
      {error && <Alert kind="error">{error}</Alert>}
    </div>
  );
}

function AssignForm({ projectId, members, title, source, onDone }: {
  projectId: string; members: Member[]; title: string; source?: { kind: string; id: string }; onDone: () => void;
}) {
  const people = members.filter((m) => !m.agent);
  const [what, setWhat] = useState(title.slice(0, 300));
  const [who, setWho] = useState(people[0]?.id ?? "");
  const [due, setDue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    try {
      await api.createTask(projectId, { title: what, assignee_id: who || null, due_date: due || null,
        source_kind: source?.kind, source_id: source?.id });
      onDone();
    } catch (err) {
      setError((err as Error).message);
    }
  };
  return (
    <div className="team-assign stack">
      <input value={what} onChange={(e) => setWhat(e.target.value)} placeholder="What needs doing" maxLength={300} />
      <div className="row" style={{ gap: "0.4rem" }}>
        <select value={who} onChange={(e) => setWho(e.target.value)} aria-label="Assignee">
          {people.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
        </select>
        <input type="date" value={due} onChange={(e) => setDue(e.target.value)} aria-label="Due date" />
      </div>
      {error && <Alert kind="error">{error}</Alert>}
      <div className="row spread">
        <button className="ghost" onClick={onDone}>Cancel</button>
        <button onClick={save} disabled={what.trim().length < 3}><UserPlus size={14} /> Assign</button>
      </div>
    </div>
  );
}

function Tasks({ projectId, members, canEdit, me }: { projectId: string; members: Member[]; canEdit: boolean; me: string }) {
  const [scope, setScope] = useState<"mine" | "all">("mine");
  const [tasks, setTasks] = useState<TeamTask[]>([]);
  const [adding, setAdding] = useState(false);
  const load = useCallback(() => {
    api.tasks(projectId, scope === "mine").then(setTasks, () => {});
  }, [projectId, scope]);
  useEffect(load, [load]);
  // Live task changes arrive as window events from the panel's stream.
  useEffect(() => {
    const on = (e: Event) => {
      const t = (e as CustomEvent<TeamTask>).detail;
      if (scope === "mine" && t.assignee_id !== me) {
        setTasks((list) => list.filter((x) => x.id !== t.id));
        return;
      }
      setTasks((list) => (t.status === "done" ? list.filter((x) => x.id !== t.id) : [t, ...list.filter((x) => x.id !== t.id)]));
    };
    window.addEventListener("devlens-task", on);
    return () => window.removeEventListener("devlens-task", on);
  }, [scope, me]);

  const toggle = async (t: TeamTask) => {
    await api.updateTask(projectId, t.id, { status: t.status === "open" ? "done" : "open" }).catch(() => {});
  };
  return (
    <aside className="team-tasks stack">
      <div className="row spread">
        <h3>Tasks</h3>
        <div className="segmented small">
          <button className={scope === "mine" ? "on" : ""} onClick={() => setScope("mine")}>Mine</button>
          <button className={scope === "all" ? "on" : ""} onClick={() => setScope("all")}>All</button>
        </div>
      </div>
      {canEdit && !adding && <button className="secondary" onClick={() => setAdding(true)}><Plus size={14} /> Task</button>}
      {adding && <AssignForm projectId={projectId} members={members} title="" onDone={() => { setAdding(false); load(); }} />}
      {tasks.length === 0 ? (
        <p className="hint">{scope === "mine" ? "Nothing assigned to you." : "No open tasks."}</p>
      ) : (
        <ul className="team-task-list">
          {tasks.map((t) => (
            <li key={t.id} className={t.overdue ? "overdue" : ""}>
              <button className="icon-btn" aria-label={t.status === "open" ? "Mark done" : "Reopen"} onClick={() => toggle(t)} disabled={!canEdit}>
                {t.status === "done" ? <CheckCircle2 size={16} /> : <Circle size={16} />}
              </button>
              <span className="grow">
                <span className="team-task-title"><Redacted text={t.title} /></span>
                <span className="hint">
                  {scope === "all" && (t.assignee ?? "Unassigned")}
                  {t.due_date && `${scope === "all" ? " · " : ""}${t.overdue ? "overdue, " : "due "}${t.due_date}`}
                </span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}

/**
 * Team chat: channels, @mentions (which notify), @devlens for summaries, status and actions you
 * confirm, and tasks. Teammates' names stay readable; secrets and contact details are redacted.
 */
export default function TeamPanel({ projectId, role }: { projectId: string; role: Role }) {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const [channels, setChannels] = useState<TeamChannel[]>([]);
  const [channelId, setChannelId] = useState<string | null>(params.get("channel"));
  const [messages, setMessages] = useState<TeamMessage[]>([]);
  const [members, setMembers] = useState<Member[]>([]);
  const [text, setText] = useState("");
  const [mentions, setMentions] = useState<string[]>([]);
  const [picker, setPicker] = useState<{ query: string; at: number } | null>(null);
  const [assigning, setAssigning] = useState<TeamMessage | null>(null);
  const [newChannel, setNewChannel] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const current = useRef<string | null>(null);
  current.current = channelId;
  const canAct = atLeast(role, "member");

  useEffect(() => {
    api.teamMembers(projectId).then(setMembers, () => {});
    api.teamChannels(projectId).then((list) => {
      setChannels(list);
      setChannelId((id) => id ?? list[0]?.id ?? null);
    }, (e) => setError((e as Error).message));
  }, [projectId]);

  useEffect(() => {
    if (!channelId) return;
    setMessages([]);
    api.teamMessages(projectId, channelId).then(setMessages, (e) => setError((e as Error).message));
    setChannels((list) => list.map((c) => (c.id === channelId ? { ...c, unread: 0 } : c)));
    if (params.get("channel") !== channelId) setParams({ channel: channelId }, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, channelId]);

  // Live: messages, edits (action cards), new channels, tasks.
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    const follow = async () => {
      try {
        for await (const ev of api.teamStream(projectId, controller.signal)) {
          if (ev.event === "message") {
            if (ev.data.channel_id === current.current) {
              setMessages((list) => (list.some((m) => m.id === ev.data.id) ? list : [...list, ev.data]));
              api.readTeamChannel(projectId, ev.data.channel_id).catch(() => {});
            } else if (ev.data.user_id !== user?.id) {
              setChannels((list) => list.map((c) => (c.id === ev.data.channel_id ? { ...c, unread: c.unread + 1 } : c)));
            }
          } else if (ev.event === "message_updated") {
            setMessages((list) => list.map((m) => (m.id === ev.data.id ? ev.data : m)));
          } else if (ev.event === "channel") {
            setChannels((list) => (list.some((c) => c.id === ev.data.id) ? list : [...list, ev.data]));
          } else if (ev.event === "task") {
            window.dispatchEvent(new CustomEvent("devlens-task", { detail: ev.data }));
          }
        }
      } catch {
        /* dropped */
      }
      if (!controller.signal.aborted) timer = window.setTimeout(follow, 4000);
    };
    follow();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [projectId, user?.id]);

  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  const matches = useMemo(() => {
    if (!picker) return [];
    const q = picker.query.toLowerCase();
    return members.filter((m) => m.name.toLowerCase().includes(q)).slice(0, 6);
  }, [picker, members]);

  const onType = (value: string, caret: number) => {
    setText(value);
    const before = value.slice(0, caret);
    const m = before.match(/(?:^|\s)@([\w.-]{0,30})$/);
    setPicker(m ? { query: m[1], at: caret - m[1].length - 1 } : null);
  };

  const pick = (m: Member) => {
    if (!picker) return;
    const caret = box.current?.selectionStart ?? text.length;
    const next = `${text.slice(0, picker.at)}@${m.name} ${text.slice(caret)}`;
    setText(next);
    setMentions((list) => (list.includes(m.id) ? list : [...list, m.id]));
    setPicker(null);
    requestAnimationFrame(() => box.current?.focus());
  };

  const send = async () => {
    if (!channelId || !text.trim() || sending) return;
    // Keep only mentions still in the text; "@devlens" typed by hand counts too.
    const used = mentions.filter((id) => {
      const m = members.find((x) => x.id === id);
      return m && text.toLowerCase().includes(`@${m.name.toLowerCase()}`);
    });
    if (/(^|\s)@devlens\b/i.test(text) && !used.includes("devlens")) used.push("devlens");
    setSending(true);
    setError(null);
    try {
      const msg = await api.postTeamMessage(projectId, channelId, text.trim(), used);
      setMessages((list) => (list.some((m) => m.id === msg.id) ? list : [...list, msg]));
      setText("");
      setMentions([]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSending(false);
    }
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (picker && matches.length && (e.key === "Enter" || e.key === "Tab")) {
      e.preventDefault();
      pick(matches[0]);
    } else if (e.key === "Escape") {
      setPicker(null);
    } else if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const addChannel = async () => {
    if (!newChannel?.trim()) return;
    try {
      const c = await api.createTeamChannel(projectId, newChannel.trim());
      setChannels((list) => (list.some((x) => x.id === c.id) ? list : [...list, c]));
      setChannelId(c.id);
      setNewChannel(null);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const channel = channels.find((c) => c.id === channelId);
  const waitingForAgent = messages.length > 0 && messages[messages.length - 1].mentions.includes("devlens")
    && messages[messages.length - 1].user_id !== null;

  return (
    <div className="team">
      <nav className="team-channels" aria-label="Channels">
        <h3>Channels</h3>
        {channels.map((c) => (
          <button key={c.id} className={`team-channel ${c.id === channelId ? "on" : ""}`} onClick={() => setChannelId(c.id)}>
            <Hash size={14} /> <span className="grow">{c.name}</span>
            {c.unread > 0 && <span className="team-unread">{c.unread}</span>}
          </button>
        ))}
        {canAct && (newChannel === null ? (
          <button className="ghost small" onClick={() => setNewChannel("")}><Plus size={13} /> Channel</button>
        ) : (
          <div className="stack" style={{ gap: "0.3rem" }}>
            <input autoFocus value={newChannel} placeholder="e.g. deploys" onChange={(e) => setNewChannel(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") addChannel(); if (e.key === "Escape") setNewChannel(null); }} />
            <span className="hint">Enter to create</span>
          </div>
        ))}
      </nav>

      <section className="team-main">
        <header className="team-head">
          <strong><Hash size={15} /> {channel?.name ?? "…"}</strong>
          {channel?.topic && <span className="hint"> · <Redacted text={channel.topic} /></span>}
        </header>
        <div className="team-messages" ref={scroller}>
          {messages.length === 0 && (
            <p className="hint team-empty">
              No messages yet. Mention <span className="mention agent">@devlens</span> to ask for a summary, a status
              update, or to open an incident or assign someone (you confirm before anything changes).
            </p>
          )}
          {messages.map((m) => (
            <article key={m.id} className={`team-msg ${m.user_id === null ? "agent" : ""} ${m.user_id === user?.id ? "mine" : ""}`}>
              <div className="team-msg-head">
                <strong>{m.user_id === null ? <><Bot size={13} /> DevLens</> : m.author}</strong>
                <span className="hint">{time(m.created_at)}</span>
                {canAct && m.user_id !== null && (
                  <button className="link small team-msg-assign" onClick={() => setAssigning(m)}>
                    <UserPlus size={12} /> Assign
                  </button>
                )}
              </div>
              <div className="team-msg-body"><Body text={m.body} members={members} /></div>
              {m.action && <ActionCard projectId={projectId} message={m} canAct={canAct} />}
              {assigning?.id === m.id && (
                <AssignForm projectId={projectId} members={members} title={m.body} source={{ kind: "team_message", id: m.id }}
                  onDone={() => setAssigning(null)} />
              )}
            </article>
          ))}
          {waitingForAgent && (
            <p className="hint row" style={{ gap: "0.4rem" }}><Loader2 size={13} className="spin" /> DevLens is reading the conversation…</p>
          )}
        </div>
        {error && <Alert kind="error">{error}</Alert>}
        <div className="team-composer">
          {picker && matches.length > 0 && (
            <ul className="team-picker" role="listbox">
              {matches.map((m, i) => (
                <li key={m.id}>
                  <button className={i === 0 ? "on" : ""} onMouseDown={(e) => { e.preventDefault(); pick(m); }}>
                    {m.agent ? <><Bot size={13} /> devlens <span className="hint">· ask the agent</span></> : `@${m.name}`}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <textarea
            ref={box}
            rows={2}
            value={text}
            placeholder={`Message #${channel?.name ?? ""} · @ to mention someone, @devlens to ask the agent`}
            onChange={(e) => onType(e.target.value, e.target.selectionStart)}
            onKeyDown={onKey}
            maxLength={8000}
          />
          <button onClick={send} disabled={!text.trim() || sending} aria-label="Send">
            {sending ? <Loader2 size={16} className="spin" /> : <Send size={16} />}
          </button>
        </div>
        <p className="hint team-privacy">Secrets, emails and phone numbers are redacted before messages are stored. DevLens only ever reads a copy without names.</p>
      </section>

      <Tasks projectId={projectId} members={members} canEdit={canAct} me={user?.id ?? ""} />
    </div>
  );
}
