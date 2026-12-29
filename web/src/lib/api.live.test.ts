// @vitest-environment node
// Optional end-to-end check of the typed client against a running API. Skipped unless you set:
//   DOCTHREAD_LIVE_URL=http://localhost:8000 DOCTHREAD_LIVE_KEY=sk_live_... npm test -- --run api.live
import { describe, expect, it } from "vitest";
import { DocThreadApi } from "./api";
import type { StreamEvent } from "./types";

const URL = process.env.DOCTHREAD_LIVE_URL;
const KEY = process.env.DOCTHREAD_LIVE_KEY;

describe.skipIf(!URL || !KEY)("live API", () => {
  let token: string | null = null;
  const api = new DocThreadApi({ baseUrl: () => URL!, token: () => token });

  it("exchanges the key, lists documents and streams an answer", async () => {
    const info = await api.info();
    expect(info.version).toBeTruthy();
    token = (await api.exchangeKey(KEY!)).access_token;
    const me = await api.me();
    expect(me.tenant_id).toBeTruthy();
    expect(Array.isArray(await api.listDocuments())).toBe(true);

    const events: StreamEvent[] = [];
    const answer = await api.chatStream({ question: "When is a late fee charged?" }, (e) => events.push(e));
    const names = events.map((e) => e.event);
    expect(names[0]).toBe("meta");
    expect(names).toContain("done");
    expect(answer?.answer.length).toBeGreaterThan(0);

    const ctrl = new AbortController();
    let tokens = 0;
    const stopped = api
      .chatStream({ question: "Summarise the billing policy" }, (e) => {
        if (e.event === "token" && ++tokens === 2) ctrl.abort();
      }, ctrl.signal)
      .catch((e: Error) => e.name);
    expect(await stopped).toBe("AbortError");
  });
});
