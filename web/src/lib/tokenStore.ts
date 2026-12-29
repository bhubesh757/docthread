// The JWT is kept in memory and mirrored to sessionStorage, so it survives a reload of this tab but is
// gone when the tab closes. It is never written to localStorage.

const KEY = "docthread.token";
let memory: string | null = null;
const listeners = new Set<(token: string | null) => void>();

export function getToken(): string | null {
  if (memory) return memory;
  try {
    memory = sessionStorage.getItem(KEY);
  } catch {
    memory = null;
  }
  return memory;
}

export function setToken(token: string | null): void {
  memory = token;
  try {
    if (token) sessionStorage.setItem(KEY, token);
    else sessionStorage.removeItem(KEY);
  } catch {
    /* sessionStorage unavailable: keep in memory only */
  }
  listeners.forEach((fn) => fn(token));
}

export function onTokenChange(fn: (token: string | null) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
