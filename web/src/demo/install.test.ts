import { describe, expect, it } from "vitest";
import { DocThreadApi } from "../lib/api";
import { installDemo } from "./install";

describe("demo mode fetch replay", () => {
  installDemo();
  const api = new DocThreadApi({ baseUrl: () => "" });

  it("streams a recorded cited answer for a suggested question", async () => {
    const events: string[] = [];
    const final = await api.chatStream({ question: "When is a late fee charged, and is it capped?" }, (e) => events.push(e.event));
    expect(events[0]).toBe("meta");
    expect(events).toContain("token");
    expect(final?.citations.length).toBeGreaterThan(0);
    expect(final?.answer).toMatch(/late fee/i);
  }, 20000);

  it("answers unknown questions with I don't know", async () => {
    const final = await api.chatStream({ question: "What is the capital of Peru?" }, () => {});
    expect(final?.refused).toBe(true);
  }, 20000);

  it("serves recorded admin data and keeps in-page writes", async () => {
    const docs = await api.listDocuments();
    expect(docs.map((d) => d.source)).toContain("billing-policy.md");
    const stats = await api.stats();
    expect(stats.documents).toBe(5);
    const before = (await api.listUsers()).length;
    await api.createUser({ email: "new.person@brightvale.example", role: "member", groups: ["public"] });
    expect((await api.listUsers()).length).toBe(before + 1);
  });
});
