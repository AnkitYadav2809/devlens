import {
  AlertTriangle, ArrowUp, Check, CheckCircle2, Circle, Copy, CornerDownRight, FileText, Lightbulb, ListChecks, Loader2, Lock, MessageSquare, PanelLeft, Plus, RotateCcw, Square, SquarePen, Trash2, Users, Volume2,
} from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { api, atLeast, type ChatEvent, type ChatMessage, type ChatStep, type Citation, type IssueLink, type Role } from "../api";
import { useScreenshotAttach } from "./ScreenshotAttach";
import { useSpokenAnswers, useVoiceInput } from "./Voice";
import { FixButton } from "./FixPullRequest";
import { IncidentButton } from "./IncidentButton";
import { IssueButton } from "./Issues";
import { useAuth } from "../auth";
import FeedbackButtons from "./FeedbackButtons";
import Redacted from "./Redacted";
import { Alert, Avatar, LogoMark } from "./ui";

// ---------- Steps ----------

type StepState = { state: "active" | "done"; detail: string | null };
type Steps = Partial<Record<ChatStep, StepState>>;

const STEP_ORDER: ChatStep[] = ["privacy", "search", "read", "write", "cite"];
const STEP_LABEL: Record<ChatStep, string> = {
  privacy: "Redacting secrets and personal data",
  search: "Searching project knowledge",
  read: "Reading sources",
  write: "Writing answer",
  cite: "Checking citations",
};
const STEP_HINT: Partial<Record<ChatStep, string>> = {
  read: "local models can take a moment",
};

function StepList({ steps, regenerate }: { steps: Steps; regenerate: boolean }) {
  const order = regenerate ? STEP_ORDER.filter((s) => s !== "privacy") : STEP_ORDER;
  return (
    <div className="steps" aria-live="polite">
      {order.map((step) => {
        const s = steps[step];
        const state = s?.state ?? "pending";
        const Icon = state === "done" ? CheckCircle2 : state === "active" ? Loader2 : Circle;
        const detail = s?.detail ?? (state === "active" ? STEP_HINT[step] : null);
        return (
          <div key={step} className={`step ${state}`}>
            <Icon size={15} className={state === "active" ? "spin" : undefined} />
            <span>
              {STEP_LABEL[step]}
              {detail && <span className="detail"> · {detail}</span>}
            </span>
          </div>
        );
      })}
    </div>
  );
}

// ---------- Typing effect ----------

/** Reveals text progressively, speeding up when it falls behind the stream. */
function useTypewriter(text: string, animate: boolean): [string, boolean] {
  const [shown, setShown] = useState(animate ? 0 : text.length);

  useEffect(() => {
    if (!animate) {
      setShown(text.length);
      return;
    }
    let frame = 0;
    const tick = () => {
      setShown((n) => (n >= text.length ? n : Math.min(text.length, n + Math.max(1, Math.ceil((text.length - n) / 30)))));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [text, animate]);

  let visible = text.slice(0, shown);
  // Never show half a redaction placeholder like "<PERS".
  const open = visible.lastIndexOf("<");
  if (open > visible.lastIndexOf(">") && /^<[A-Z0-9_]*$/.test(visible.slice(open))) {
    const close = text.indexOf(">", open);
    if (close !== -1) visible = text.slice(0, close + 1);
  }
  return [visible, shown < text.length];
}

// ---------- Lightweight markdown ----------

const INLINE = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[\d{1,2}\]|<[A-Z][A-Z0-9_]*>)/g;
const LIST_ITEM = /^\s*(?:([-*•])|(\d+)[.)])\s+(.*)$/;

