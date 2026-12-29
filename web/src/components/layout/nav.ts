import { BarChart3, Database, FlaskConical, MessageSquareText, Search, Settings, ShieldCheck, type LucideIcon } from "lucide-react";

export interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  description: string;
  adminOnly?: boolean;
}

export const NAV: NavItem[] = [
  { to: "/chat", label: "Chat", icon: MessageSquareText, description: "Ask questions, get cited answers" },
  { to: "/knowledge", label: "Knowledge base", icon: Database, description: "Upload and manage sources" },
  { to: "/search", label: "Search playground", icon: Search, description: "Inspect hybrid retrieval" },
  { to: "/insights", label: "Insights", icon: BarChart3, description: "Usage, cost and quality", adminOnly: true },
  { to: "/evaluation", label: "Evaluation", icon: FlaskConical, description: "Retrieval and answer quality", adminOnly: true },
  { to: "/admin", label: "Admin", icon: ShieldCheck, description: "Users, groups, keys, audit", adminOnly: true },
  { to: "/settings", label: "Settings", icon: Settings, description: "API URL and theme" },
];
