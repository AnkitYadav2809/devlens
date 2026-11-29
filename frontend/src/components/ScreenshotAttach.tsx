import { ImagePlus, Loader2, ScanText, X } from "lucide-react";
import { useEffect, useRef, useState, type ClipboardEvent, type DragEvent, type ReactNode } from "react";

import { api, type ScreenshotText } from "../api";
import Redacted from "./Redacted";
import { Alert } from "./ui";

const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];

function imageFrom(items: DataTransferItemList | FileList | null | undefined): File | null {
  if (!items) return null;
  for (const item of Array.from(items as ArrayLike<DataTransferItem | File>)) {
    const file = item instanceof File ? item : item.kind === "file" ? item.getAsFile() : null;
    if (file && IMAGE_TYPES.includes(file.type)) return file;
  }
  return null;
}

function label(type: string) {
  return type.replace(/_/g, " ").toLowerCase();
}

/**
 * Attach a screenshot to a question: paste, drop or pick an image; the server reads its text
 * and redacts it; the person reviews and edits what will be added before anything is sent.
 *
 * Returns the pieces to place in the form: a button, the review card, and the paste and drop
 * handlers for the text box.
 */
export function useScreenshotAttach(projectId: string, onInsert: (text: string) => void, disabled = false) {
  const [available, setAvailable] = useState<boolean | null>(null);
  const [reading, setReading] = useState(false);
  const [result, setResult] = useState<ScreenshotText | null>(null);
  const [context, setContext] = useState("");
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.systemStatus().then((s) => setAvailable(s.ocr !== false), () => setAvailable(true));
  }, []);

  const read = async (file: File) => {
    setError(null);
    setResult(null);
    setReading(true);
    try {
      const r = await api.readScreenshot(projectId, file);
      setResult(r);
      setContext(r.context);
      if (!r.text.trim()) setError("No text was found in that image.");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setReading(false);
    }
  };

  const clear = () => {
    setResult(null);
    setContext("");
    setError(null);
  };

  const onPaste = (e: ClipboardEvent) => {
    const file = available === false || disabled ? null : imageFrom(e.clipboardData?.items);
    if (file) {
      e.preventDefault();
      read(file);
    }
  };

  const onDrop = (e: DragEvent) => {
    const file = available === false || disabled ? null : imageFrom(e.dataTransfer?.files);
    if (file) {
      e.preventDefault();
      read(file);
    }
  };

  const onDragOver = (e: DragEvent) => {
    if (Array.from(e.dataTransfer?.items ?? []).some((i) => i.kind === "file")) e.preventDefault();
  };

  const button: ReactNode =
    available === false ? null : (
      <>
        <input
          ref={input}
          type="file"
          accept={IMAGE_TYPES.join(",")}
          hidden
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) read(file);
          }}
        />
        <button
          type="button"
          className="ghost"
          disabled={disabled || reading}
          onClick={() => input.current?.click()}
          aria-label="Attach a screenshot"
          title="Attach a screenshot (or paste one into the text box)"
        >
          {reading ? <Loader2 size={16} className="spin" /> : <ImagePlus size={16} />}
        </button>
      </>
    );

  const findings = result ? Object.entries(result.findings) : [];
  const review: ReactNode = (
    <>
      {reading && (
        <p className="hint row" style={{ gap: "0.4rem" }}>
          <Loader2 size={14} className="spin" /> Reading the screenshot and redacting what it says…
        </p>
      )}
      {error && <Alert kind="error">{error}</Alert>}
      {result && result.text.trim() && (
        <section className="card stack screenshot-review" aria-label="Screenshot review">
          <div className="card-header">
            <div className="row" style={{ gap: "0.5rem" }}>
              <ScanText size={17} />
              <div>
                <h2>Check what was read</h2>
                <p className="hint">
                  Nothing is saved. Black boxes are redacted or unreadable text. Edit below, then add it to your
                  question.
                </p>
              </div>
            </div>
            <button type="button" className="ghost" onClick={clear} aria-label="Discard screenshot">
              <X size={16} />
            </button>
          </div>
          <div className="screenshot-body">
            <a href={result.masked_image} target="_blank" rel="noreferrer" className="screenshot-thumb">
              <img src={result.masked_image} alt="The screenshot with sensitive text painted over" />
            </a>
            <div className="stack grow">
              <div className="findings">
                {findings.length === 0 ? (
                  <span className="badge">Nothing redacted — check the text</span>
                ) : (
                  findings.map(([type, n]) => (
                    <span key={type} className="badge warn">
                      {n} × {label(type)}
                    </span>
                  ))
                )}
                {result.trace && <span className="badge accent">{result.trace.language} stack trace</span>}
                {result.unreadable > 0 && (
                  <span className="badge">
                    {result.unreadable} unreadable line{result.unreadable === 1 ? "" : "s"} left out
                  </span>
                )}
              </div>
              <label>
                Added to your question
                <textarea rows={6} value={context} maxLength={3000} onChange={(e) => setContext(e.target.value)} />
              </label>
            </div>
          </div>
          <details>
            <summary className="hint">
              All text read ({result.lines} line{result.lines === 1 ? "" : "s"})
            </summary>
            <pre className="preview">
              <Redacted text={result.text} />
            </pre>
          </details>
          <div className="row spread">
            <button type="button" className="ghost" onClick={clear}>
              Discard
            </button>
            <button
              type="button"
              disabled={!context.trim()}
              onClick={() => {
                onInsert(context.trim());
                clear();
              }}
            >
              Add to question
            </button>
          </div>
        </section>
      )}
    </>
  );

  return { button, review, onPaste, onDrop, onDragOver, reading };
}
