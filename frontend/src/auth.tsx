import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

import { api, refreshSession, sessionHint, setUnauthorizedHandler, tokenStore, type User } from "./api";

interface AuthState {
  user: User | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (email: string, password: string) => Promise<void>;
  startSession: (token: string) => Promise<void>;
  setUser: (user: User) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  const logout = useCallback(() => {
    api.logout();
    sessionHint.set(false);
    tokenStore.set(null);
    setUser(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(logout);
    // A new tab has no access token yet; the refresh cookie restores the session.
    (tokenStore.get() ? Promise.resolve(true) : sessionHint.get() ? refreshSession() : Promise.resolve(false))
      .then((ok) => (ok ? api.me().then(setUser) : undefined))
      .catch(logout)
      .finally(() => setLoading(false));
  }, [logout]);

  const startSession = async (token: string) => {
    tokenStore.set(token);
    sessionHint.set(true);
    setUser(await api.me());
  };

  const value: AuthState = {
    user,
    loading,
    login: async (email, password) => startSession((await api.login(email, password)).access_token),
    register: async (email, password) => startSession((await api.register(email, password)).access_token),
    startSession,
    setUser,
    logout,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
