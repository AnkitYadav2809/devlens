import { ThumbsDown, ThumbsUp } from "lucide-react";
import { useState, type FormEvent } from "react";

import { api, type Feedback, type FeedbackReason } from "../api";

const REASONS: { key: FeedbackReason; label: string }[] = [
  { key: "wrong", label: "Wrong" },
  { key: "not_grounded", label: "Not backed by sources" },
  { key: "incomplete", label: "Incomplete" },
  { key: "privacy", label: "Privacy concern" },
  { key: "other", label: "Other" },
];

/** Thumbs up/down. A thumbs down asks why, since "why" is what makes it actionable. */
export default function FeedbackButtons({
  projectId,
  targetType,
  targetId,
  initial,
}: {
  projectId: string;
  targetType: "chat_message" | "debug_run";
  targetId: string;
  initial?: Feedback;
}) {
  const [rating, setRating] = useState<1 | -1 | 0>(initial?.rating ?? 0);
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState<FeedbackReason | null>(initial?.reason ?? null);
  const [comment, setComment] = useState("");
  const [thanks, setThanks] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async (value: 1 | -1 | 0, why?: FeedbackReason | null, text?: string) => {
    setError(null);
    const previous = rating;
    setRating(value);
    try {
      await api.rate(projectId, targetType, targetId, value, why ?? undefined, text || undefined);
      return true;
    } catch (err) {
      setRating(previous);
      setError((err as Error).message);
      return false;
    }
  };

  const up = async () => {
    setAsking(false);
    if (await save(rating === 1 ? 0 : 1)) setThanks(rating !== 1);
  };

  const down = async () => {
    if (rating === -1) {
      setAsking(false);
      await save(0);
      return;
    }
    setThanks(false);
    setAsking(true);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (await save(-1, reason, comment.trim())) {
      setAsking(false);
      setThanks(true);
    }
  };

  return (
    <>
      <button className={rating === 1 ? "rated" : ""} onClick={up} aria-pressed={rating === 1} aria-label="Helpful">
        <ThumbsUp size={14} />
      </button>
      <button
        className={rating === -1 || asking ? "rated" : ""}
        onClick={down}
        aria-pressed={rating === -1}
        aria-label="Not helpful"
      >
        <ThumbsDown size={14} />
      </button>
      {thanks && !asking && <span className="hint" style={{ alignSelf: "center" }}>Thanks for the feedback</span>}
      {error && <span className="hint check-fail" style={{ alignSelf: "center" }}>{error}</span>}
      {asking && (
        <form className="feedback-panel" style={{ flexBasis: "100%" }} onSubmit={submit}>
          <span className="small">
            <strong>What was wrong?</strong>
          </span>
          <div className="chips" role="group" aria-label="Reason">
            {REASONS.map((r) => (
              <button
                key={r.key}
                type="button"
                className={`chip ${reason === r.key ? "on" : ""}`}
                aria-pressed={reason === r.key}
                onClick={() => setReason(reason === r.key ? null : r.key)}
              >
                {r.label}
              </button>
            ))}
          </div>
          <textarea
            rows={2}
            maxLength={1000}
            placeholder="Optional: what should it have said? (Redacted like everything else)"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
          />
          <div className="row spread">
            <span className="hint">Feedback is visible to project admins.</span>
            <div className="row">
              <button type="button" className="ghost sm" onClick={() => setAsking(false)}>
                Cancel
              </button>
              <button type="submit" className="sm">
                Send feedback
              </button>
            </div>
          </div>
        </form>
      )}
    </>
  );
}
