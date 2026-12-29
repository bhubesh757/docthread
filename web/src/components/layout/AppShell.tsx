import { ChevronsLeft, ChevronsRight, LogOut, Menu, Moon, Search, Sun, X } from "lucide-react";
import { useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../../lib/auth";
import { getSidebarCollapsed, setSidebarCollapsed } from "../../lib/settings";
import { useTheme } from "../../lib/theme";
import { cn } from "../../lib/utils";
import { Badge, Kbd } from "../ui/primitives";
import { CommandPalette, useCommandPaletteHotkey } from "./CommandPalette";
import { NAV } from "./nav";

function Logo({ compact }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <div className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-gradient-to-br from-primary to-accent text-sm font-bold text-white shadow-sm">
        S
      </div>
      {!compact && <span className="text-base font-semibold tracking-tight">DocThread</span>}
    </div>
  );
}

function Sidebar({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { me, tenantName, isAdmin } = useAuth();
  return (
    <nav aria-label="Main" className="flex h-full flex-col">
      <div className={cn("flex h-16 items-center border-b px-4", collapsed && "justify-center px-0")}>
        <Logo compact={collapsed} />
      </div>
      {!collapsed && (
        <div className="mx-3 mt-3 rounded-lg border bg-muted/40 px-3 py-2.5">
          <p className="text-[11px] uppercase tracking-wide text-muted-fg">Tenant</p>
          <p className="truncate text-sm font-medium" title={tenantName}>
            {tenantName || "–"}
          </p>
          {me && (
            <Badge tone="primary" className="mt-1.5 capitalize">
              {me.role}
            </Badge>
          )}
        </div>
      )}
      <ul className="mt-3 flex-1 space-y-0.5 px-2">
        {NAV.filter((n) => !n.adminOnly || isAdmin).map((n) => (
          <li key={n.to}>
            <NavLink
              to={n.to}
              onClick={onNavigate}
              title={collapsed ? n.label : undefined}
              className={({ isActive }) =>
                cn(
                  "group flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                  collapsed && "justify-center px-0",
                  isActive ? "bg-primary/10 text-primary" : "text-muted-fg hover:bg-muted hover:text-fg",
                )
              }
            >
              <n.icon className="h-[18px] w-[18px] shrink-0" aria-hidden />
              {!collapsed && <span>{n.label}</span>}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}

export function AppShell() {
  const [collapsed, setCollapsed] = useState(getSidebarCollapsed);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const { me, signOut } = useAuth();
  const { resolved, toggle } = useTheme();
  const location = useLocation();
  useCommandPaletteHotkey(setPaletteOpen);

  const current = NAV.find((n) => location.pathname.startsWith(n.to));

  return (
    <div className="flex h-full">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-card focus:px-3 focus:py-2">
        Skip to content
      </a>
      <aside className={cn("hidden shrink-0 border-r bg-sidebar transition-[width] duration-200 md:block", collapsed ? "w-[68px]" : "w-64")}>
        <div className="flex h-full flex-col">
          <div className="flex-1">
            <Sidebar collapsed={collapsed} />
          </div>
          <button
            type="button"
            onClick={() => {
              setCollapsed(!collapsed);
              setSidebarCollapsed(!collapsed);
            }}
            className="m-2 flex items-center justify-center gap-2 rounded-lg py-2 text-xs text-muted-fg hover:bg-muted"
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <ChevronsRight className="h-4 w-4" /> : <><ChevronsLeft className="h-4 w-4" /> Collapse</>}
          </button>
        </div>
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-40 md:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setMobileOpen(false)} aria-hidden />
          <aside className="absolute left-0 top-0 h-full w-72 max-w-[85vw] animate-fade-in border-r bg-sidebar">
            <button type="button" aria-label="Close menu" onClick={() => setMobileOpen(false)} className="absolute right-3 top-4 rounded-md p-1.5 text-muted-fg hover:bg-muted">
              <X className="h-4 w-4" />
            </button>
            <Sidebar collapsed={false} onNavigate={() => setMobileOpen(false)} />
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-16 shrink-0 items-center gap-2 border-b bg-card/80 px-3 backdrop-blur sm:px-5">
          <button type="button" className="rounded-lg p-2 text-muted-fg hover:bg-muted md:hidden" aria-label="Open menu" onClick={() => setMobileOpen(true)}>
            <Menu className="h-5 w-5" />
          </button>
          <p className="truncate text-sm font-medium text-muted-fg">{current?.label}</p>
          <div className="flex-1" />
          <button
            type="button"
            onClick={() => setPaletteOpen(true)}
            className="hidden h-9 items-center gap-2 rounded-lg border bg-bg px-3 text-sm text-muted-fg hover:border-fg/20 sm:flex"
          >
            <Search className="h-4 w-4" /> Jump to... <Kbd>Ctrl K</Kbd>
          </button>
          <button type="button" onClick={() => setPaletteOpen(true)} aria-label="Open command palette" className="rounded-lg p-2 text-muted-fg hover:bg-muted sm:hidden">
            <Search className="h-5 w-5" />
          </button>
          <button type="button" onClick={toggle} aria-label={`Switch to ${resolved === "dark" ? "light" : "dark"} theme`} className="rounded-lg p-2 text-muted-fg hover:bg-muted">
            {resolved === "dark" ? <Sun className="h-5 w-5" /> : <Moon className="h-5 w-5" />}
          </button>
          <div className="hidden items-center gap-2 border-l pl-3 sm:flex">
            <div className="grid h-8 w-8 place-items-center rounded-full bg-primary/15 text-xs font-semibold uppercase text-primary" aria-hidden>
              {(me?.user_id ?? "?").slice(0, 2)}
            </div>
            <div className="hidden leading-tight lg:block">
              <p className="max-w-[160px] truncate text-sm font-medium">{me?.user_id}</p>
              <p className="text-xs capitalize text-muted-fg">{me?.role}</p>
            </div>
          </div>
          <button type="button" onClick={signOut} aria-label="Sign out" title="Sign out" className="rounded-lg p-2 text-muted-fg hover:bg-muted">
            <LogOut className="h-5 w-5" />
          </button>
        </header>
        <main id="main" className="min-h-0 flex-1 overflow-y-auto scrollbar-thin">
          <Outlet />
        </main>
      </div>
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
    </div>
  );
}
