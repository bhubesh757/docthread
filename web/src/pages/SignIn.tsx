import { useQuery } from "@tanstack/react-query";
import { AlertCircle, ArrowRight, Eye, EyeOff, KeyRound, Lock, Server, ShieldCheck } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { Button } from "../components/ui/Button";
import { Badge, Input } from "../components/ui/primitives";
import { api, ApiError, hasFeature, ssoUrl } from "../lib/api";
import { useAuth } from "../lib/auth";

/** After an SSO round-trip the API may hand the token back in the URL fragment: #access_token=... */
function tokenFromHash(hash: string): string | null {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  return params.get("access_token");
}

export function SignInPage() {
  const { token, signInWithKey, signInWithToken } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from ?? "/chat";
  const [apiKey, setApiKey] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const info = useQuery({ queryKey: ["info"], queryFn: api.info, retry: false, meta: { silent: true } });

  useEffect(() => {
    const t = tokenFromHash(window.location.hash);
    if (t) {
      window.history.replaceState(null, "", window.location.pathname);
      signInWithToken(t);
    }
  }, [signInWithToken]);

  if (token) return <Navigate to={from} replace />;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!apiKey.trim()) {
      setError("Enter an API key to continue.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await signInWithKey(apiKey);
      navigate(from, { replace: true });
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.status === 401 || err.status === 403 ? "That API key was not accepted. Check it and try again." : err.message);
      } else {
        setError("Sign-in failed. Please try again.");
      }
    } finally {
      setBusy(false);
    }
  };

  const sso = ssoUrl(info.data);
  const oidc = hasFeature(info.data, "oidc");

  return (
    <div className="grid min-h-full lg:grid-cols-[1.1fr_1fr]">
      <section className="relative hidden overflow-hidden bg-gradient-to-br from-[#1e1b4b] via-[#312e81] to-[#0c4a6e] p-12 text-white lg:flex lg:flex-col">
        <div className="absolute -right-24 -top-24 h-96 w-96 rounded-full bg-sky-400/20 blur-3xl" aria-hidden />
        <div className="absolute -bottom-32 left-10 h-96 w-96 rounded-full bg-indigo-400/20 blur-3xl" aria-hidden />
        <div className="relative flex items-center gap-2.5">
          <div className="grid h-9 w-9 place-items-center rounded-lg bg-white/15 font-bold">D</div>
          <span className="text-lg font-semibold">DocThread</span>
        </div>
        <div className="relative mt-auto max-w-md">
          <h1 className="text-4xl font-semibold leading-tight tracking-tight">Answers from your documents, with the receipts.</h1>
          <p className="mt-4 text-base text-white/75">
            Hybrid retrieval, cited and streamed answers, guardrails and per-tenant access control, in one platform you run in your own cluster.
          </p>
          <ul className="mt-8 space-y-3 text-sm text-white/85">
            <li className="flex items-center gap-3"><ShieldCheck className="h-4 w-4 text-sky-300" /> Tenant and group isolation on every search</li>
            <li className="flex items-center gap-3"><Lock className="h-4 w-4 text-sky-300" /> Short-lived tokens, kept only in this tab</li>
            <li className="flex items-center gap-3"><Server className="h-4 w-4 text-sky-300" /> Self-hosted models or your provider of choice</li>
          </ul>
        </div>
      </section>

      <section className="flex items-center justify-center p-6 sm:p-10">
        <div className="w-full max-w-sm">
          <div className="mb-8 lg:hidden">
            <div className="grid h-10 w-10 place-items-center rounded-xl bg-gradient-to-br from-primary to-accent font-bold text-white">D</div>
          </div>
          <h2 className="text-2xl font-semibold tracking-tight">Sign in</h2>
          <p className="mt-1 text-sm text-muted-fg">Use an API key from your tenant admin, or your company SSO.</p>
          {info.data && (
            <div className="mt-3 flex flex-wrap gap-1.5">
              <Badge tone="neutral">v{info.data.version}</Badge>
              <Badge tone={info.data.mode === "mock" ? "warning" : "success"}>{info.data.mode} mode</Badge>
            </div>
          )}
          {info.isError && (
            <p className="mt-3 flex items-center gap-1.5 text-xs text-warning">
              <AlertCircle className="h-3.5 w-3.5" /> API not reachable. Check the URL in <Link to="/settings" className="underline">settings</Link> after signing in, or start the server.
            </p>
          )}

          <form onSubmit={submit} className="mt-6 space-y-4" noValidate>
            <div>
              <label htmlFor="api-key" className="label">API key</label>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-fg" aria-hidden />
                <Input
                  id="api-key"
                  type={show ? "text" : "password"}
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="sk_live_..."
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  aria-invalid={!!error}
                  aria-describedby={error ? "signin-error" : undefined}
                  className="pl-9 pr-10 font-mono"
                />
                <button
                  type="button"
                  onClick={() => setShow((s) => !s)}
                  aria-label={show ? "Hide API key" : "Show API key"}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-muted-fg hover:text-fg"
                >
                  {show ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </div>
            {error && (
              <div id="signin-error" role="alert" className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                {error}
              </div>
            )}
            <Button type="submit" className="w-full" loading={busy} icon={!busy ? <ArrowRight className="h-4 w-4" /> : undefined}>
              Continue
            </Button>
          </form>

          {oidc && (
            <>
              <div className="my-6 flex items-center gap-3 text-xs text-muted-fg">
                <span className="h-px flex-1 bg-border" /> or <span className="h-px flex-1 bg-border" />
              </div>
              <Button
                variant="outline"
                className="w-full"
                icon={<ShieldCheck className="h-4 w-4" />}
                disabled={!sso}
                title={sso ? undefined : "The server enables OIDC but did not advertise a login URL"}
                onClick={() => sso && window.location.assign(sso)}
              >
                Sign in with SSO
              </Button>
            </>
          )}
          <p className="mt-8 text-xs text-muted-fg">
            Your key is exchanged for a short-lived token. The key itself is never stored in the browser.
          </p>
        </div>
      </section>
    </div>
  );
}
