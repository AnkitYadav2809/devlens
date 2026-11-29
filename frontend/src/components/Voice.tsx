import { Check, Loader2, Mic, PenLine, RotateCcw, SendHorizontal, Square, Volume2, VolumeX, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { api, type SystemStatus } from "../api";
import { Alert } from "./ui";

// Matches the server's AUDIO_MAX_SECONDS default; the server enforces its own limit too.
const MAX_SECONDS = 120;
const SPEAK_KEY = "devlens.speakAnswers";
// A sentence longer than this is spoken from its last space, so speech doesn't lag far behind.
const FORCE_SPLIT_CHARS = 300;
const SENTENCE = /^[\s\S]*?(?:[.!?](?=\s)|\n)/;
const RECORDING_TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];

let statusOnce: Promise<SystemStatus | null> | null = null;
function systemStatus() {
  statusOnce ??= api.systemStatus().catch(() => null);
  return statusOnce;
}

function useAvailable(key: "stt" | "tts") {
  const [ok, setOk] = useState(false);
  useEffect(() => {
    let live = true;
    systemStatus().then((s) => live && setOk(Boolean(s?.[key])));
    return () => {
      live = false;
    };
  }, [key]);
  return ok;
}

function clock(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

type VoiceState = "idle" | "recording" | "finishing" | "review";

// While someone talks, the recording so far is re-transcribed this often for the live preview.
const PARTIAL_EVERY_MS = 2500;
// Past this, previews would lag far behind on a CPU; the full transcript still comes at the end.
const PARTIAL_MAX_SECONDS = 45;
const BARS = 48;

function fileName(type: string) {
  return type.includes("mp4") ? "voice.mp4" : type.includes("ogg") ? "voice.ogg" : "voice.webm";
}

/** A scrolling level meter of the microphone, drawn on a canvas in the theme's accent colour. */
function drawWave(canvas: HTMLCanvasElement, levels: number[]) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
    canvas.width = w * dpr;
    canvas.height = h * dpr;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = getComputedStyle(canvas).color;
  const gap = 3;
  const barW = Math.max(2, (w - gap * (BARS - 1)) / BARS);
  levels.forEach((level, i) => {
    const barH = Math.max(3, level * (h - 4));
    const x = i * (barW + gap);
    const y = (h - barH) / 2;
    ctx.globalAlpha = 0.35 + 0.65 * ((i + 1) / levels.length);
    ctx.beginPath();
    ctx.roundRect(x, y, barW, barH, barW / 2);
    ctx.fill();
  });
  ctx.globalAlpha = 1;
}

/**
 * Ask by voice. Click the microphone and talk: a live waveform and a live transcript (re-read
 * every few seconds by the server's Whisper, redacted) show it's hearing you. Click Done and the
 * full transcript comes back in a review card to check and edit, then Send, or move it into the
 * text box. Nothing is sent without that click, and the recording is never stored.
 */
