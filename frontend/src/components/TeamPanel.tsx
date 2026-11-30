import {
  ArrowDown, AtSign, Bot, Check, CheckCircle2, CornerUpLeft, Download, FileText, Hash, ListPlus, ListTodo, Loader2, MessageSquareText, Paperclip, Pencil, Plus, Send, ShieldCheck, Siren, SmilePlus, Trash2, X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type DragEvent, type KeyboardEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { api, atLeast, type Role, type TeamChannel, type TeamFile, type TeamMember, type TeamMessage } from "../api";
import { useAuth } from "../auth";
import { onLive } from "../live";
import Redacted from "./Redacted";
import TeamTasks, { NewTaskDialog, TaskDialog } from "./TeamTasks";
import { Alert, Avatar, hueOf } from "./ui";

const REACTIONS = ["👍", "✅", "👀", "🎉", "❤️", "😄"];
const MAX_FILES = 5;
const MAX_FILE_MB = 10;
const GROUP_MINUTES = 5;

function clock(iso: string | null) {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
}

function dayLabel(iso: string | null) {
  if (!iso) return "";
  const d = new Date(iso);
  const now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (d.toDateString() === now.toDateString()) return "Today";
  if (d.toDateString() === yesterday.toDateString()) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" });
}

function size(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Message text with @mentions highlighted and redactions marked. */
function Body({ text, members }: { text: string; members: TeamMember[] }) {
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

// Shared files need your sign-in, so they're fetched and shown from memory, once per file.
const fileBlobs = new Map<string, Promise<Blob>>();
function fileBlob(projectId: string, id: string) {
  if (!fileBlobs.has(id)) {
    const p = api.teamFile(projectId, id);
    p.catch(() => fileBlobs.delete(id));
    fileBlobs.set(id, p);
  }
  return fileBlobs.get(id)!;
}
const fileUrls = new Map<string, Promise<string>>();
function fileUrl(projectId: string, id: string) {
  if (!fileUrls.has(id)) {
    const p = fileBlob(projectId, id).then((blob) => URL.createObjectURL(blob));
    p.catch(() => fileUrls.delete(id));
    fileUrls.set(id, p);
  }
  return fileUrls.get(id)!;
}

const PREVIEW_BYTES = 256 * 1024;

function extension(name: string) {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toUpperCase().slice(0, 5) : "FILE";
}

function kindLabel(file: TeamFile) {
  if (file.content_type === "application/pdf") return "PDF document";
  if (file.content_type.startsWith("text/")) {
    const ext = extension(file.filename);
    return ({ MD: "Markdown", LOG: "Log file", TXT: "Text", JSON: "JSON", CSV: "CSV", YAML: "YAML", YML: "YAML" } as Record<string, string>)[ext]
      ?? `${ext} file`;
  }
  return `${extension(file.filename)} file`;
}

async function download(projectId: string, file: TeamFile) {
  const a = document.createElement("a");
  a.href = await fileUrl(projectId, file.id);
  a.download = file.filename;
  a.click();
}

/** A full-screen look at an image or a text file, over the chat. */
function Viewer({ projectId, file, src, text, onClose }: {
  projectId: string; file: TeamFile; src?: string; text?: string; onClose: () => void;
}) {
  useEffect(() => {
    const esc = (e: globalThis.KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);
  return (
    <div className="team-viewer" role="dialog" aria-modal="true" aria-label={file.filename} onClick={onClose}>
      <div className="team-viewer-bar" onClick={(e) => e.stopPropagation()}>
        <span className="grow team-file-name">{file.filename} <span className="hint">· {kindLabel(file)} · {size(file.size)}</span></span>
        <button className="secondary small" onClick={() => download(projectId, file)}><Download size={14} /> Download</button>
        <button className="icon-btn" aria-label="Close" onClick={onClose}><X size={18} /></button>
      </div>
      <div className="team-viewer-body" onClick={(e) => e.stopPropagation()}>
        {src ? <img src={src} alt={file.filename} /> : <pre className="team-viewer-text"><Redacted text={text ?? ""} /></pre>}
      </div>
    </div>
  );
}

function Attachment({ projectId, file }: { projectId: string; file: TeamFile }) {
  const image = file.content_type.startsWith("image/");
  const textual = file.content_type.startsWith("text/");
  const [src, setSrc] = useState<string | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (image) fileUrl(projectId, file.id).then(setSrc, () => setFailed(true));
    else if (textual && file.size <= PREVIEW_BYTES) fileBlob(projectId, file.id).then((b) => b.text()).then(setText, () => setFailed(true));
  }, [projectId, file.id, file.size, image, textual]);

  if (image) {
    return (
      <>
        <button className="team-image" onClick={() => src && setOpen(true)} title={`${file.filename} · ${size(file.size)}`}>
          {src ? <img src={src} alt={file.filename} onLoad={() => window.dispatchEvent(new Event("devlens-team-media"))} />
            : <span className="team-image-wait">{failed ? "Couldn't load the image" : <Loader2 size={16} className="spin" />}</span>}
        </button>
        {open && src && <Viewer projectId={projectId} file={file} src={src} onClose={() => setOpen(false)} />}
      </>
    );
  }

  const lines = text?.split("\n").filter((l) => l.trim()).slice(0, 5).join("\n");
  return (
    <div className={`team-file ${text !== null ? "with-preview" : ""}`}>
      <div className="team-file-head">
        <span className={`team-file-icon t-${extension(file.filename).toLowerCase()}`}>{extension(file.filename)}</span>
        <span className="grow team-file-meta">
          <span className="team-file-name" title={file.filename}>{file.filename}</span>
          <span className="hint">{failed ? "Couldn't load it" : `${kindLabel(file)} · ${size(file.size)}`}</span>
        </span>
        <button className="icon-btn" title="Download" aria-label={`Download ${file.filename}`} onClick={() => download(projectId, file).catch(() => setFailed(true))}>
          <Download size={15} />
        </button>
      </div>
      {lines && (
        <button className="team-file-preview" onClick={() => setOpen(true)} title="Open preview">
          <pre><Redacted text={lines} /></pre>
          <span className="team-file-open">Open preview</span>
        </button>
      )}
      {file.content_type === "application/pdf" && (
        <button className="link small team-file-pdf" onClick={async () => window.open(await fileUrl(projectId, file.id), "_blank", "noopener")}>
          <FileText size={13} /> Open PDF
        </button>
      )}
      {open && text !== null && <Viewer projectId={projectId} file={file} text={text} onClose={() => setOpen(false)} />}
    </div>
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

function Message({ projectId, m, compact, me, role, members, onReply, onTask, onError, onThread }: {
  projectId: string; m: TeamMessage; compact: boolean; me: string; role: Role; members: TeamMember[];
  onReply: (m: TeamMessage) => void; onTask: (m: TeamMessage) => void; onError: (text: string) => void;
  /** Open this message's thread (not given inside a thread). */
  onThread?: (m: TeamMessage) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(m.body);
  const [picking, setPicking] = useState(false);
  const mine = m.user_id === me;
  const names = useMemo(() => Object.fromEntries(members.map((x) => [x.id, x.id === me ? "You" : x.name])), [members, me]);

  const save = async () => {
    try {
      await api.editTeamMessage(projectId, m.id, draft);
      setEditing(false);
    } catch (err) {
      onError((err as Error).message);
    }
  };
  const remove = async () => {
    if (!window.confirm("Delete this message? Its files are deleted too.")) return;
    api.deleteTeamMessage(projectId, m.id).catch((err) => onError((err as Error).message));
  };
  const react = (emoji: string) => {
    setPicking(false);
    api.reactTeamMessage(projectId, m.id, emoji).catch((err) => onError((err as Error).message));
  };

  const side = mine ? "right" : "left";
  const head = !compact && (
    <div className="team-msg-head">
      {!mine && <strong>{m.user_id === null ? "DevLens" : m.author}</strong>}
      <span className="hint">{clock(m.created_at)}</span>
      {m.edited_at && m.user_id !== null && !m.deleted && <span className="hint">· edited</span>}
    </div>
  );
  const avatar = !mine && (
    <div className="team-msg-avatar">
      {!compact && (m.user_id === null ? <img className="avatar sm agent-logo" src="/logo.png" alt="" /> : <Avatar label={m.author} small />)}
    </div>
  );

  if (m.deleted) {
    return (
      <article className={`team-msg ${side} deleted ${compact ? "compact" : ""}`}>
        {avatar}
        <div className="team-msg-main">
          {head}
          <div className="team-bubble deleted">Message deleted</div>
        </div>
      </article>
    );
  }

  return (
    <article id={`msg-${m.id}`} className={`team-msg ${side} ${m.user_id === null ? "agent" : ""} ${compact ? "compact" : ""}`}
      style={{ ["--hue" as string]: hueOf(m.author) }}>
      {avatar}
      <div className="team-msg-main">
        {head}
        {(m.body || m.reply || editing) && (
          <div className={`team-bubble ${editing ? "editing" : ""}`}>
            {m.reply && (
              <a className="team-reply-quote" href={`#msg-${m.reply.id}`}>
                <span className="team-reply-author"><CornerUpLeft size={11} /> {m.reply.author}</span>
                <span className="team-reply-text"><Redacted text={m.reply.body} /></span>
              </a>
            )}
            {editing ? (
              <div className="team-edit stack">
                <textarea autoFocus rows={Math.min(8, draft.split("\n").length + 1)} value={draft} maxLength={8000}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") setEditing(false);
                    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); save(); }
                  }} />
                <span className="hint">Enter to save · Esc to cancel</span>
              </div>
            ) : (
              m.body && <div className="team-msg-body"><Body text={m.body} members={members} /></div>
            )}
          </div>
        )}
        {m.attachments.length > 0 && (
          <div className="team-files">
            {m.attachments.map((f) => <Attachment key={f.id} projectId={projectId} file={f} />)}
          </div>
        )}
        {m.action && <ActionCard projectId={projectId} message={m} canAct={atLeast(role, "member")} />}
        {Object.keys(m.reactions).length > 0 && (
          <div className="team-reactions">
            {Object.entries(m.reactions).map(([emoji, who]) => (
              <button key={emoji} className={`team-reaction ${who.includes(me) ? "on" : ""}`} onClick={() => react(emoji)}
                title={who.map((id) => names[id] ?? "Former member").join(", ")}>
                {emoji} {who.length}
              </button>
            ))}
          </div>
        )}
        {onThread && !m.thread_id && m.reply_count > 0 && (
          <button className="team-thread-link" onClick={() => onThread(m)}>
            <span className="team-thread-faces">
              {m.thread_people.slice(0, 3).map((uid) => {
                const person = members.find((x) => x.id === uid);
                return person ? <Avatar key={uid} label={person.name} small /> : null;
              })}
            </span>
            <strong>{m.reply_count} {m.reply_count === 1 ? "reply" : "replies"}</strong>
            <span className="hint">Last reply {m.last_reply_at ? clock(m.last_reply_at) : ""}</span>
          </button>
        )}
      </div>
      {!editing && (
        <div className="team-msg-tools" role="toolbar" aria-label="Message actions">
          <button className="icon-btn" title="React" aria-label="React" onClick={() => setPicking((p) => !p)}><SmilePlus size={15} /></button>
          <button className="icon-btn" title="Quote in a reply" aria-label="Quote in a reply" onClick={() => onReply(m)}><CornerUpLeft size={15} /></button>
          {onThread && !m.thread_id && (
            <button className="icon-btn" title="Reply in thread" aria-label="Reply in thread" onClick={() => onThread(m)}><MessageSquareText size={15} /></button>
          )}
          {atLeast(role, "member") && m.user_id !== null && (
            <button className="icon-btn" title="Make it a task" aria-label="Make it a task" onClick={() => onTask(m)}><ListPlus size={15} /></button>
          )}
          {mine && <button className="icon-btn" title="Edit" aria-label="Edit" onClick={() => { setDraft(m.body); setEditing(true); }}><Pencil size={15} /></button>}
          {(mine || role === "admin") && !(m.action && ["pending", "running"].includes(m.action.status)) && (
            <button className="icon-btn" title="Delete" aria-label="Delete" onClick={remove}><Trash2 size={15} /></button>
          )}
          {picking && (
            <span className="team-emoji-picker">
              {REACTIONS.map((e) => <button key={e} onClick={() => react(e)} aria-label={`React ${e}`}>{e}</button>)}
            </span>
          )}
        </div>
      )}
    </article>
  );
}

type Upload = { key: string; name: string; size: number; file?: TeamFile; error?: string };

/** Who's typing where: "channel:thread" → user id → until when. */
type Typing = Record<string, Record<string, number>>;

function typingLine(where: Record<string, number> | undefined, members: TeamMember[], me: string) {
  const now = Date.now();
  const who = Object.entries(where ?? {}).filter(([uid, until]) => uid !== me && until > now)
    .map(([uid]) => members.find((m) => m.id === uid)?.name).filter(Boolean) as string[];
  if (!who.length) return null;
  return `${who.length > 2 ? `${who.length} people are` : who.join(" and ") + (who.length > 1 ? " are" : " is")} typing…`;
}

/** Mentions in text typed by hand: "@Name" for anyone in the project, "@devlens" for the agent. */
function mentionsIn(text: string, members: TeamMember[]) {
  const lower = text.toLowerCase();
  const ids = members.filter((m) => !m.agent && lower.includes(`@${m.name.toLowerCase()}`)).map((m) => m.id);
  if (/(^|\s)@devlens\b/i.test(text)) ids.push("devlens");
  return ids;
}

/** A thread beside the channel: the message that started it, its replies, and a reply box. */
function ThreadPanel({ projectId, rootId, channelId, me, role, members, typing, onClose, onError }: {
  projectId: string; rootId: string; channelId: string; me: string; role: Role; members: TeamMember[];
  typing: Typing; onClose: () => void; onError: (text: string) => void;
}) {
  const [root, setRoot] = useState<TeamMessage | null>(null);
  const [items, setItems] = useState<TeamMessage[]>([]);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const lastTyping = useRef(0);

  useEffect(() => {
    setRoot(null);
    api.teamThread(projectId, rootId).then((t) => { setRoot(t.root); setItems(t.items); }, (e) => onError((e as Error).message));
  }, [projectId, rootId, onError]);

  // Live: replies and edits arrive through the panel's window events.
  useEffect(() => {
    const on = (e: Event) => {
      const { event, data } = (e as CustomEvent<{ event: string; data: TeamMessage }>).detail;
      if (data.id === rootId) setRoot(data);
      else if (data.thread_id === rootId) {
        setItems((list) => event === "message"
          ? (list.some((m) => m.id === data.id) ? list : [...list, data])
          : list.map((m) => (m.id === data.id ? data : m)));
      }
    };
    window.addEventListener("devlens-team-message", on);
    return () => window.removeEventListener("devlens-team-message", on);
  }, [rootId]);

  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [items.length]);

  const send = async () => {
    if (!text.trim() || sending) return;
    setSending(true);
    try {
      const msg = await api.postTeamMessage(projectId, channelId, { body: text.trim(), mentions: mentionsIn(text, members), thread_id: rootId });
      setItems((list) => (list.some((m) => m.id === msg.id) ? list : [...list, msg]));
      setText("");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setSending(false);
    }
  };

  const who = typingLine(typing[`${channelId}:${rootId}`], members, me);
  return (
    <aside className="team-thread">
      <header className="team-thread-head">
        <MessageSquareText size={17} />
        <strong className="grow">Thread</strong>
        <button className="icon-btn" aria-label="Close thread" onClick={onClose}><X size={17} /></button>
      </header>
      <div className="team-thread-body" ref={scroller}>
        {!root ? <p className="hint"><Loader2 size={14} className="spin" /> Loading…</p> : (
          <>
            <Message projectId={projectId} m={root} compact={false} me={me} role={role} members={members}
              onReply={() => {}} onTask={() => {}} onError={onError} />
            <div className="team-thread-count"><span>{items.length} {items.length === 1 ? "reply" : "replies"}</span></div>
            {items.map((m, i) => {
              const prev = items[i - 1];
              const compact = !!prev && prev.user_id === m.user_id
                && new Date(m.created_at ?? 0).getTime() - new Date(prev.created_at ?? 0).getTime() < GROUP_MINUTES * 60_000;
              return <Message key={m.id} projectId={projectId} m={m} compact={compact} me={me} role={role} members={members}
                onReply={() => {}} onTask={() => {}} onError={onError} />;
            })}
          </>
        )}
      </div>
      <div className="team-typing">{who}</div>
      <div className="team-composer thread">
        <textarea rows={2} value={text} placeholder="Reply in thread… (@devlens to ask the agent)"
          onChange={(e) => {
            setText(e.target.value);
            if (e.target.value.trim() && Date.now() - lastTyping.current > 3000) {
              lastTyping.current = Date.now();
              api.teamTyping(projectId, channelId, rootId).catch(() => {});
            }
          }}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} maxLength={8000} />
        <div className="team-composer-bar">
          <span className="hint team-composer-hint">Enter to send</span>
          <button className="team-send" onClick={send} disabled={!text.trim() || sending} aria-label="Send reply">
            {sending ? <Loader2 size={16} className="spin" /> : <Send size={16} />}
          </button>
        </div>
      </div>
    </aside>
  );
}

