import type { ConnectorKind } from "./api";

/** What the Connectors form was doing when the provider's sign-in page opened. */
export interface PendingSignIn {
  projectId: string;
  kind: ConnectorKind;
  name: string;
  /** Set when reconnecting an existing connector. */
  connectorId?: string;
  /** Signing in inside a popup window (the usual way), not by leaving the page. */
  popup?: boolean;
}

/** Handed to the Connectors tab when the browser comes back (full-page sign-in only). */
export interface SignInResult {
  kind: ConnectorKind;
  name: string;
  connectorId?: string;
  grant?: string;
  error?: string;
}

/** What the popup reports back when the sign-in finishes. */
export interface PopupResult {
  kind: ConnectorKind;
  grant?: string;
  error?: string;
}

// localStorage, not sessionStorage: the popup is a separate window and must read it too.
const KEY = "devlens.oauth";
const CHANNEL = "devlens-oauth";

export const pendingSignIn = {
  get: (): PendingSignIn | null => {
    try {
      return JSON.parse(localStorage.getItem(KEY) ?? "null");
    } catch {
      return null;
    }
  },
  set: (pending: PendingSignIn | null) => {
    try {
      if (pending) localStorage.setItem(KEY, JSON.stringify(pending));
      else localStorage.removeItem(KEY);
    } catch {
      // Storage blocked: the return page then can't tell what the sign-in was for, and says so.
    }
  },
};

/** Called by the popup's return page: hands the result to the window that opened it. */
export function reportToOpener(result: PopupResult): void {
  // A BroadcastChannel still works after a provider's page cut the popup's link to its opener.
  const channel = new BroadcastChannel(CHANNEL);
  channel.postMessage(result);
  channel.close();
}

export interface SignInHandle {
  /** Resolves when the popup reports back; never settles if the page itself navigated away. */
  result: Promise<PopupResult>;
  cancel: () => void;
  /** Bring the popup back to the front (it may be hidden behind the app). */
  focus: () => void;
}

export class SignInCancelled extends Error {
  constructor() {
    super("Sign-in cancelled.");
    this.name = "SignInCancelled";
  }
}

/**
 * Opens the provider's sign-in page in a popup. Call it straight from a click: browsers only allow
 * popups opened by one, so the window opens first and gets its address once the API returns it.
 * If popups are blocked, the whole page goes to the provider instead and comes back to /oauth/return.
 */
export function openSignIn(pending: PendingSignIn, getUrl: () => Promise<string>): SignInHandle {
  const width = 560;
  const height = 720;
  const left = window.screenX + Math.max(0, (window.outerWidth - width) / 2);
  const top = window.screenY + Math.max(0, (window.outerHeight - height) / 2);
  const popup = window.open("", "devlens-oauth", `popup,width=${width},height=${height},left=${left},top=${top}`);

  if (!popup) {
    pendingSignIn.set({ ...pending, popup: false });
    const result = getUrl().then((url) => {
      window.location.assign(url);
      return new Promise<PopupResult>(() => {});
    });
    return { result, cancel: () => {}, focus: () => {} };
  }

  try {
    popup.document.title = "Connecting…";
    popup.document.body.style.font = "15px system-ui, sans-serif";
    popup.document.body.style.padding = "2rem";
    popup.document.body.textContent = "Opening the sign-in page…";
  } catch {
    // Reusing a window that's already on the provider's page: nothing to write into.
  }
  pendingSignIn.set({ ...pending, popup: true });

  const channel = new BroadcastChannel(CHANNEL);
  let reject: (reason: Error) => void = () => {};
  const result = new Promise<PopupResult>((resolve, rej) => {
    reject = rej;
    channel.onmessage = (e: MessageEvent<PopupResult>) => {
      if (e.data?.kind !== pending.kind) return;
      channel.close();
      resolve(e.data);
    };
  });

  getUrl().then(
    (url) => {
      popup.location.href = url;
    },
    (err: Error) => {
      popup.close();
      channel.close();
      pendingSignIn.set(null);
      reject(err);
    },
  );

  return {
    result,
    cancel: () => {
      channel.close();
      pendingSignIn.set(null);
      try {
        popup.close();
      } catch {
        // Already gone.
      }
      reject(new SignInCancelled());
    },
    focus: () => {
      try {
        popup.focus();
      } catch {
        // Already gone.
      }
    },
  };
}