function Inline({ text, cited, onCite }: { text: string; cited: Set<number>; onCite: (n: number) => void }) {
  return (
    <>
      {text.split(INLINE).map((part, i) => {
        if (i % 2 === 0) return part;
        if (part.startsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>;
        if (part.startsWith("`")) return <code key={i}>{part.slice(1, -1)}</code>;
        if (part.startsWith("[")) {
          const n = Number(part.slice(1, -1));
          return cited.has(n) ? (
            <button key={i} className="cite-mark" onClick={() => onCite(n)} aria-label={`Source ${n}`}>
              {n}
            </button>
          ) : null;
        }
        return <Redacted key={i} text={part} />;
      })}
    </>
  );
}

function Markdown({ text, cited, onCite }: { text: string; cited: Set<number>; onCite: (n: number) => void }) {
  const blocks: ReactNode[] = [];
  let para: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;

  const flush = () => {
    const key = blocks.length;
    if (para.length) {
      blocks.push(
        <p key={key}>
          {para.map((line, i) => (
            <span key={i}>
              {i > 0 && <br />}
              <Inline text={line} cited={cited} onCite={onCite} />
            </span>
          ))}
        </p>,
      );
      para = [];
    } else if (list) {
      const Tag = list.ordered ? "ol" : "ul";
      blocks.push(
        <Tag key={key}>
          {list.items.map((item, i) => (
            <li key={i}>
              <Inline text={item} cited={cited} onCite={onCite} />
            </li>
          ))}
        </Tag>,
      );
      list = null;
    }
  };

  for (const line of text.split("\n")) {
    const item = line.match(LIST_ITEM);
    if (!line.trim()) {
      flush();
    } else if (item) {
      if (para.length) flush();
      const ordered = Boolean(item[2]);
      if (list && list.ordered !== ordered) flush();
      list ??= { ordered, items: [] };
      list.items.push(item[3]);
    } else {
      if (list) flush();
      para.push(line.replace(/^#+\s*/, ""));
    }
  }
  flush();
  return <div className="answer">{blocks}</div>;
}

// ---------- Messages ----------

interface UiMessage extends ChatMessage {
  // Stable React key: the server id replaces the draft id when the answer is saved,
  // and remounting then would restart the typing effect.
  key?: string;
  live?: boolean; // still streaming
  animate?: boolean; // arrived in this session, so it types out
  steps?: Steps;
  regenerate?: boolean;
  elapsedMs?: number;
  redactions?: number;
  stopped?: boolean;
}

const QUICK_ACTIONS = [
  { label: "Explain simpler", icon: Lightbulb, prompt: "Explain your last answer in simpler terms." },
  {
    label: "Next steps",
    icon: ListChecks,
    prompt: "Based on your last answer, what concrete next steps should we take?",
  },
];

function AssistantMessage({
  projectId,
  message,
  isLast,
  busy,
  onAsk,
  onRegenerate,
  canFile,
  onSpeak,
  speaking = false,
}: {
  projectId: string;
  message: UiMessage;
  isLast: boolean;
  busy: boolean;
  onAsk: (q: string) => void;
  onRegenerate: () => void;
  /** Members and admins can file an issue from an answer. */
  canFile: boolean;
  /** Read the answer aloud, or stop if it's being read; absent when spoken answers aren't set up. */
  onSpeak?: () => void;
  /** This answer is being read aloud right now. */
  speaking?: boolean;
}) {
  const [issues, setIssues] = useState<IssueLink[]>([]);
  const [text, typing] = useTypewriter(message.content, Boolean(message.animate));
  const [openCite, setOpenCite] = useState<number | null>(null);
  const [copied, setCopied] = useState(false);
  const cited = new Set(message.citations.map((c) => c.n));
  const settled = !message.live && !typing;
  const source: Citation | undefined = message.citations.find((c) => c.n === openCite);

  const copy = async () => {
    await navigator.clipboard.writeText(message.content).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div className="msg">
      <LogoMark size={15} />
      <div className="msg-body">
        <div className="msg-meta">
          <strong>DevLens</strong>
          {message.stopped && <span className="badge warn">stopped</span>}
        </div>

        {message.steps &&
          (message.live ? (
            <StepList steps={message.steps} regenerate={Boolean(message.regenerate)} />
          ) : (
            <details className="steps-summary">
              <summary>
                <CheckCircle2 size={13} />
                {message.elapsedMs !== undefined && `Answered in ${Math.round(message.elapsedMs / 1000)}s · `}
                {message.steps.search?.detail ?? "Show steps"}
              </summary>
              <StepList steps={message.steps} regenerate={Boolean(message.regenerate)} />
            </details>
          ))}

        {(text || !message.live) && (
          <div>
            <Markdown
              text={text || (message.stopped ? "Stopped before answering." : "")}
              cited={cited}
              onCite={(n) => setOpenCite(openCite === n ? null : n)}
            />
            {(message.live || typing) && text && <span className="caret" />}
          </div>
        )}

        {settled && message.citations.length > 0 && (
          <div className="sources">
            {message.citations.map((c) => (
              <button
                key={c.n}
                className={`source-chip ${openCite === c.n ? "open" : ""}`}
                onClick={() => setOpenCite(openCite === c.n ? null : c.n)}
                title={c.title}
              >
                <b>{c.n}</b>
                <FileText size={13} />
                <span>{c.title}</span>
              </button>
            ))}
          </div>
        )}
        {settled && source && (
          <blockquote>
            <Redacted text={source.excerpt} />
            <cite>
              <FileText size={12} /> {source.title}
            </cite>
          </blockquote>
        )}

        {settled && (message.content || message.stopped) && (
          <div className="actions">
            {message.content && !message.id.startsWith("draft-") && (
              <FeedbackButtons
                projectId={projectId}
                targetType="chat_message"
                targetId={message.id}
                initial={message.feedback}
              />
            )}
            {message.content && (
              <button onClick={copy} aria-label="Copy answer">
                {copied ? <Check size={14} /> : <Copy size={14} />} {copied ? "Copied" : "Copy"}
              </button>
            )}
            {onSpeak && message.content && (
              <button
                onClick={onSpeak}
                className={speaking ? "speaking" : undefined}
                aria-pressed={speaking}
                aria-label={speaking ? "Stop reading aloud" : "Read answer aloud"}
              >
                {speaking ? (
                  <>
                    <Square size={12} /> Stop
                    <span className="sound-bars" aria-hidden="true">
                      <i />
                      <i />
                      <i />
                    </span>
                  </>
                ) : (
                  <>
                    <Volume2 size={14} /> Listen
                  </>
                )}
              </button>
            )}
            {canFile && message.content && !message.id.startsWith("draft-") && (
              <FixButton projectId={projectId} source={{ kind: "chat_message", id: message.id }} />
            )}
            {canFile && message.content && !message.id.startsWith("draft-") && (
              <IncidentButton projectId={projectId} kind="chat_message" refId={message.id} compact />
            )}
            {canFile && message.content && !message.id.startsWith("draft-") && (
              <IssueButton
                projectId={projectId}
                source={{ kind: "chat_message", id: message.id, item: -1 }}
                links={issues}
                onCreated={(l) => setIssues((ls) => [...ls, l])}
              />
            )}
            {isLast && (
              <button onClick={onRegenerate} disabled={busy}>
                <RotateCcw size={14} /> Regenerate
              </button>
            )}
            {isLast &&
              message.content &&
              QUICK_ACTIONS.map(({ label, icon: Icon, prompt }) => (
                <button key={label} onClick={() => onAsk(prompt)} disabled={busy}>
                  <Icon size={14} /> {label}
                </button>
              ))}
          </div>
        )}

        {settled && isLast && message.suggestions.length > 0 && (
          <div className="suggestions">
            <span className="suggestions-label">Suggested questions</span>
            {message.suggestions.map((q) => (
              <button key={q} className="suggestion" onClick={() => onAsk(q)} disabled={busy}>
                <CornerDownRight size={14} />
                <Redacted text={q} />
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function UserMessage({ message, email }: { message: UiMessage; email: string }) {
  return (
    <div className="msg user">
      <div className="user-side">
        <div className="bubble-user">
          <Redacted text={message.content} />
        </div>
        {Boolean(message.redactions) && (
          <span className="badge warn">
            {message.redactions} item{message.redactions === 1 ? "" : "s"} redacted before sending
          </span>
        )}
      </div>
      <Avatar label={email} small />
    </div>
  );
}

// ---------- Panel ----------

const STARTERS = [
  { icon: FileText, title: "Summarize this project", text: "The big picture from imported knowledge" },
  { icon: AlertTriangle, title: "What problems have been reported?", text: "Bugs, errors and incidents" },
  { icon: ListChecks, title: "What decisions were made, and why?", text: "Choices and their reasoning" },
  { icon: Users, title: "Who is working on what?", text: "Names stay redacted" },
];

export default function ChatPanel({
  projectId,
  projectName,
  role,
}: {
  projectId: string;
  projectName: string;
  role: Role;
}) {
  const { conversationId } = useParams();
  const navigate = useNavigate();
  const { user } = useAuth();
  const [conversations, setConversations] = useState<{ id: string; title: string }[]>([]);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const screenshot = useScreenshotAttach(projectId, (text) => {
    setInput((q) => (q.trim() ? `${q.trimEnd()}\n\n${text}` : text));
    textarea.current?.focus();
  });
  const [busy, setBusy] = useState(false);
  // Spoken answers: each redacted sentence is spoken as it arrives.
  const speech = useSpokenAnswers(projectId);
  // Voice input: a live transcript while talking, then a card to check it before it's sent.
  const voice = useVoiceInput(projectId, {
    onSend: (text) => send(input.trim() ? `${input.trimEnd()} ${text}` : text),
    onUse: (text) => {
      setInput((q) => (q.trim() ? `${q.trimEnd()} ${text}` : text));
      requestAnimationFrame(() => {
        const el = textarea.current;
        if (!el) return;
        el.focus();
        el.style.height = "auto";
        el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
      });
    },
    disabled: busy,
    // Starting to talk interrupts whatever is being said.
    onStart: speech.stop,
  });
  const [error, setError] = useState<string | null>(null);
  const [listOpen, setListOpen] = useState(false);
  // Set when this tab just created the conversation, so loading it doesn't wipe the live stream.
  const justCreated = useRef<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    api.listConversations(projectId).then(setConversations, (e) => setError(e.message));
  }, [projectId]);

  useEffect(() => {
    setError(null);
    setListOpen(false);
    if (!conversationId) {
      setMessages([]);
      return;
    }
    if (justCreated.current === conversationId) return;
    api.getConversation(projectId, conversationId).then(
      (c) => setMessages(c.messages),
      (e) => setError(e.message),
    );
  }, [projectId, conversationId]);

  // Follow the stream, unless the reader has scrolled up.
  useEffect(() => {
    const el = scroller.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 160) el.scrollTop = el.scrollHeight;
  }, [messages]);

  const update = (id: string, patch: (m: UiMessage) => UiMessage) =>
    setMessages((ms) => ms.map((m) => (m.id === id ? patch(m) : m)));

  async function consume(events: AsyncGenerator<ChatEvent>, draftId: string, userId?: string) {
    let finalId = draftId;
    for await (const ev of events) {
      if (ev.event === "status") {
        const { step, state, detail } = ev.data;
        update(finalId, (m) => ({ ...m, steps: { ...m.steps, [step]: { state, detail } } }));
      } else if (ev.event === "user_message" && userId) {
        // Show what was actually stored: the redacted version of the question.
        update(userId, (m) => ({ ...m, content: ev.data.content, redactions: ev.data.redactions }));
      } else if (ev.event === "token") {
        update(finalId, (m) => ({ ...m, content: m.content + ev.data.text }));
        speech.track(finalId);
        speech.feed(ev.data.text);
      } else if (ev.event === "done") {
        speech.finish();
        const { id, citations, suggestions, elapsed_ms } = ev.data;
        update(finalId, (m) => ({ ...m, id, citations, suggestions, elapsedMs: elapsed_ms, live: false }));
        speech.relabel(finalId, id);
        finalId = id;
      } else if (ev.event === "error") {
        speech.stop();
        setError(ev.data.detail);
        setMessages((ms) => ms.filter((m) => m.id !== finalId));
      }
    }
  }

  async function run(start: (signal: AbortSignal) => Promise<{ events: AsyncGenerator<ChatEvent>; draftId: string; userId?: string }>) {
    setError(null);
    setBusy(true);
    // A new question interrupts the previous answer's speech.
    speech.stop();
    const controller = new AbortController();
    abort.current = controller;
    let draftId: string | undefined;
    try {
      const started = await start(controller.signal);
      draftId = started.draftId;
      await consume(started.events, started.draftId, started.userId);
      api.listConversations(projectId).then(setConversations, () => {});
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        if (draftId) update(draftId, (m) => ({ ...m, live: false, stopped: true }));
      } else {
        setError((err as Error).message);
        if (draftId) setMessages((ms) => ms.filter((m) => m.id !== draftId));
      }
    } finally {
      abort.current = null;
      setBusy(false);
    }
  }

  const draft = (regenerate: boolean): UiMessage => {
    const id = `draft-${Date.now()}`;
    return {
      id,
      key: id,
      role: "assistant",
      content: "",
      citations: [],
      suggestions: [],
      created_at: "",
      live: true,
      animate: true,
      steps: {},
      regenerate,
    };
  };

  const send = (text: string) => {
    const content = text.trim();
    if (!content || busy) return;
    setInput("");
    if (textarea.current) textarea.current.style.height = "auto";
    run(async (signal) => {
      let id = conversationId;
      if (!id) {
        const created = await api.createConversation(projectId);
        id = created.id;
        justCreated.current = id;
        setConversations((cs) => [created, ...cs]);
        navigate(`/projects/${projectId}/chat/${id}`);
      }
      const answer = draft(false);
      const userId = `${answer.id}-u`;
      setMessages((ms) => [
        ...ms,
        { id: userId, key: userId, role: "user", content, citations: [], suggestions: [], created_at: "" },
        answer,
      ]);
      return { events: api.sendMessage(projectId, id, content, signal), draftId: answer.id, userId };
    });
  };

  const regenerate = () => {
    if (!conversationId || busy) return;
    run(async (signal) => {
      const answer = draft(true);
      setMessages((ms) => {
        const rest = ms[ms.length - 1]?.role === "assistant" ? ms.slice(0, -1) : ms;
        return [...rest, answer];
      });
      return { events: api.regenerate(projectId, conversationId, signal), draftId: answer.id };
    });
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    send(input);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // While recording, Enter finishes the recording instead (handled by the voice panel).
    if (e.key === "Enter" && !e.shiftKey && !voice.active) {
      e.preventDefault();
      send(input);
    }
  };

  const remove = async (c: { id: string; title: string }) => {
    if (!window.confirm(`Delete "${c.title}"?`)) return;
    try {
      await api.deleteConversation(projectId, c.id);
      setConversations((cs) => cs.filter((x) => x.id !== c.id));
      if (c.id === conversationId) navigate(`/projects/${projectId}/chat`);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const open = (id?: string) => {
    justCreated.current = null;
    navigate(`/projects/${projectId}/chat${id ? `/${id}` : ""}`);
  };

  const lastAssistant = messages.map((m) => m.role).lastIndexOf("assistant");

  return (
    <div className="chat">
      <div className="chat-toggle">
        <button className="secondary sm" onClick={() => setListOpen(!listOpen)}>
          <PanelLeft size={15} /> Chats
        </button>
        <button className="secondary sm" onClick={() => open()} disabled={busy}>
          <Plus size={15} /> New chat
        </button>
      </div>

      <aside className={listOpen ? "chat-list open" : "chat-list"}>
        <div className="chat-list-head">
          <strong>Chats</strong>
          <button className="chat-new" onClick={() => open()} disabled={busy} title="New chat">
            <SquarePen size={15} /> New
          </button>
        </div>
        {conversations.length > 0 ? (
          <ul>
            {conversations.map((c) => (
              <li key={c.id} className={c.id === conversationId ? "active" : ""}>
                <span className="chat-item-icon"><MessageSquare size={14} /></span>
                <button className="link left" disabled={busy} onClick={() => open(c.id)} title={c.title}>
                  {c.title}
                </button>
                <button className="icon-btn danger" aria-label={`Delete ${c.title}`} onClick={() => remove(c)}>
                  <Trash2 size={14} />
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="hint">No conversations yet.</p>
        )}
        <p className="hint chat-private"><Lock size={12} /> Your chats are private to you.</p>
      </aside>

      <section className="chat-main">
        <div className="chat-scroll" ref={scroller}>
          {messages.length === 0 ? (
            <div className="welcome">
              <span className="welcome-logo"><LogoMark size={30} /></span>
              <h1>Ask anything about {projectName}</h1>
              <p>
                Answers come only from this project's imported knowledge, with numbered sources. Secrets and personal
                data stay redacted.
              </p>
              <div className="starter-grid">
                {STARTERS.map(({ icon: Icon, title, text }, i) => (
                  <button key={title} className="starter" disabled={busy} onClick={() => send(title)}
                    style={{ ["--hue" as string]: [215, 18, 262, 160][i % 4] }}>
                    <span className="starter-icon"><Icon size={18} /></span>
                    {title}
                    <span>{text}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="chat-thread">
              {messages.map((m, i) =>
                m.role === "user" ? (
                  <UserMessage key={m.key ?? m.id} message={m} email={user?.email ?? ""} />
                ) : (
                  <AssistantMessage
                    key={m.key ?? m.id}
                    projectId={projectId}
                    message={m}
                    isLast={i === lastAssistant && i === messages.length - 1}
                    busy={busy}
                    onAsk={send}
                    onRegenerate={regenerate}
                    canFile={atLeast(role, "member")}
                    onSpeak={speech.available ? () => speech.toggleAnswer(m.content, m.id) : undefined}
                    speaking={speech.speakingId === m.id}
                  />
                ),
              )}
              {!busy && messages[messages.length - 1]?.role === "user" && (
                <div className="msg">
                  <LogoMark size={15} />
                  <div className="msg-body">
                    <p className="muted">This question doesn't have an answer yet.</p>
                    <div>
                      <button className="secondary sm" onClick={regenerate}>
                        <RotateCcw size={14} /> Get an answer
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="composer-wrap">
          {error && (
            <div className="composer-hint" style={{ textAlign: "left" }}>
              <Alert kind="error">{error}</Alert>
            </div>
          )}
          {screenshot.review}
          {voice.panel}
          <form className="composer" onSubmit={submit}>
            <textarea
              ref={textarea}
              rows={1}
              maxLength={4000}
              aria-label="Message"
              placeholder="Ask a question about this project…"
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                e.target.style.height = "auto";
                e.target.style.height = `${Math.min(e.target.scrollHeight, 200)}px`;
              }}
              onKeyDown={onKeyDown}
              onPaste={screenshot.onPaste}
              onDrop={screenshot.onDrop}
              onDragOver={screenshot.onDragOver}
            />
            {screenshot.button}
            {voice.button}
            {speech.toggle}
            {speech.speaking && !busy && (
              <button type="button" className="secondary" onClick={speech.stop} aria-label="Stop speaking" title="Stop speaking">
                <Square size={14} />
              </button>
            )}
            {busy ? (
              <button
                type="button"
                className="secondary"
                onClick={() => {
                  abort.current?.abort();
                  speech.stop();
                }}
                aria-label="Stop"
              >
                <Square size={16} />
              </button>
            ) : (
              <button type="submit" disabled={!input.trim()} aria-label="Send">
                <ArrowUp size={18} />
              </button>
            )}
          </form>
          <p className="composer-hint">
            Enter to send · Shift+Enter for a new line · Answers cite sources but aren't claim-verified; use Debug for
            verified root causes.
          </p>
        </div>
      </section>
    </div>
  );
}
