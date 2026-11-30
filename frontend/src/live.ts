/**
 * The tab's one live connection to the server: notifications for the bell, plus the team chat
 * of the project open in the Team tab. One per tab, because browsers allow only six connections
 * per server over HTTP/1.1: a stream per feature per tab soon leaves none for ordinary requests,
 * and the app looks frozen.
 *
 * Subscribers get every event, starting with "ready" on each (re)connect: reload then, since
 * anything sent while disconnected was missed. The connection closes when the page is hidden
 * away (navigated off or put in the back/forward cache) and comes back when it's shown.
 */
import { api, type LiveEvent } from "./api";

type Listener = (ev: LiveEvent) => void;

const listeners = new Set<Listener>();
const projects: string[] = []; // stack: the most recent Team tab wins
let controller: AbortController | null = null;
let connectedFor: string | null | undefined;
let timer: number | undefined;
let failures = 0;
let pending = false;

function wanted(): string | null {
  return projects[projects.length - 1] ?? null;
}

function stop() {
  controller?.abort();
  controller = null;
  connectedFor = undefined;
  window.clearTimeout(timer);
}

async function connect() {
  stop();
  if (!listeners.size) return;
  const mine = new AbortController();
  controller = mine;
  connectedFor = wanted();
  try {
    for await (const ev of api.liveStream(connectedFor, mine.signal)) {
      if (ev.event === "ready") failures = 0;
      listeners.forEach((fn) => fn(ev));
    }
    // The server ends each stream after a couple of minutes: reconnect straight away.
  } catch {
    if (mine.signal.aborted) return;
    failures += 1;
  }
  if (controller === mine && !mine.signal.aborted) {
    timer = window.setTimeout(connect, failures ? Math.min(4000 * failures, 30_000) : 300);
  }
}

/** Reconnect if what we follow changed. Batched, so React's mount/unmount churn costs one connection. */
function sync() {
  if (pending) return;
  pending = true;
  window.setTimeout(() => {
    pending = false;
    if (!listeners.size) stop();
    else if (!controller || connectedFor !== wanted()) connect();
  }, 0);
}

/** Follow live events (and, with projectId, that project's team chat). Returns the unsubscribe. */
export function onLive(fn: Listener, projectId?: string): () => void {
  listeners.add(fn);
  if (projectId) projects.push(projectId);
  sync();
  return () => {
    listeners.delete(fn);
    if (projectId) {
      const i = projects.lastIndexOf(projectId);
      if (i >= 0) projects.splice(i, 1);
    }
    sync();
  };
}

if (typeof window !== "undefined") {
  window.addEventListener("pagehide", stop);
  window.addEventListener("pageshow", (e) => {
    if (e.persisted && listeners.size) connect();
  });
}
