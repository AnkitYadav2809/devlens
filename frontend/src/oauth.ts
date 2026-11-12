import { api, type ConnectorKind } from "./api";

/** What the Connectors form was doing before the browser left for the provider's sign-in page. */
export interface PendingSignIn {
  projectId: string;
  kind: ConnectorKind;
  name: string;
  /** Set when reconnecting an existing connector. */
  connectorId?: string;
}

/** Handed to the Connectors tab when the browser comes back. */
export interface SignInResult {
  kind: ConnectorKind;
  name: string;
  connectorId?: string;
  grant?: string;
  error?: string;
}

const KEY = "devlens.oauth";

export const pendingSignIn = {
  get: (): PendingSignIn | null => {
    try {
      return JSON.parse(sessionStorage.getItem(KEY) ?? "null");
    } catch {
      return null;
    }
  },
  set: (pending: PendingSignIn | null) => {
    try {
      if (pending) sessionStorage.setItem(KEY, JSON.stringify(pending));
      else sessionStorage.removeItem(KEY);
    } catch {
      // Storage blocked: the return page then can't reopen the form, and says so.
    }
  },
};

/** Leave for the provider's sign-in page. */
export async function signIn(pending: PendingSignIn): Promise<void> {
  const { url } = await api.oauthStart(pending.projectId, pending.kind);
  pendingSignIn.set(pending);
  window.location.assign(url);
}