export function useVoiceInput(
  projectId: string,
  {
    onSend,
    onUse,
    sendLabel = "Send",
    disabled = false,
    onStart,
  }: {
    onSend: (text: string) => void;
    onUse: (text: string) => void;
    sendLabel?: string;
    disabled?: boolean;
    onStart?: () => void;
  },
) {
  const available = useAvailable("stt");
  const [state, setState] = useState<VoiceState>("idle");
  const [seconds, setSeconds] = useState(0);
  const [live, setLive] = useState("");
  const [draft, setDraft] = useState("");
  const [findings, setFindings] = useState<Record<string, number>>({});
  const [duration, setDuration] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const type = useRef("audio/webm");
  const audioCtx = useRef<AudioContext | null>(null);
  const frame = useRef<number | null>(null);
  const timers = useRef<number[]>([]);
  const canvas = useRef<HTMLCanvasElement | null>(null);
  // Each recording gets a number, so late answers for an earlier one are ignored.
  const session = useRef(0);
  const partialBusy = useRef(false);
  const cancelled = useRef(false);

  const release = () => {
    timers.current.forEach((t) => window.clearInterval(t));
    timers.current = [];
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
    recorder.current?.stream.getTracks().forEach((t) => t.stop());
    audioCtx.current?.close().catch(() => {});
    audioCtx.current = null;
  };

  // Leaving the page stops the microphone.
  useEffect(
    () => () => {
      session.current += 1;
      release();
    },
    [],
  );

  const reset = () => {
    session.current += 1;
    release();
    recorder.current = null;
    setState("idle");
    setLive("");
    setDraft("");
    setFindings({});
    setError(null);
  };

  const finish = () => {
    if (recorder.current?.state === "recording") recorder.current.stop();
  };

  const cancel = () => {
    cancelled.current = true;
    finish();
    reset();
  };

  const start = async () => {
    reset();
    onStart?.();
    const mine = session.current;
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
    } catch {
      setError("The microphone isn't available. Allow microphone access for this site and try again.");
      return;
    }
    if (mine !== session.current) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    const mimeType = RECORDING_TYPES.find((t) => MediaRecorder.isTypeSupported(t));
    const rec = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
    type.current = rec.mimeType || mimeType || "audio/webm";
    chunks.current = [];
    cancelled.current = false;
    rec.ondataavailable = (e) => e.data.size && chunks.current.push(e.data);
    rec.onstop = async () => {
      release();
      if (cancelled.current || mine !== session.current) return;
      const blob = new Blob(chunks.current, { type: type.current });
      if (blob.size < 1000) {
        setState("idle");
        setError("That was too short to hear anything. Click the microphone and try again.");
        return;
      }
      setState("finishing");
      try {
        const t = await api.transcribe(projectId, blob, fileName(type.current));
        if (mine !== session.current) return;
        setDraft(t.text);
        setFindings(t.findings);
        setDuration(t.duration_seconds);
        setState("review");
      } catch (err) {
        if (mine !== session.current) return;
        setError((err as Error).message);
        setState("idle");
      }
    };

    // Level meter: how loud the microphone is, about 60 times a second.
    const ctx = new AudioContext();
    audioCtx.current = ctx;
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    ctx.createMediaStreamSource(stream).connect(analyser);
    const samples = new Uint8Array(analyser.fftSize);
    const levels: number[] = Array(BARS).fill(0);
    let tick = 0;
    const draw = () => {
      analyser.getByteTimeDomainData(samples);
      let sum = 0;
      for (const v of samples) sum += ((v - 128) / 128) ** 2;
      const level = Math.min(1, Math.sqrt(sum / samples.length) * 5);
      // A new bar every third frame scrolls at a readable speed; in between, the newest bar moves.
      if (++tick % 3 === 0) levels.push(level), levels.shift();
      else levels[levels.length - 1] = Math.max(levels[levels.length - 1], level);
      if (canvas.current) drawWave(canvas.current, levels);
      frame.current = requestAnimationFrame(draw);
    };
    frame.current = requestAnimationFrame(draw);

    recorder.current = rec;
    rec.start(1000); // a chunk a second, so the recording so far can be previewed
    setSeconds(0);
    setState("recording");
    const began = Date.now();
    timers.current.push(
      window.setInterval(() => {
        const s = Math.floor((Date.now() - began) / 1000);
        setSeconds(s);
        if (s >= MAX_SECONDS) finish();
      }, 250),
      // Live transcript: send the recording so far, one request at a time.
      window.setInterval(() => {
        const elapsed = (Date.now() - began) / 1000;
        if (partialBusy.current || !chunks.current.length || elapsed > PARTIAL_MAX_SECONDS) return;
        partialBusy.current = true;
        api
          .transcribe(projectId, new Blob(chunks.current, { type: type.current }), fileName(type.current), true)
          .then((t) => {
            if (mine === session.current && t.text && recorder.current?.state === "recording") setLive(t.text);
          })
          .catch(() => {}) // a preview that fails is simply skipped
          .finally(() => {
            partialBusy.current = false;
          });
      }, PARTIAL_EVERY_MS),
    );
  };

  // While recording: Enter finishes, Escape cancels.
  useEffect(() => {
    if (state !== "recording") return;
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") cancel();
      else if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        finish();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const send = () => {
    const text = draft.trim();
    if (!text) return;
    reset();
    onSend(text);
  };

  const use = () => {
    const text = draft.trim();
    reset();
    if (text) onUse(text);
  };

  const button: ReactNode = !available ? null : (
    <button
      type="button"
      className={state === "recording" ? "recording" : "ghost"}
      disabled={disabled || state === "finishing"}
      onClick={state === "recording" ? finish : start}
      aria-label={state === "recording" ? "Done talking" : "Ask by voice"}
      title={state === "recording" ? "Done talking (Enter)" : "Ask by voice"}
    >
      {state === "finishing" ? (
        <Loader2 size={16} className="spin" />
      ) : state === "recording" ? (
        <>
          <Square size={14} /> {clock(seconds)}
        </>
      ) : (
        <Mic size={16} />
      )}
    </button>
  );

  const redactions = Object.entries(findings);
  const panel: ReactNode = (
    <>
      {error && <Alert kind="error">{error}</Alert>}
      {(state === "recording" || state === "finishing") && (
        <section className={`card voice-panel ${state}`} aria-label="Voice input" aria-live="polite">
          <div className="voice-head">
            {state === "recording" ? (
              <>
                <span className="rec-dot" />
                <strong>Listening</strong>
                <span className="voice-clock">
                  {clock(seconds)} / {clock(MAX_SECONDS)}
                </span>
              </>
            ) : (
              <>
                <Loader2 size={15} className="spin" />
                <strong>Writing down what you said…</strong>
              </>
            )}
          </div>
          {state === "recording" && <canvas ref={canvas} className="voice-wave" aria-hidden="true" />}
          <p className={`voice-live ${live ? "" : "placeholder"}`}>
            {live || (state === "recording" ? "Start talking. Your words will appear here as you speak." : "")}
            {live && <span className="caret" />}
          </p>
          {state === "recording" && (
            <div className="row spread">
              <span className="hint">Transcribed on this server and never stored · Enter to finish · Esc to cancel</span>
              <div className="row" style={{ gap: "0.5rem" }}>
                <button type="button" className="ghost" onClick={cancel}>
                  <X size={15} /> Cancel
                </button>
                <button type="button" onClick={finish}>
                  <Check size={15} /> Done
                </button>
              </div>
            </div>
          )}
        </section>
      )}
      {state === "review" && (
        <section className="card voice-panel review" aria-label="Check the transcript">
          <div className="voice-head">
            <Mic size={15} />
            <strong>Here's what I heard</strong>
            <span className="voice-clock">{Math.round(duration)} s</span>
          </div>
          <textarea
            className="voice-draft"
            autoFocus
            rows={Math.min(8, Math.max(2, Math.ceil(draft.length / 70)))}
            value={draft}
            aria-label="Transcript"
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                send();
              } else if (e.key === "Escape") reset();
            }}
          />
          {redactions.length > 0 && (
            <div className="findings">
              {redactions.map(([kind, n]) => (
                <span key={kind} className="badge warn">
                  {n} × {kind.replace(/_/g, " ").toLowerCase()} redacted
                </span>
              ))}
              <span className="hint">Markers like &lt;PERSON&gt; stand for what was redacted.</span>
            </div>
          )}
          <div className="row spread voice-actions">
            <div className="row" style={{ gap: "0.5rem" }}>
              <button type="button" className="ghost" onClick={reset}>
                <X size={15} /> Discard
              </button>
              <button type="button" className="ghost" onClick={start} disabled={disabled}>
                <RotateCcw size={15} /> Record again
              </button>
            </div>
            <div className="row" style={{ gap: "0.5rem" }}>
              <button type="button" className="secondary" onClick={use}>
                <PenLine size={15} /> Edit in box
              </button>
              <button type="button" onClick={send} disabled={disabled || !draft.trim()} title="Ctrl+Enter">
                <SendHorizontal size={15} /> {sendLabel}
              </button>
            </div>
          </div>
        </section>
      )}
    </>
  );

  return { button, panel, active: state !== "idle" };
}

