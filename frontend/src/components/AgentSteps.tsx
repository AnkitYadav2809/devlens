import {
  BookOpen,
  FileCode2,
  GitCommitHorizontal,
  History,
  Loader2,
  Rocket,
  Search,
  Siren,
  type LucideIcon,
} from "lucide-react";

import type { AgentStep, AgentTool } from "../api";
import Redacted from "./Redacted";

const ICONS: Record<AgentTool, LucideIcon> = {
  search: Search,
  search_code: FileCode2,
  search_history: GitCommitHorizontal,
  read_document: BookOpen,
  ci_status: Rocket,
  incidents: Siren,
  past_postmortems: History,
};

const NO_INPUT: AgentTool[] = ["ci_status", "incidents"];
// The opening steps the agent always takes, with the question itself as their input.
const isOpening = (s: AgentStep) => !s.thought && s.n <= 2;

export type LiveStep = AgentStep & { state?: "active" | "done" };

/** The tools the investigation agent used, in order: what it looked for, why, and what it found. */
export default function AgentSteps({ steps }: { steps: LiveStep[] }) {
  return (
    <ol className="agent-steps">
      {steps.map((s) => {
        const Icon = ICONS[s.tool] ?? Search;
        const active = s.state === "active";
        const showInput = s.input && !NO_INPUT.includes(s.tool) && !isOpening(s);
        return (
          <li key={s.n} className={`agent-step${active ? " active" : ""}`}>
            <span className="agent-step-icon" aria-hidden>
              {active ? <Loader2 size={14} className="spin" /> : <Icon size={14} />}
            </span>
            <div className="agent-step-body">
              <div className="agent-step-head">
                <strong>{s.label}</strong>
                {showInput && (
                  <code className="agent-step-input">
                    <Redacted text={s.input} />
                  </code>
                )}
                {isOpening(s) && <span className="kind-chip">first look</span>}
              </div>
              {s.thought && (
                <p className="agent-step-thought">
                  <Redacted text={s.thought} />
                </p>
              )}
              {!active && s.summary && (
                <p className="agent-step-result">
                  → {s.summary}
                  {s.sources && s.sources.length > 0 && (
                    <span className="agent-step-sources">
                      {s.sources.map((t) => (
                        <span key={t} className="kind-chip">
                          {t}
                        </span>
                      ))}
                    </span>
                  )}
                </p>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
