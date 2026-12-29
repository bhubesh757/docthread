import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../lib/auth";
import { ThemeProvider } from "../lib/theme";
import { NewKeyReveal } from "./Admin";
import { metricRows } from "./Evaluation";
import { SignInPage } from "./SignIn";

function wrap(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <MemoryRouter initialEntries={["/signin"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
          <AuthProvider>{ui}</AuthProvider>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

afterEach(() => vi.unstubAllGlobals());

describe("SignInPage", () => {
  it("shows SSO when the server advertises OIDC and a clear error for a bad key", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/v1/info")) return json(200, { name: "docthread", version: "1.0.0", mode: "mock", features: ["oidc"], oidc: { login_url: "https://idp.example/login" } });
        if (url.endsWith("/v1/auth/token")) return json(401, { error: { code: "unauthorized", message: "invalid key" } });
        return json(404, {});
      }),
    );
    wrap(<SignInPage />);
    expect(await screen.findByRole("button", { name: /Sign in with SSO/ })).toBeEnabled();
    expect(screen.getByText("mock mode")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("API key"), "sk_live_wrong");
    await userEvent.click(screen.getByRole("button", { name: /Continue/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That API key was not accepted");
    expect(sessionStorage.getItem("docthread.token")).toBeNull();
  });

  it("stores the JWT in sessionStorage after a successful exchange", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/v1/info")) return json(200, { name: "docthread", version: "1.0.0", mode: "mock", features: [] });
        if (url.endsWith("/v1/auth/token")) return json(200, { access_token: "jwt.ok", token_type: "bearer", expires_in: 900 });
        return json(200, { user_id: "u1", tenant_id: "t1", role: "member", groups: [], auth_method: "jwt", permissions: [] });
      }),
    );
    wrap(<SignInPage />);
    expect(screen.queryByRole("button", { name: /Sign in with SSO/ })).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("API key"), "sk_live_good");
    await userEvent.click(screen.getByRole("button", { name: /Continue/ }));
    await waitFor(() => expect(sessionStorage.getItem("docthread.token")).toBe("jwt.ok"));
    expect(localStorage.getItem("docthread.token")).toBeNull();
  });
});

describe("NewKeyReveal", () => {
  it("shows the key once with a copy button", async () => {
    const writeText = vi.fn(async () => {});
    Object.assign(navigator, { clipboard: { writeText } });
    const onDone = vi.fn();
    render(<NewKeyReveal created={{ id: "k1", name: "ci", prefix: "sk_live_ab", key: "sk_live_absecret" }} onDone={onDone} />);
    expect(screen.getByTestId("new-key")).toHaveTextContent("sk_live_absecret");
    expect(screen.getByText(/shown only once/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Copy key" }));
    expect(writeText).toHaveBeenCalledWith("sk_live_absecret");
    await userEvent.click(screen.getByRole("button", { name: "I saved it" }));
    expect(onDone).toHaveBeenCalled();
  });
});

describe("metricRows", () => {
  it("compares metrics to report or default thresholds", () => {
    const rows = metricRows({ metrics: { hit_rate: 0.9, "recall@k": 0.5, mrr: 0.7 }, thresholds: { "recall@k": 0.6 } });
    const by = Object.fromEntries(rows.map((r) => [r.key, r]));
    expect(by.hit_rate.pass).toBe(true);
    expect(by.recall_at_k).toMatchObject({ value: 0.5, threshold: 0.6, pass: false });
    expect(by.faithfulness.pass).toBeUndefined();
  });
});