/**
 * Spoken answers: feed the streamed (already redacted) answer in, and each sentence is spoken as
 * soon as it's complete. The next sentence's audio is fetched while the current one plays.
 * `stop()` silences it at once and drops everything queued.
 */
export function useSpokenAnswers(projectId: string) {
  const available = useAvailable("tts");
  const [enabled, setEnabled] = useState(() => {
    try {
      return localStorage.getItem(SPEAK_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [speaking, setSpeaking] = useState(false);
  // Which answer is being read, so its button can show Stop.
  const [speakingId, setSpeakingId] = useState<string | null>(null);
  // An answer is still streaming in: more sentences may come even when the queue runs dry.
  const streaming = useRef(false);
  const buffer = useRef("");
  const queue = useRef<Promise<Blob | null>[]>([]);
  // Sentences are fetched strictly one after another. Fetching them all at once let later ones
  // reach the voice first, so a long answer's first words waited behind the rest. One takes
  // ~0.3 s to make and ~5 s to say, so the next is always ready before it's needed.
  const chain = useRef<Promise<unknown>>(Promise.resolve());
  const playing = useRef(false);
  const generation = useRef(0);
  const controller = useRef(new AbortController());
  const audio = useRef<HTMLAudioElement | null>(null);
  const active = available && enabled;
  const activeRef = useRef(active);
  activeRef.current = active;

  const stop = useCallback(() => {
    generation.current += 1;
    controller.current.abort();
    controller.current = new AbortController();
    buffer.current = "";
    queue.current = [];
    chain.current = Promise.resolve();
    playing.current = false;
    streaming.current = false;
    setSpeakingId(null);
    if (audio.current) {
      audio.current.pause();
      audio.current.src = "";
    }
    setSpeaking(false);
  }, []);

  useEffect(() => stop, [stop]);

  const playNext = useCallback(async () => {
    if (playing.current) return;
    const gen = generation.current;
    const next = queue.current.shift();
    if (!next) {
      setSpeaking(false);
      if (!streaming.current) setSpeakingId(null);
      return;
    }
    playing.current = true;
    setSpeaking(true);
    let blob: Blob | null = null;
    try {
      blob = await next;
    } catch {
      blob = null; // a failed or cancelled sentence is skipped
    }
    if (gen !== generation.current) return;
    if (!blob) {
      playing.current = false;
      playNext();
      return;
    }
    const url = URL.createObjectURL(blob);
    const el = (audio.current ??= new Audio());
    const done = () => {
      URL.revokeObjectURL(url);
      if (gen !== generation.current) return;
      playing.current = false;
      playNext();
    };
    el.onended = done;
    el.onerror = done;
    el.src = url;
    el.play().catch(done);
  }, []);

  const enqueue = useCallback(
    (sentence: string) => {
      if (!/[A-Za-z0-9]/.test(sentence)) return;
      const signal = controller.current.signal;
      const audio = chain.current
        .catch(() => undefined)
        .then(() => (signal.aborted ? null : api.speech(projectId, sentence.trim(), signal)));
      chain.current = audio;
      queue.current.push(audio);
      playNext();
    },
    [projectId, playNext],
  );

  const feed = useCallback(
    (text: string) => {
      if (!activeRef.current) return;
      buffer.current += text;
      for (;;) {
        const m = buffer.current.match(SENTENCE);
        let cut = m ? m[0].length : 0;
        if (!cut && buffer.current.length > FORCE_SPLIT_CHARS) cut = buffer.current.lastIndexOf(" ") + 1;
        if (!cut) break;
        enqueue(buffer.current.slice(0, cut));
        buffer.current = buffer.current.slice(cut);
      }
    },
    [enqueue],
  );

  const finish = useCallback(() => {
    if (activeRef.current && buffer.current.trim()) enqueue(buffer.current);
    buffer.current = "";
    streaming.current = false;
    if (!playing.current && !queue.current.length) setSpeakingId(null);
  }, [enqueue]);

  /** The streaming answer being spoken is `id` (it changes once the answer is saved). */
  const track = useCallback((id: string) => {
    if (!activeRef.current) return;
    streaming.current = true;
    setSpeakingId(id);
  }, []);

  const relabel = useCallback((from: string, to: string) => {
    setSpeakingId((current) => (current === from ? to : current));
  }, []);

  /** Read a finished answer aloud from the start; if it's the one being read, stop instead. */
  const toggleAnswer = useCallback(
    (text: string, id: string) => {
      const same = speakingId === id;
      stop();
      if (same) return;
      // Bypasses the speaker switch: the person asked for this one.
      setSpeakingId(id);
      const pieces = text.match(/[^.!?\n]+(?:[.!?]+|\n|$)/g) ?? [text];
      pieces.forEach((p) => enqueue(p));
    },
    [speakingId, stop, enqueue],
  );

  const toggle: ReactNode = !available ? null : (
    <button
      type="button"
      className="ghost"
      aria-pressed={enabled}
      onClick={() => {
        const next = !enabled;
        setEnabled(next);
        if (!next) stop();
        try {
          localStorage.setItem(SPEAK_KEY, next ? "1" : "0");
        } catch {
          /* only a convenience */
        }
      }}
      aria-label={enabled ? "Stop speaking answers" : "Speak answers aloud"}
      title={enabled ? "Answers are spoken aloud (click to turn off)" : "Speak answers aloud"}
    >
      {enabled ? <Volume2 size={16} /> : <VolumeX size={16} />}
    </button>
  );

  return { toggle, feed, finish, stop, toggleAnswer, track, relabel, speaking, speakingId, available };
}
