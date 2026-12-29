import { memo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Turn citation markers into links the renderer swaps for numbered chips. The answer prompt cites chunk ids,
 * e.g. "[c_12]" or "[c_12, c_31]"; numbered markers like "[1]" are supported too. Chunk ids are numbered by
 * their position in `chunkIds` (the answer's citations); unknown ids become a disabled "?" chip.
 */
export function linkCitations(text: string, chunkIds: string[] = []): string {
  const numbered = text.replace(/\[(\d{1,2})\](?![(:])/g, "[$1](#cite-$1)");
  return numbered.replace(/\[((?:c_[A-Za-z0-9]+)(?:\s*[,;]\s*c_[A-Za-z0-9]+)*)\](?![(:])/g, (_m, ids: string) =>
    ids
      .split(/\s*[,;]\s*/)
      .map((id) => {
        const n = chunkIds.indexOf(id) + 1;
        return n > 0 ? `[${n}](#cite-${n})` : "[?](#cite-0)";
      })
      .join(""),
  );
}

interface Props {
  content: string;
  chunkIds?: string[];
  citationCount: number;
  onCitation: (index: number) => void;
}

export const Markdown = memo(function Markdown({ content, chunkIds, citationCount, onCitation }: Props) {
  return (
    <div className="prose-answer break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a({ href, children }) {
            if (href?.startsWith("#cite-")) {
              const n = Number(href.slice(6));
              const known = n >= 1 && n <= citationCount;
              return (
                <button
                  type="button"
                  onClick={() => known && onCitation(n - 1)}
                  disabled={!known}
                  aria-label={known ? `Open source ${n}` : "Unknown source"}
                  className="mx-0.5 inline-flex h-5 min-w-5 -translate-y-px items-center justify-center rounded-md bg-primary/10 px-1 align-middle text-[11px] font-semibold text-primary no-underline transition hover:bg-primary hover:text-primary-fg disabled:opacity-50"
                >
                  {known ? n : "?"}
                </button>
              );
            }
            return (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {children}
              </a>
            );
          },
        }}
      >
        {linkCitations(content, chunkIds)}
      </ReactMarkdown>
    </div>
  );
});
