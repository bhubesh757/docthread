import type { Answer, Citation } from "../../lib/types";

export type MessageStatus = "streaming" | "done" | "stopped" | "error";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: Citation[];
  status: MessageStatus;
  answer?: Answer;
  route?: string;
  retrieved?: number;
  requestId?: string;
  error?: string;
  feedback?: "up" | "down";
}

/** Follow-up ideas: the server's own suggestions if present, else questions about the cited sources. */
export function followUps(answer: Answer | undefined, citations: Citation[]): string[] {
  if (answer?.suggestions?.length) return answer.suggestions.slice(0, 3);
  const seen = new Set<string>();
  const out: string[] = [];
  for (const c of citations) {
    const name = c.source.replace(/\.[a-z0-9]+$/i, "").replace(/[-_]+/g, " ");
    if (seen.has(name)) continue;
    seen.add(name);
    out.push(`What else does the ${name} document say?`);
    if (out.length === 2) break;
  }
  if (citations.length) out.push("Summarise that in three bullet points");
  return out;
}
