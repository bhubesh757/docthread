import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api } from "./api";
import { getToken, onTokenChange, setToken } from "./tokenStore";
import type { Me } from "./types";

interface AuthCtx {
  token: string | null;
  me: Me | undefined;
  tenantName: string;
  loading: boolean;
  signInWithKey: (apiKey: string) => Promise<void>;
  signInWithToken: (token: string) => void;
  signOut: () => void;
  can: (permission: string) => boolean;
  isAdmin: boolean;
}

const Ctx = createContext<AuthCtx | null>(null);
const ADMIN_ROLES = new Set(["owner", "admin"]);

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [token, setTokenState] = useState<string | null>(getToken);

  useEffect(() => onTokenChange(setTokenState), []);

  const signOut = useCallback(() => {
    setToken(null);
    qc.clear();
  }, [qc]);

  useEffect(() => {
    api.onUnauthorized = () => {
      if (getToken()) signOut();
    };
  }, [signOut]);

  const meQuery = useQuery({ queryKey: ["me", token], queryFn: api.me, enabled: !!token, retry: false });
  const tenantQuery = useQuery({
    queryKey: ["tenant", token],
    queryFn: api.currentTenant,
    enabled: !!token && !!meQuery.data,
    retry: false,
    meta: { silent: true },
  });

  const signInWithKey = useCallback(async (apiKey: string) => {
    const t = await api.exchangeKey(apiKey.trim());
    setToken(t.access_token);
  }, []);

  const signInWithToken = useCallback((t: string) => setToken(t), []);

  const me = meQuery.data;
  const can = useCallback(
    (perm: string) => !!me && (ADMIN_ROLES.has(me.role) || (me.permissions ?? []).includes(perm)),
    [me],
  );

  const value: AuthCtx = {
    token,
    me,
    tenantName: tenantQuery.data?.name ?? me?.tenant_id ?? "",
    loading: !!token && meQuery.isLoading,
    signInWithKey,
    signInWithToken,
    signOut,
    can,
    isAdmin: !!me && ADMIN_ROLES.has(me.role),
  };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
