import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { DocThreadApi } from "../../lib/api";
import type { Answer, StreamEvent } from "../../lib/types";
import { Composer } from "../../pages/Chat";
import { linkCitations, Markdown } from "./Markdown";
import { MessageView } from "./MessageView";
import { followUps, type ChatMessage } from "./types";
import { useChat } from "./useChat";

const answer: Answer = {
  answer: "A late fee of 2% applies [1].",
  citations: [{ chunk_id: "c_1", source: "billing-policy.md", label: "billing-policy.md · Late payments", quote: "A late fee of 2%", score: 0.91 }],
  confidence: 0.82,
  route: "documents",
  grounded: false,
  grounding_score: 0.21,
  cached: true,
  refused: false,
  usage: { prompt_tokens: 10, completion_tokens: 5, cost_usd: 0, model: "fake" },
  request_id: "req_1",
  session_id: "s_1",
  trace: [],
  latency_ms: 42,
};

describe("Markdown citations", () => {
  it("links bare [n] markers but leaves real links alone", () => {
    expect(linkCitations("See [1] and [2].")).toBe("See [1](#cite-1) and [2](#cite-2).");
    expect(linkCitations("[docs](https://x)")).toBe("[docs](https://x)");
  });

  it("numbers chunk-id citations by their position in the answer's citations", () => {
    expect(linkCitations("Fee is 2% [c_ab12]. Cap is $25 [c_cd34, c_ab12]. Odd [c_zz99].", ["c_ab12", "c_cd34"])).toBe(
      "Fee is 2% [1](#cite-1). Cap is $25 [2](#cite-2)[1](#cite-1). Odd [?](#cite-0).",
    );
  });

  it("renders citation chips that open the source", async () => {
    const onCitation = vi.fn();
    render(<Markdown content="Late fee is 2% [1]." citationCount={1} onCitation={onCitation} />);
    await userEvent.click(screen.getByRole("button", { name: "Open source 1" }));
    expect(onCitation).toHaveBeenCalledWith(0);
  });
});

describe("MessageView", () => {
  const msg: ChatMessage = {
    id: "m1",
    role: "assistant",
    content: answer.answer,
    citations: answer.citations,
    status: "done",
    answer,
    route: "documents",
    requestId: "req_1",
  };

  it("shows badges, grounding warning, chips and feedback", async () => {
    const onFeedback = vi.fn();
    const onCitation = vi.fn();
    render(<MessageView message={msg} isLast onCitation={onCitation} onFeedback={onFeedback} onFollowUp={vi.fn()} />);
    expect(screen.getByText("82% confidence")).toBeInTheDocument();
    expect(screen.getByText("cached")).toBeInTheDocument();
    expect(screen.getByText(/may not be supported by the sources/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Bad answer" }));
    expect(onFeedback).toHaveBeenCalledWith(msg, "down");
    await userEvent.click(screen.getByText("billing-policy.md"));
    expect(onCitation).toHaveBeenCalledWith(msg, 0);
    expect(screen.getByText("What else does the billing policy document say?")).toBeInTheDocument();
  });

  it("shows an error state", () => {
    render(
      <MessageView message={{ ...msg, status: "error", error: "LLM down", answer: undefined }} isLast onCitation={vi.fn()} onFeedback={vi.fn()} onFollowUp={vi.fn()} />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("LLM down");
  });
});

describe("followUps", () => {
  it("prefers server suggestions", () => {
    expect(followUps({ ...answer, suggestions: ["a", "b", "c", "d"] }, [])).toEqual(["a", "b", "c"]);
    expect(followUps(undefined, [])).toEqual([]);
  });
});

describe("Composer", () => {
  it("sends on Enter, keeps Shift+Enter, and shows Stop while streaming", async () => {
    const onSend = vi.fn();
    const onStop = vi.fn();
    const { rerender } = render(<Composer onSend={onSend} onStop={onStop} streaming={false} />);
    const box = screen.getByLabelText("Your question");
    await userEvent.type(box, "late fee?{Enter}");
    expect(onSend).toHaveBeenCalledWith("late fee?");
    expect(box).toHaveValue("");
    rerender(<Composer onSend={onSend} onStop={onStop} streaming />);
    await userEvent.click(screen.getByRole("button", { name: "Stop generating" }));
    expect(onStop).toHaveBeenCalled();
  });
});

function fakeClient(impl: (onEvent: (e: StreamEvent) => void, signal?: AbortSignal) => Promise<Answer | null>) {
  return { chatStream: (_b: unknown, onEvent: (e: StreamEvent) => void, signal?: AbortSignal) => impl(onEvent, signal) } as unknown as DocThreadApi;
}

describe("useChat", () => {
  it("folds stream events into the assistant message", async () => {
    const onSession = vi.fn();
    const client = fakeClient(async (emit) => {
      emit({ event: "meta", data: { request_id: "req_1", session_id: "s_new" } });
      emit({ event: "route", data: { route: "documents", reason: "" } });
      emit({ event: "token", data: { text: "A late " } });
      emit({ event: "token", data: { text: "fee." } });
      emit({ event: "done", data: answer });
      return answer;
    });
    const { result } = renderHook(() => useChat({ sessionId: null, onSession, client }));
    await act(() => result.current.send("late fee?"));
    const [user, bot] = result.current.messages;
    expect(user.content).toBe("late fee?");
    expect(bot).toMatchObject({ status: "done", content: answer.answer, route: "documents", requestId: "req_1" });
    expect(bot.citations).toHaveLength(1);
    expect(onSession).toHaveBeenCalledWith("s_new");
    expect(result.current.streaming).toBe(false);
  });

  it("marks the answer stopped when the user aborts", async () => {
    const client = fakeClient(
      (emit, signal) =>
        new Promise((_resolve, reject) => {
          emit({ event: "token", data: { text: "partial" } });
          signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    );
    const { result } = renderHook(() => useChat({ sessionId: "s1", client }));
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.send("q");
    });
    await waitFor(() => expect(result.current.streaming).toBe(true));
    act(() => result.current.stop());
    await act(() => pending);
    expect(result.current.messages[1]).toMatchObject({ status: "stopped", content: "partial" });
  });

  it("records an error event", async () => {
    const client = fakeClient(async (emit) => {
      emit({ event: "error", data: { code: "provider_error", message: "LLM unavailable" } });
      return null;
    });
    const { result } = renderHook(() => useChat({ sessionId: null, client }));
    await act(() => result.current.send("q"));
    expect(result.current.messages[1]).toMatchObject({ status: "error", error: "LLM unavailable" });
  });
});

