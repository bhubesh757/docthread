// Browser-side settings, kept in localStorage. The JWT lives in memory + sessionStorage (see auth.tsx).

export type ThemePref = "light" | "dark" | "system";

const KEYS = {
  apiBase: "docthread.apiBase",
  theme: "docthread.theme",
  grafana: "docthread.grafanaUrl",
  sidebar: "docthread.sidebarCollapsed",
  sessionTitles: "docthread.sessionTitles",
} as const;

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string | null): void {
  try {
    if (value === null || value === "") localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* storage may be disabled (private mode); settings then last for the page only */
  }
}

/** API base URL. Empty means "same origin" (Vite proxy in dev, nginx or the API itself in prod). */
export const getApiBase = (): string => (read(KEYS.apiBase) ?? import.meta.env.VITE_API_URL ?? "").replace(/\/+$/, "");
export const setApiBase = (url: string): void => write(KEYS.apiBase, url.trim().replace(/\/+$/, ""));

export const getTheme = (): ThemePref => (read(KEYS.theme) as ThemePref) || "system";
export const setThemePref = (t: ThemePref): void => write(KEYS.theme, t);

export const getGrafanaUrl = (): string => read(KEYS.grafana) ?? "";
export const setGrafanaUrl = (url: string): void => write(KEYS.grafana, url.trim());

export const getSidebarCollapsed = (): boolean => read(KEYS.sidebar) === "1";
export const setSidebarCollapsed = (v: boolean): void => write(KEYS.sidebar, v ? "1" : null);

/** Session renames are local to this browser (the API has no rename endpoint). */
export function getSessionTitles(): Record<string, string> {
  try {
    return JSON.parse(read(KEYS.sessionTitles) ?? "{}") as Record<string, string>;
  } catch {
    return {};
  }
}
export function setSessionTitle(id: string, title: string | null): void {
  const all = getSessionTitles();
  if (title) all[id] = title;
  else delete all[id];
  write(KEYS.sessionTitles, JSON.stringify(all));
}
