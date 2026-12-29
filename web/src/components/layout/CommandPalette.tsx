import { CornerDownLeft, LogOut, Moon, Plus, Search, Sun } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../../lib/auth";
import { useTheme } from "../../lib/theme";
import { cn } from "../../lib/utils";
import { Kbd } from "../ui/primitives";
import { NAV } from "./nav";

interface Command {
  id: string;
  label: string;
  hint?: string;
  icon: ReactNode;
  run: () => void;
}

export function useCommandPaletteHotkey(setOpen: (fn: (v: boolean) => boolean) => void) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setOpen]);
}

export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const { isAdmin, signOut } = useAuth();
  const { resolved, toggle } = useTheme();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const commands = useMemo<Command[]>(() => {
    const go = NAV.filter((n) => !n.adminOnly || isAdmin).map((n) => ({
      id: `nav:${n.to}`,
      label: `Go to ${n.label}`,
      hint: n.description,
      icon: <n.icon className="h-4 w-4" />,
      run: () => navigate(n.to),
    }));
    return [
      { id: "new-chat", label: "New chat", hint: "Start a fresh session", icon: <Plus className="h-4 w-4" />, run: () => navigate("/chat?new=1") },
      ...go,
      {
        id: "theme",
        label: resolved === "dark" ? "Switch to light theme" : "Switch to dark theme",
        icon: resolved === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />,
        run: toggle,
      },
      { id: "signout", label: "Sign out", icon: <LogOut className="h-4 w-4" />, run: signOut },
    ];
  }, [isAdmin, navigate, resolved, toggle, signOut]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? commands.filter((c) => `${c.label} ${c.hint ?? ""}`.toLowerCase().includes(q)) : commands;
  }, [commands, query]);

  useEffect(() => {
    if (open) {
      setQuery("");
      setActive(0);
      window.setTimeout(() => inputRef.current?.focus(), 0);
    }
  }, [open]);

  useEffect(() => setActive(0), [query]);

  if (!open) return null;

  const run = (c: Command | undefined) => {
    if (!c) return;
    onClose();
    c.run();
  };

  return (
    <div className="fixed inset-0 z-[55] flex items-start justify-center px-4 pt-[12vh]">
      <div className="absolute inset-0 bg-black/40 backdrop-blur-[2px]" onClick={onClose} aria-hidden />
      <div role="dialog" aria-modal="true" aria-label="Command palette" className="card relative w-full max-w-lg animate-fade-in overflow-hidden shadow-pop">
        <div className="flex items-center gap-2 border-b px-4">
          <Search className="h-4 w-4 text-muted-fg" aria-hidden />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setActive((a) => Math.min(a + 1, filtered.length - 1));
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                setActive((a) => Math.max(a - 1, 0));
              } else if (e.key === "Enter") {
                e.preventDefault();
                run(filtered[active]);
              } else if (e.key === "Escape") {
                onClose();
              }
            }}
            placeholder="Type a command or page..."
            aria-label="Search commands"
            className="h-12 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-fg"
          />
          <Kbd>Esc</Kbd>
        </div>
        <ul role="listbox" className="max-h-80 overflow-y-auto p-2 scrollbar-thin">
          {filtered.length === 0 && <li className="px-3 py-6 text-center text-sm text-muted-fg">No matching commands</li>}
          {filtered.map((c, i) => (
            <li key={c.id} role="option" aria-selected={i === active}>
              <button
                type="button"
                onMouseEnter={() => setActive(i)}
                onClick={() => run(c)}
                className={cn(
                  "flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-sm",
                  i === active ? "bg-primary/10 text-fg" : "text-muted-fg",
                )}
              >
                <span className={cn(i === active ? "text-primary" : "")}>{c.icon}</span>
                <span className="flex-1">
                  <span className="block font-medium text-fg">{c.label}</span>
                  {c.hint && <span className="block text-xs">{c.hint}</span>}
                </span>
                {i === active && <CornerDownLeft className="h-3.5 w-3.5" aria-hidden />}
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
