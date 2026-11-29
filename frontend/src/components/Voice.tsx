import { Loader2, Mic, Square, Volume2, VolumeX } from "lucide-react";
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

/**
 * Push-to-talk: click to record, click again to stop. The recording is transcribed and redacted
 * on the server and handed to `onTranscript` to put in the text box, where the person checks and
 * edits it. Nothing is sent by itself.
 */
export function useVoiceInput(
  projectId: string,
  onTranscript: (text: string) => void,
  { disabled = false, onStart }: { disabled?: boolean; onStart?: () => void } = {},
) {
  const available = useAvailable("stt");
  const [state, setState] = useState<"idle" | "recording" | "transcribing">("idle");
  const [seconds, setSeconds] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const timer = useRef<number | null>(null);

  const cleanup = () => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
    recorder.current?.stream.getTracks().forEach((t) => t.stop());
    recorder.current = null;
  };

  // Leaving the page stops the microphone.
  useEffect(() => cleanup, []);

  const stop = () => {
    if (recorder.current?.state === "recording") recorder.current.stop();
  };

  const start = async () => {
    setError(null);
    setNotice(null);
    onStart?.();
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
    } catch {
      setError("The microphone isn't available. Allow microphone access for this site and try again.");
      return;
    }
    const mimeType = RECORDING_TYPES.find((t) => MediaRecorder.isTypeSupported(t));
    const rec = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
    const chunks: Blob[] = [];
    rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    rec.onstop = async () => {
      const type = rec.mimeType || mimeType || "audio/webm";
      cleanup();
      const blob = new Blob(chunks, { type });
      if (blob.size < 1000) {
        setState("idle");
        setError("That was too short to hear anything.");
        return;
      }
      setState("transcribing");
      try {
        const t = await api.transcribe(projectId, blob, type.includes("mp4") ? "voice.mp4" : type.includes("ogg") ? "voice.ogg" : "voice.webm");
        const redacted = Object.values(t.findings).reduce((a, b) => a + b, 0);
        onTranscript(t.text);
        setNotice(
          `Transcribed ${Math.round(t.duration_seconds)} s` +
            (redacted ? `, ${redacted} item${redacted === 1 ? "" : "s"} redacted` : "") +
            ". Check it, then send.",
        );
      } catch (err) {
        setError((err as Error).message);
      } finally {
        setState("idle");
      }
    };
    recorder.current = rec;
    rec.start();
    setSeconds(0);
    setState("recording");
    const began = Date.now();
    timer.current = window.setInterval(() => {
      const s = Math.floor((Date.now() - began) / 1000);
      setSeconds(s);
      if (s >= MAX_SECONDS) stop();
    }, 250);
  };

  const button: ReactNode = !available ? null : (
    <button
      type="button"
      className={state === "recording" ? "recording" : "ghost"}
      disabled={disabled || state === "transcribing"}
      onClick={state === "recording" ? stop : start}
      aria-label={state === "recording" ? "Stop recording" : "Ask by voice"}
      title={state === "recording" ? "Stop recording" : "Ask by voice: click, speak, click again"}
    >
      {state === "transcribing" ? (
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

  const status: ReactNode = (
    <>
      {state === "recording" && (
        <p className="hint voice-status" aria-live="polite">
          <span className="rec-dot" /> Listening… click the button again when you're done.
        </p>
      )}
      {state === "transcribing" && (
        <p className="hint voice-status" aria-live="polite">
          <Loader2 size={13} className="spin" /> Transcribing and redacting on this server…
        </p>
      )}
      {notice && state === "idle" && <p className="hint voice-status">{notice}</p>}
      {error && <Alert kind="error">{error}</Alert>}
    </>
  );

  return { button, status, recording: state === "recording" };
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
  const buffer = useRef("");
  const queue = useRef<Promise<Blob | null>[]>([]);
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
    playing.current = false;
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
      // Fetched now, so it's ready by the time the sentence before it finishes.
      queue.current.push(api.speech(projectId, sentence.trim(), controller.current.signal));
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
  }, [enqueue]);

  /** Read a finished answer aloud from the start. */
  const speak = useCallback(
    (text: string) => {
      stop();
      buffer.current = "";
      // Bypasses the toggle: the person asked for this one.
      const pieces = text.match(/[^.!?\n]+(?:[.!?]+|\n|$)/g) ?? [text];
      pieces.forEach((p) => enqueue(p));
    },
    [stop, enqueue],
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

  return { toggle, feed, finish, stop, speak, speaking, available };
}