/** Slash commands: shortcuts to ask DevLens for the common things. */
const COMMANDS: { cmd: string; text: string; hint: string }[] = [
  { cmd: "/summary", text: "@devlens summarize this conversation: decisions, open questions and who's doing what", hint: "Summarize this conversation" },
  { cmd: "/tasks", text: "@devlens turn this conversation into tasks for the right people", hint: "Turn the conversation into tasks" },
  { cmd: "/changes", text: "@devlens what changed since yesterday?", hint: "What changed since yesterday" },
  { cmd: "/status", text: "@devlens give a status update on open incidents, fixes and tasks", hint: "Status of incidents, fixes and tasks" },
];

/**
 * Team chat: channels, replies, reactions, files, @mentions (which notify), @devlens for
 * summaries, status and actions you confirm, and tasks that whoever set them signs off.
 * Teammates' names and emails stay readable; secrets are redacted, and DevLens's model only
 * ever reads a copy without names or contact details.
 */
export default function TeamPanel({ projectId, projectName, role }: { projectId: string; projectName: string; role: Role }) {
  const { user } = useAuth();
  const me = user?.id ?? "";
  const [params, setParams] = useSearchParams();
  const [channels, setChannels] = useState<TeamChannel[]>([]);
  const [channelId, setChannelId] = useState<string | null>(params.get("channel"));
  const [messages, setMessages] = useState<TeamMessage[]>([]);
  const [more, setMore] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [readUpTo, setReadUpTo] = useState<string | null>(null);
  const [members, setMembers] = useState<TeamMember[]>([]);
  const [text, setText] = useState("");
  const [mentions, setMentions] = useState<string[]>([]);
  const [picker, setPicker] = useState<{ query: string; at: number } | null>(null);
  const [replyTo, setReplyTo] = useState<TeamMessage | null>(null);
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [dragging, setDragging] = useState(false);
  const [taskFrom, setTaskFrom] = useState<TeamMessage | null>(null);
  const [taskVersion, setTaskVersion] = useState(0);
  const [newChannel, setNewChannel] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [unseen, setUnseen] = useState(0);
  const [showTasks, setShowTasks] = useState(() => window.innerWidth > 1200);
  const [online, setOnline] = useState<Set<string>>(new Set());
  const [typing, setTyping] = useState<Typing>({});
  const [, setTick] = useState(0);
  const lastTyping = useRef(0);
  const shownChannel = useRef<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const current = useRef<string | null>(null);
  const stick = useRef(true);
  current.current = channelId;
  const openTask = params.get("task");
  const threadId = params.get("thread");
  const canAct = atLeast(role, "member");

  const setParam = useCallback((key: string, value: string | null) => {
    setParams((p) => {
      const next = new URLSearchParams(p);
      if (value) next.set(key, value);
      else next.delete(key);
      return next;
    }, { replace: true });
  }, [setParams]);

  const nearBottom = () => {
    const el = scroller.current;
    return !el || el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  };
  const toBottom = () => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
    setUnseen(0);
  };

  const loadChannels = useCallback(() => {
    api.teamChannels(projectId).then((list) => {
      setChannels(list.map((c) => (c.id === current.current ? { ...c, unread: 0 } : c)));
      setChannelId((id) => id ?? list[0]?.id ?? null);
    }, (e) => setError((e as Error).message));
  }, [projectId]);

  useEffect(() => {
    api.teamMembers(projectId).then(setMembers, () => {});
    loadChannels();
  }, [projectId, loadChannels]);

  // Follow a link to another channel (a mention notification) while already here.
  useEffect(() => {
    const wanted = params.get("channel");
    if (wanted && wanted !== channelId) setChannelId(wanted);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);

  const loadLatest = useCallback((id: string, merge: boolean) => {
    api.teamMessages(projectId, id).then((page) => {
      if (current.current !== id) return;
      stick.current = !merge || nearBottom();
      setMessages((list) => {
        if (!merge) return page.items;
        const byId = new Map(list.map((m) => [m.id, m]));
        page.items.forEach((m) => byId.set(m.id, m));
        return [...byId.values()].sort((a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? ""));
      });
      if (!merge) setMore(page.more);
    }, (e) => setError((e as Error).message));
  }, [projectId]);

  useEffect(() => {
    if (!channelId) return;
    setMessages([]);
    setMore(false);
    setReplyTo(null);
    setUnseen(0);
    // Where "new messages" start: what you'd read before opening the channel.
    setChannels((list) => {
      setReadUpTo(list.find((c) => c.id === channelId)?.last_read_at ?? null);
      return list.map((c) => (c.id === channelId ? { ...c, unread: 0 } : c));
    });
    loadLatest(channelId, false);
    if (params.get("channel") !== channelId) setParam("channel", channelId);
    // A thread belongs to its channel: leaving the channel closes it (a link can open both at once).
    if (shownChannel.current && shownChannel.current !== channelId) setParam("thread", null);
    shownChannel.current = channelId;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, channelId]);

  // Live: messages, edits, reactions, deletes, new channels, tasks. Each (re)connect starts with
  // "ready": reload then, so nothing sent while the connection was down is missed.
  useEffect(() => {
    let first = true;
    return onLive((ev) => {
      if (ev.event === "ready") {
        api.presence(projectId).then((ids) => setOnline(new Set(ids)), () => {});
        if (!first) {
          loadChannels();
          if (current.current) loadLatest(current.current, true);
          setTaskVersion((v) => v + 1);
        }
        first = false;
      } else if (ev.event === "typing") {
        const key = `${ev.data.channel_id}:${ev.data.thread_id ?? ""}`;
        setTyping((t) => ({ ...t, [key]: { ...(t[key] ?? {}), [ev.data.user_id]: Date.now() + 4500 } }));
      } else if (ev.event === "message" && ev.data.thread_id) {
        window.dispatchEvent(new CustomEvent("devlens-team-message", { detail: ev }));
        const key = `${ev.data.channel_id}:${ev.data.thread_id}`;
        if (ev.data.user_id) setTyping((t) => ({ ...t, [key]: { ...(t[key] ?? {}), [ev.data.user_id!]: 0 } }));
      } else if (ev.event === "message") {
        const key = `${ev.data.channel_id}:`;
        if (ev.data.user_id) setTyping((t) => ({ ...t, [key]: { ...(t[key] ?? {}), [ev.data.user_id!]: 0 } }));
        if (ev.data.channel_id === current.current) {
          stick.current = nearBottom() || ev.data.user_id === me;
          if (!stick.current) setUnseen((n) => n + 1);
          setMessages((list) => (list.some((m) => m.id === ev.data.id) ? list : [...list, ev.data]));
          if (document.visibilityState === "visible") api.readTeamChannel(projectId, ev.data.channel_id).catch(() => {});
        } else if (ev.data.user_id !== me) {
          setChannels((list) => list.map((c) => (c.id === ev.data.channel_id ? { ...c, unread: c.unread + 1 } : c)));
        }
      } else if (ev.event === "message_updated") {
        window.dispatchEvent(new CustomEvent("devlens-team-message", { detail: ev }));
        stick.current = false;
        setMessages((list) => list.map((m) => (m.id === ev.data.id ? ev.data : m)));
      } else if (ev.event === "channel") {
        setChannels((list) => (list.some((c) => c.id === ev.data.id) ? list : [...list, ev.data]));
      } else if (ev.event === "task") {
        setTaskVersion((v) => v + 1);
      }
    }, projectId);
  }, [projectId, me, loadChannels, loadLatest]);

  // Who's around: refreshed every half minute; typing indicators fade on their own.
  useEffect(() => {
    const load = () => api.presence(projectId).then((ids) => setOnline(new Set(ids)), () => {});
    const timer = window.setInterval(load, 30_000);
    const fade = window.setInterval(() => setTick((n) => n + 1), 2000);
    return () => { window.clearInterval(timer); window.clearInterval(fade); };
  }, [projectId]);

  // Keep to the bottom when you're there (or just sent something); otherwise leave your place.
  useEffect(() => {
    if (stick.current) toBottom();
  }, [messages]);
  // Images arrive after the text and push it up: follow them down if we were at the bottom.
  useEffect(() => {
    const on = () => stick.current && toBottom();
    window.addEventListener("devlens-team-media", on);
    return () => window.removeEventListener("devlens-team-media", on);
  }, []);

  const loadOlder = async () => {
    if (!channelId || !messages.length || loadingOlder) return;
    setLoadingOlder(true);
    const el = scroller.current;
    const before = el ? el.scrollHeight - el.scrollTop : 0;
    try {
      const page = await api.teamMessages(projectId, channelId, messages[0].id);
      stick.current = false;
      setMessages((list) => [...page.items.filter((m) => !list.some((x) => x.id === m.id)), ...list]);
      setMore(page.more);
      requestAnimationFrame(() => { if (el) el.scrollTop = el.scrollHeight - before; });
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoadingOlder(false);
    }
  };

  const matches = useMemo(() => {
    if (!picker) return [];
    const q = picker.query.toLowerCase();
    return members.filter((m) => m.id !== me && (m.name.toLowerCase().includes(q) || m.email?.toLowerCase().includes(q))).slice(0, 6);
  }, [picker, members, me]);

  const onType = (value: string, caret: number) => {
    setText(value);
    if (value.trim() && channelId && Date.now() - lastTyping.current > 3000) {
      lastTyping.current = Date.now();
      api.teamTyping(projectId, channelId).catch(() => {});
    }
    const before = value.slice(0, caret);
    const m = before.match(/(?:^|\s)@([\w.-]{0,30})$/);
    setPicker(m ? { query: m[1], at: caret - m[1].length - 1 } : null);
  };

  const pick = (m: TeamMember) => {
    if (!picker) return;
    const caret = box.current?.selectionStart ?? text.length;
    const next = `${text.slice(0, picker.at)}@${m.name} ${text.slice(caret)}`;
    setText(next);
    setMentions((list) => (list.includes(m.id) ? list : [...list, m.id]));
    setPicker(null);
    requestAnimationFrame(() => box.current?.focus());
  };

  const addFiles = (files: FileList | File[]) => {
    if (!channelId) return;
    const list = Array.from(files);
    const room = MAX_FILES - uploads.length;
    if (list.length > room) setError(`Attach at most ${MAX_FILES} files to a message.`);
    list.slice(0, Math.max(0, room)).forEach((file) => {
      const key = `${file.name}-${file.size}-${Math.random()}`;
      if (file.size > MAX_FILE_MB * 1024 * 1024) {
        setUploads((u) => [...u, { key, name: file.name, size: file.size, error: `Over ${MAX_FILE_MB} MB` }]);
        return;
      }
      setUploads((u) => [...u, { key, name: file.name || "pasted image", size: file.size }]);
      api.uploadTeamFile(projectId, channelId, file).then(
        (f) => setUploads((u) => u.map((x) => (x.key === key ? { ...x, file: f } : x))),
        (err) => setUploads((u) => u.map((x) => (x.key === key ? { ...x, error: (err as Error).message } : x))),
      );
    });
  };

  const uploading = uploads.some((u) => !u.file && !u.error);
  const ready = uploads.filter((u) => u.file).map((u) => u.file!.id);

  const send = async () => {
    if (!channelId || (!text.trim() && !ready.length) || sending || uploading) return;
    // Keep only mentions still in the text; "@devlens" typed by hand counts too.
    const used = mentions.filter((id) => {
      const m = members.find((x) => x.id === id);
      return m && text.toLowerCase().includes(`@${m.name.toLowerCase()}`);
    });
    if (/(^|\s)@devlens\b/i.test(text) && !used.includes("devlens")) used.push("devlens");
    setSending(true);
    setError(null);
    try {
      const msg = await api.postTeamMessage(projectId, channelId, {
        body: text.trim(), mentions: used, reply_to: replyTo?.id ?? null, attachment_ids: ready,
      });
      stick.current = true;
      setMessages((list) => (list.some((m) => m.id === msg.id) ? list : [...list, msg]));
      setText("");
      setMentions([]);
      setReplyTo(null);
      setUploads([]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSending(false);
    }
  };

  const slash = /^\/\w*$/.test(text) ? COMMANDS.filter((c) => c.cmd.startsWith(text.toLowerCase())) : [];
  const runCommand = (c: (typeof COMMANDS)[number]) => {
    setText(c.text);
    requestAnimationFrame(() => box.current?.focus());
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (slash.length && (e.key === "Enter" || e.key === "Tab")) {
      e.preventDefault();
      runCommand(slash[0]);
    } else if (picker && matches.length && (e.key === "Enter" || e.key === "Tab")) {
      e.preventDefault();
      pick(matches[0]);
    } else if (e.key === "Escape") {
      setPicker(null);
      setReplyTo(null);
    } else if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const onPaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(e.clipboardData.files);
    if (files.length) {
      e.preventDefault();
      addFiles(files);
    }
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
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

  const openDm = async (userId: string) => {
    try {
      const c = await api.openDm(projectId, userId);
      setChannels((list) => (list.some((x) => x.id === c.id) ? list : [...list, c]));
      setChannelId(c.id);
    } catch (err) {
      setError((err as Error).message);
    }
  };
  const openThread = (m: TeamMessage) => setParam("thread", m.id);

  const channel = channels.find((c) => c.id === channelId);
  const isDm = channel?.kind === "dm";
  const dmPerson = isDm ? members.find((m) => m.id === channel?.dm_with) : undefined;
  const rooms = channels.filter((c) => c.kind === "channel" && !c.incident_id);
  const incidentRooms = channels.filter((c) => c.kind === "channel" && c.incident_id);
  const dms = channels.filter((c) => c.kind === "dm");
  const typingHere = typingLine(typing[`${channelId}:`], members, me);
  const dot = (uid: string | null | undefined) => uid && online.has(uid) ? <span className="presence on" title="Online" /> : <span className="presence" title="Away" />;
  const last = messages[messages.length - 1];
  const waitingForAgent = !!last && last.mentions.includes("devlens") && last.user_id !== null;
  const firstUnread = readUpTo ? messages.find((m) => m.user_id !== me && (m.created_at ?? "") > readUpTo)?.id : undefined;

  const people = members.filter((m) => !m.agent);
  const insert = (snippet: string) => {
    const el = box.current;
    const at = el?.selectionStart ?? text.length;
    const before = text.slice(0, at);
    const pad = before && !/\s$/.test(before) ? " " : "";
    const next = `${before}${pad}${snippet}${text.slice(at)}`;
    onType(next, at + pad.length + snippet.length);
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(at + pad.length + snippet.length, at + pad.length + snippet.length);
    });
  };

  return (
    <div className={`team ${showTasks || threadId ? "" : "no-tasks"}`}>
      <nav className="team-channels" aria-label="Channels">
        <div className="team-workspace">
          <strong>{projectName}</strong>
          <span>{people.length} {people.length === 1 ? "person" : "people"}</span>
        </div>
        <div className="team-section">
          <span>Channels</span>
          {canAct && (
            <button className="icon-btn" title="New channel" aria-label="New channel" onClick={() => setNewChannel("")}><Plus size={15} /></button>
          )}
        </div>
        {rooms.map((c) => (
          <button key={c.id} className={`team-channel ${c.id === channelId ? "on" : ""} ${c.unread ? "has-unread" : ""}`}
            onClick={() => setChannelId(c.id)}>
            <Hash size={15} /> <span className="grow">{c.name}</span>
            {c.unread > 0 && <span className="team-unread">{c.unread}</span>}
          </button>
        ))}
        {newChannel !== null && (
          <div className="team-new-channel">
            <Hash size={15} />
            <input autoFocus value={newChannel} placeholder="new-channel" onChange={(e) => setNewChannel(e.target.value)}
              onBlur={() => !newChannel.trim() && setNewChannel(null)}
              onKeyDown={(e) => { if (e.key === "Enter") addChannel(); if (e.key === "Escape") setNewChannel(null); }} />
          </div>
        )}
        {incidentRooms.length > 0 && (
          <>
            <div className="team-section"><span>Incident rooms</span></div>
            {incidentRooms.map((c) => (
              <button key={c.id} className={`team-channel incident ${c.id === channelId ? "on" : ""} ${c.unread ? "has-unread" : ""}`}
                onClick={() => setChannelId(c.id)}>
                <Siren size={15} /> <span className="grow">{c.name}</span>
                {c.unread > 0 && <span className="team-unread">{c.unread}</span>}
              </button>
            ))}
          </>
        )}
        <div className="team-section"><span>Direct messages</span></div>
        {dms.map((c) => (
          <button key={c.id} className={`team-channel dm ${c.id === channelId ? "on" : ""} ${c.unread ? "has-unread" : ""}`}
            onClick={() => setChannelId(c.id)}>
            <span className="avatar-wrap"><Avatar label={c.name} small />{dot(c.dm_with)}</span>
            <span className="grow">{c.name}</span>
            {c.unread > 0 && <span className="team-unread">{c.unread}</span>}
          </button>
        ))}
        {dms.length === 0 && <p className="hint team-dm-hint">Pick someone below to message them directly.</p>}
        <div className="team-section"><span>People</span><span className="team-online">{online.size} online</span></div>
        <ul className="team-people">
          {people.map((m) => (
            <li key={m.id} title={m.id === me ? m.email : `Message ${m.name} · ${m.email ?? ""}`}>
              <button className="team-person" onClick={() => m.id !== me && openDm(m.id)} disabled={m.id === me}>
                <span className="avatar-wrap"><Avatar label={m.name} small />{dot(m.id === me ? me : m.id)}</span>
                <span className="grow">{m.name}{m.id === me && <span className="hint"> you</span>}</span>
                {m.role === "admin" && <span className="team-role">admin</span>}
              </button>
            </li>
          ))}
          <li className="team-agent-row" title="Mention @devlens in any channel">
            <img className="avatar sm agent-logo" src="/logo.png" alt="" /> <span className="grow">DevLens</span>
            <span className="team-role agent">agent</span>
          </li>
        </ul>
      </nav>

      <section className={`team-main ${dragging ? "dragging" : ""}`}
        onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setDragging(true); } }}
        onDragLeave={(e) => { if (e.currentTarget === e.target) setDragging(false); }}
        onDrop={onDrop}>
        <header className="team-head">
          {isDm ? (
            <span className="avatar-wrap lg"><Avatar label={channel?.name ?? "?"} />{dot(channel?.dm_with)}</span>
          ) : (
            <span className={`team-head-icon ${channel?.incident_id ? "incident" : ""}`}>{channel?.incident_id ? <Siren size={18} /> : <Hash size={18} />}</span>
          )}
          <div className="team-head-text">
            <strong>{channel?.name ?? "…"}</strong>
            {isDm ? <span className="hint">{channel?.dm_with && online.has(channel.dm_with) ? "Online" : "Away"} · only the two of you see this</span>
              : channel?.topic && <span className="hint"><Redacted text={channel.topic} /></span>}
            {channel?.incident_id && <Link className="small" to={`../incidents/${channel.incident_id}`}>Open the incident timeline</Link>}
          </div>
          <div className="team-stack" title={people.map((p) => p.name).join(", ")}>
            {people.slice(0, 4).map((p) => <Avatar key={p.id} label={p.name} small />)}
            {people.length > 4 && <span className="team-stack-more">+{people.length - 4}</span>}
          </div>
          <button className={`secondary small ${showTasks ? "on" : ""}`} onClick={() => setShowTasks((v) => !v)} aria-pressed={showTasks}>
            <ListTodo size={15} /> Tasks
          </button>
        </header>
        <div className="team-messages" ref={scroller} onScroll={() => {
          stick.current = nearBottom();
          if (stick.current && unseen) setUnseen(0);
        }}>
          {more && (
            <button className="ghost small team-older" onClick={loadOlder} disabled={loadingOlder}>
              {loadingOlder ? <Loader2 size={13} className="spin" /> : null} Load earlier messages
            </button>
          )}
          {messages.length === 0 && !more && (
            <div className="team-welcome">
              {isDm ? <Avatar label={channel?.name ?? "?"} /> : <span className="team-welcome-icon"><Hash size={30} /></span>}
              <h2>{isDm ? `This is your conversation with ${dmPerson?.name ?? channel?.name}` : `Welcome to #${channel?.name ?? "general"}`}</h2>
              <p>{isDm ? "Only the two of you can see it. Share an update or a file, or ask DevLens."
                : "This is the start of the channel. Share an update or a file, mention a teammate, or ask DevLens."}</p>
              <div className="team-welcome-tips">
                <button className="team-tip" onClick={() => insert("@")}><AtSign size={16} /> Mention a teammate</button>
                <button className="team-tip" onClick={() => fileInput.current?.click()}><Paperclip size={16} /> Share a file</button>
                <button className="team-tip agent" onClick={() => insert("@devlens summarize what's going on")}>
                  <Bot size={16} /> Ask DevLens for a summary
                </button>
              </div>
            </div>
          )}
          {messages.map((m, i) => {
            const prev = messages[i - 1];
            const newDay = !prev || dayLabel(prev.created_at) !== dayLabel(m.created_at);
            const compact = !newDay && !!prev && prev.user_id === m.user_id && !m.reply && !prev.deleted && !m.action
              && new Date(m.created_at ?? 0).getTime() - new Date(prev.created_at ?? 0).getTime() < GROUP_MINUTES * 60_000;
            return (
              <div key={m.id}>
                {newDay && <div className="team-day"><span>{dayLabel(m.created_at)}</span></div>}
                {m.id === firstUnread && <div className="team-new"><span>New</span></div>}
                <Message projectId={projectId} m={m} compact={compact} me={me} role={role} members={members}
                  onReply={(x) => { setReplyTo(x); box.current?.focus(); }} onTask={setTaskFrom} onError={setError}
                  onThread={openThread} />
              </div>
            );
          })}
          {waitingForAgent && (
            <p className="hint row" style={{ gap: "0.4rem" }}><Loader2 size={13} className="spin" /> DevLens is reading the conversation…</p>
          )}
        </div>
        <div className="team-typing">{typingHere}</div>
        {unseen > 0 && (
          <button className="team-unseen" onClick={toBottom}><ArrowDown size={14} /> {unseen} new message{unseen > 1 ? "s" : ""}</button>
        )}
        {error && <div className="team-error"><Alert kind="error">{error}</Alert><button className="icon-btn" aria-label="Dismiss" onClick={() => setError(null)}><X size={14} /></button></div>}
        {replyTo && (
          <div className="team-replying">
            <CornerUpLeft size={13} /> Replying to <strong>{replyTo.author}</strong>
            <span className="grow team-replying-text"><Redacted text={replyTo.body || "a file"} /></span>
            <button className="icon-btn" aria-label="Cancel reply" onClick={() => setReplyTo(null)}><X size={14} /></button>
          </div>
        )}
        {uploads.length > 0 && (
          <div className="team-uploads">
            {uploads.map((u) => (
              <span key={u.key} className={`team-upload ${u.error ? "failed" : ""}`} title={u.error}>
                {!u.file && !u.error ? <Loader2 size={13} className="spin" /> : <FileText size={13} />}
                <span className="team-upload-name">{u.name}</span>
                <span className="hint">{u.error ?? size(u.size)}</span>
                <button className="icon-btn" aria-label={`Remove ${u.name}`} onClick={() => setUploads((list) => list.filter((x) => x.key !== u.key))}>
                  <X size={12} />
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="team-composer">
          {slash.length > 0 && (
            <ul className="team-picker" role="listbox">
              {slash.map((c, i) => (
                <li key={c.cmd}>
                  <button className={i === 0 ? "on" : ""} onMouseDown={(e) => { e.preventDefault(); runCommand(c); }}>
                    <Bot size={13} /> <strong>{c.cmd}</strong> <span className="hint">{c.hint}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {picker && matches.length > 0 && (
            <ul className="team-picker" role="listbox">
              {matches.map((m, i) => (
                <li key={m.id}>
                  <button className={i === 0 ? "on" : ""} onMouseDown={(e) => { e.preventDefault(); pick(m); }}>
                    {m.agent ? <><Bot size={13} /> devlens <span className="hint">· ask the agent</span></> : <>@{m.name} <span className="hint">{m.email}</span></>}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <input ref={fileInput} type="file" multiple hidden onChange={(e) => { if (e.target.files) addFiles(e.target.files); e.target.value = ""; }} />
          <textarea
            ref={box}
            rows={2}
            value={text}
            placeholder={isDm ? `Message ${channel?.name ?? ""}` : `Message #${channel?.name ?? ""} · type / for DevLens commands`}
            onChange={(e) => onType(e.target.value, e.target.selectionStart)}
            onKeyDown={onKey}
            onPaste={onPaste}
            maxLength={8000}
          />
          <div className="team-composer-bar">
            <button className="icon-btn" aria-label="Attach files" title={`Attach files (up to ${MAX_FILES}, ${MAX_FILE_MB} MB each)`}
              onClick={() => fileInput.current?.click()} disabled={uploads.length >= MAX_FILES}>
              <Paperclip size={17} />
            </button>
            <button className="icon-btn" aria-label="Mention someone" title="Mention someone" onClick={() => insert("@")}>
              <AtSign size={17} />
            </button>
            <button className="team-ask" title="Ask DevLens" onClick={() => insert("@devlens ")}>
              <Bot size={15} /> Ask DevLens
            </button>
            <span className="hint team-composer-hint">Enter to send · Shift+Enter for a new line</span>
            <button className="team-send" onClick={send} disabled={(!text.trim() && !ready.length) || sending || uploading} aria-label="Send">
              {sending ? <Loader2 size={16} className="spin" /> : <Send size={16} />}
            </button>
          </div>
        </div>
        <p className="hint team-privacy">
          <ShieldCheck size={12} /> Only this project's people see this chat. Secrets are redacted; DevLens's model reads a
          copy without names or contact details, and never your files.
        </p>
      </section>

      {threadId && channelId ? (
        <ThreadPanel projectId={projectId} rootId={threadId} channelId={channelId} me={me} role={role} members={members}
          typing={typing} onClose={() => setParam("thread", null)} onError={setError} />
      ) : showTasks && (
        <TeamTasks projectId={projectId} role={role} me={me} members={members} version={taskVersion}
          onOpen={(id) => setParam("task", id)} />
      )}

      {openTask && (
        <TaskDialog projectId={projectId} taskId={openTask} role={role} me={me} members={members} version={taskVersion}
          onClose={() => setParam("task", null)} />
      )}
      {taskFrom && (
        <NewTaskDialog projectId={projectId} role={role} me={me} members={members} title={taskFrom.body}
          source={{ kind: "team_message", id: taskFrom.id }} onClose={() => setTaskFrom(null)}
          onCreated={(t) => { setTaskVersion((v) => v + 1); setParam("task", t.id); }} />
      )}
    </div>
  );
}
