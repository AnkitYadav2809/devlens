import { ArrowLeft, ArrowRight, X } from "lucide-react";
import { useEffect, useLayoutEffect, useState } from "react";

const KEY = "devlens.tour.v1";

const STEPS: { target: string; title: string; text: string }[] = [
  { target: ".sidebar-project", title: "Your project", text: "Everything here belongs to this project. Click to switch to another one." },
  { target: '.sidebar .nav a[href$="/chat"]', title: "Chat", text: "Ask about your team's chats, logs and docs. Every answer cites its sources, and secrets stay redacted." },
  { target: '.sidebar .nav a[href$="/team"]', title: "Team", text: "Channels, direct messages and threads, with tasks beside them. Mention @devlens for summaries and actions you confirm." },
  { target: '.sidebar .nav a[href$="/debug"]', title: "Debug", text: "Describe a bug and get root causes backed by verified evidence, or let the agent investigate." },
  { target: '.sidebar .nav a[href$="/connectors"]', title: "Connectors", text: "Connect Slack, GitHub, Jira, Google Drive or your code, and the knowledge stays up to date by itself." },
  { target: ".topbar-search", title: "Find anything", text: "Press Ctrl+K anywhere to jump to a project, channel, task, incident, document or chat." },
];

function seen(): boolean {
  try {
    return localStorage.getItem(KEY) === "done";
  } catch {
    return true;  // without storage, don't show it on every page load
  }
}

/** A short walk through the project the first time someone opens one. Shown once per browser. */
export default function Tour() {
  const [step, setStep] = useState<number | null>(() => (seen() ? null : 0));
  const [rect, setRect] = useState<DOMRect | null>(null);

  const finish = () => {
    try {
      localStorage.setItem(KEY, "done");
    } catch {
      /* fine: it just may show again */
    }
    setStep(null);
  };

  // Restartable from anywhere (the account menu).
  useEffect(() => {
    const again = () => setStep(0);
    window.addEventListener("devlens-tour", again);
    return () => window.removeEventListener("devlens-tour", again);
  }, []);

  useLayoutEffect(() => {
    if (step === null) return;
    const place = () => {
      const el = document.querySelector(STEPS[step].target);
      setRect(el ? el.getBoundingClientRect() : null);
    };
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [step]);

  useEffect(() => {
    if (step === null) return;
    const keys = (e: KeyboardEvent) => {
      if (e.key === "Escape") finish();
      if (e.key === "ArrowRight") setStep((s) => (s === null ? s : Math.min(STEPS.length - 1, s + 1)));
      if (e.key === "ArrowLeft") setStep((s) => (s === null ? s : Math.max(0, s - 1)));
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, [step]);

  if (step === null) return null;
  const s = STEPS[step];
  const pad = 6;
  const card = rect
    ? { top: Math.min(window.innerHeight - 220, Math.max(16, rect.top - 8)),
        left: Math.min(window.innerWidth - 340, rect.right + 18) }
    : { top: window.innerHeight / 2 - 100, left: window.innerWidth / 2 - 160 };
  return (
    <div className="tour" role="dialog" aria-modal="true" aria-label="Welcome tour">
      {rect ? (
        <div className="tour-spot" style={{ top: rect.top - pad, left: rect.left - pad, width: rect.width + pad * 2, height: rect.height + pad * 2 }} />
      ) : <div className="tour-dim" />}
      <div className="tour-card" style={card}>
        <div className="tour-top">
          <span className="tour-step">{step + 1} of {STEPS.length}</span>
          <button className="icon-btn" aria-label="Skip the tour" onClick={finish}><X size={16} /></button>
        </div>
        <h3>{s.title}</h3>
        <p>{s.text}</p>
        <div className="tour-dots">{STEPS.map((_, i) => <span key={i} className={i === step ? "on" : ""} />)}</div>
        <div className="tour-actions">
          {step > 0 && <button className="ghost small" onClick={() => setStep(step - 1)}><ArrowLeft size={14} /> Back</button>}
          <span className="grow" />
          {step < STEPS.length - 1
            ? <button className="small" onClick={() => setStep(step + 1)}>Next <ArrowRight size={14} /></button>
            : <button className="small" onClick={finish}>Start using DevLens</button>}
        </div>
      </div>
    </div>
  );
}
