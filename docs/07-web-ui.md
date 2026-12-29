# 07 - Web UI: the DocThread console

A React app in `web/` that lets people sign in, chat with streamed and cited answers, manage the knowledge base, inspect retrieval, run admin tasks and watch usage, all through the public REST API.

## Where this sits

```mermaid
flowchart LR
    U[Browser] -->|"/app/*"| SPA["React app<br/>web/dist (Vite build)"]
    SPA -->|"fetch + Bearer JWT"| API["FastAPI /v1/*"]
    SPA -->|"POST /v1/chat stream=true<br/>Server-Sent Events"| API
    subgraph Dev["Local dev"]
      VITE["Vite :5173<br/>proxy /v1, /healthz, /readyz"] --> APIDEV["API :8000"]
    end
    subgraph Prod["Production"]
      NGINX["nginx-unprivileged :8080<br/>serves /app, proxies /v1"] --> APIPROD["API service :8000"]
      APIPROD -->|"also serves web/dist at /app"| SPA2["same files"]
    end
    API --> P["AskPipeline, retriever,<br/>ingestion, auth"]
```

## Why

- The API is the product, but most people will meet DocThread through a screen. The console turns every API feature into something a tenant admin or employee can use without curl.
- It uses only the public API (`docs/dev/API_CONTRACT.md`). Anything the UI can do, your own app or the SDK can do too, and the UI never gets special access.
- It is a good reference client: the streaming code, error handling and auth flow are what you would copy into your own front end.

## How it works in DocThread

1. **Build and serving.** `web/vite.config.ts` sets `base: "/app/"`, so every asset URL starts with `/app/`. `src/main.tsx` uses `<BrowserRouter basename="/app">`. `npm run build` writes `web/dist`. The API mounts that folder at `/app` (`src/docthread/api/web.py`, `mount_web`), with single-page-app fallback to `index.html`. In Kubernetes or Compose you can instead run the `web` container (`web/Dockerfile`), which serves the same files with nginx.
2. **Design system.** `src/index.css` defines colour tokens as CSS variables (`--bg`, `--fg`, `--primary`, `--muted`...) for light mode and again under `.dark`. `tailwind.config.js` maps Tailwind colour names to those variables, so `bg-primary/10` works in both themes. Components in `src/components/ui/` (`Button`, `Card`, `Badge`, `Modal`, `Drawer`, `Table`, `Tabs`, `Switch`, `Skeleton`, `EmptyState`) use only tokens, never raw hex. Inter is bundled with `@fontsource-variable/inter`, so there is no call to a font CDN.
3. **Theme.** `src/lib/theme.tsx` (`ThemeProvider`, `useTheme`) stores `light`, `dark` or `system` in `localStorage["docthread.theme"]` and toggles the `dark` class on `<html>`. A tiny inline script in `index.html` applies the saved theme before React loads, so there is no flash of the wrong theme.
4. **Sign in.** `src/pages/SignIn.tsx` reads `GET /v1/info` (no auth) to show version and mode, and shows "Sign in with SSO" when `features.oidc` is on and the info carries a login URL. An API key is exchanged with `POST /v1/auth/token` (`api.exchangeKey`). The JWT goes to `src/lib/tokenStore.ts`: kept in memory and mirrored to `sessionStorage` (survives a reload of this tab, gone when the tab closes; never `localStorage`). The raw API key is never stored. After an SSO round trip the page also accepts `#access_token=...` in the URL fragment.
5. **Auth context.** `src/lib/auth.tsx` (`AuthProvider`) loads `GET /v1/auth/me` and `GET /v1/tenants/current` for the sidebar (tenant name, role badge). `isAdmin` (owner or admin) decides which menu items and routes exist (`AdminOnly` in `src/App.tsx`); the server still checks every call. Any 401 from the API calls `api.onUnauthorized`, which signs out.
6. **Typed API client.** `src/lib/api.ts` (`DocThreadApi`) has one method per endpoint, typed with `src/lib/types.ts`. Every non-2xx becomes an `ApiError` with `status`, `code`, `message`, `details`, `requestId` and `retryAfter`. A failed `fetch` (server down, CORS) becomes `status: 0, code: "network_error"` with a friendly message.
7. **Global errors and loading.** `src/main.tsx` builds one React Query client whose `QueryCache` and `MutationCache` call `toast.fromError` (`src/lib/toast.tsx`). So every failed request shows a toast with the error code and request id, which is what support needs to find the server log line. Queries can opt out with `meta: { silent: true }`. Lists show `SkeletonRows` while loading.
8. **Chat and streaming.** `src/pages/Chat.tsx` (`ChatPage`) plus `src/components/chat/`:
   - `useChat` (`useChat.ts`) appends the user message and an empty assistant message, then calls `api.chatStream(body, onEvent, signal)`.
   - `chatStream` sends `POST /v1/chat` with `stream: true` and `Accept: text/event-stream`, then reads `response.body` with a `ReadableStream` reader. `SSEParser` in `src/lib/sse.ts` buffers bytes, decodes UTF-8 with `stream: true` (so a character split across two chunks is not broken) and emits an event at each blank line.
   - Events arrive in the contract order `meta -> route -> retrieval -> token* -> sources -> done` (or `error`). `useChat` folds each one into the assistant message: `meta` gives the request id and, for a new chat, the session id (written to `?session=` in the URL); `token` appends text; `sources` sets the citations; `done` replaces the text with the final `Answer` and its confidence, route, cached flag and grounding.
   - **Stop** calls `AbortController.abort()`. The fetch rejects with `AbortError`, the message is marked "Stopped by you", and the server sees the client disconnect and stops generating.
   - `Markdown.tsx` renders answers with `react-markdown` + GFM. `linkCitations` turns the prompt's citation markers (`[c_4a9a0fb1b75a]`, or `[1]`) into numbered chips; a chip opens `SourcesDrawer.tsx` with the quote, source name and score of that citation.
   - `MessageView.tsx` shows the route, confidence (green 70%+, amber 40%+, red below), "cached" badge, a warning when `grounded` is false, copy, thumbs up/down (`POST /v1/feedback`) and follow-up suggestions (the server's `suggestions`, else questions about the cited sources).
   - Sessions: the left panel lists `GET /v1/sessions`; opening one loads `GET /v1/sessions/{id}`. Rename is local to the browser (`localStorage["docthread.sessionTitles"]`, the API has no rename). Delete calls `DELETE /v1/sessions/{id}` after a confirm dialog.
9. **Knowledge base** (`src/pages/Knowledge.tsx`). Drag and drop (or Browse) several files; each goes to `POST /v1/documents` as multipart with the selected groups. A 202 answer gives a `job_id`; `JobPoller` polls `GET /v1/jobs/{id}` every second until `succeeded` or `failed` and the progress bar moves queued -> running -> done. The sources table comes from `GET /v1/documents`, with a "stale" badge for anything in `GET /v1/documents/stale`, per-row re-index (`POST /v1/documents/reindex`) and delete with confirm.
10. **Search playground** (`src/pages/SearchPlayground.tsx`). Query, top k and query transform (`none`, `rewrite`, `multi-query`, `hyde`, `decompose`) go to `POST /v1/search`. Results show the fused score as a bar (scaled to the best hit), the raw score, the retriever label (`bm25+vector`, `vector`, `bm25`) and the queries the transform produced.
11. **Admin** (`src/pages/Admin.tsx`). Tabs for users (invite, change role, edit groups, enable/disable), groups (create), API keys (create with role, groups and expiry; the new key is shown once in `NewKeyReveal` with a copy button; revoke with confirm) and the audit log with a text filter.
12. **Insights** (`src/pages/Insights.tsx`). KPI tiles and Recharts charts from `GET /v1/admin/stats`, refreshed every 30 s. The "Open Grafana" button uses `grafana_url` from `/v1/info` when the server sends it, else the URL saved in Settings.
13. **Evaluation** (`src/pages/Evaluation.tsx`). "Run evaluation" calls `POST /v1/eval/run`; the cards compare each metric (hit rate, recall@k, MRR, precision@k, faithfulness, judge score, refusal accuracy) with its threshold. `normalizeEval` in `api.ts` maps the server's `{run_id, summary}` report to `{id, metrics}`. Default thresholds mirror `data/eval/thresholds.yaml`.
14. **Command palette.** `Ctrl+K` (or `Cmd+K`) opens `CommandPalette.tsx`: type to filter pages and actions (new chat, theme, sign out), arrow keys to move, Enter to run.
15. **Responsive and accessible.** The sidebar collapses to icons (remembered in `localStorage`) and becomes a slide-over menu below 768 px; chat sessions become a slide-over below 1024 px; tables scroll sideways. Layouts are checked down to 380 px wide. Every icon button has an `aria-label`, dialogs use `role="dialog"` and close on Escape, focus rings use the `--ring` token, and animations respect `prefers-reduced-motion`.

## Configuration

| Setting | Default | What it does |
|---|---|---|
| `DOCTHREAD_CORS_ORIGINS` (API) | `["http://localhost:5173","http://localhost:8000"]` | Origins allowed to call the API from a browser. Only needed when the UI runs on another origin than the API. |
| `DOCTHREAD_OIDC_ISSUER` (API) | unset | Turns on `features.oidc`, which shows the SSO button. |
| `DOCTHREAD_API_URL` (web container) | `http://api:8000` | Where the nginx in `web/Dockerfile` proxies `/v1`, `/healthz`, `/readyz`. |
| `DOCTHREAD_API_URL` (Vite dev) | `http://localhost:8000` | Proxy target for `npm run dev`. |
| Settings page: API base URL | empty (same origin) | Browser-side override, stored in `localStorage["docthread.apiBase"]`. |
| Settings page: Grafana URL | empty | Link target on Insights when the server does not send `grafana_url`. |

## Try it

1. Start the API in mock mode (no keys needed) and seed the sample data:
   ```bash
   cd /home/user/docthread && pip install -e '.[dev]'
   docthread seed-demo
   # Created tenant 'default'. Owner API key (shown once, store it safely):
   #   sk_live_...
   # Seeded tenant 'default' with 16 chunks from data/sample/docs
   docthread serve
   ```
2. Run the UI with hot reload in a second terminal:
   ```bash
   cd /home/user/docthread/web
   npm install
   npm run dev
   #   VITE v5.4.x  ready in 300 ms
   #   ->  Local:   http://localhost:5173/app/
   ```
   Open `http://localhost:5173/app/`, paste the owner key, click Continue. You land on Chat with four example questions about Brightvale Energy. Click "When is a late fee charged, and is it capped?" and watch the tokens stream, then click a numbered chip to open the source.
3. Build for production and let the API serve it:
   ```bash
   npm run build          # tsc --noEmit, then vite build -> web/dist
   # dist/index.html, dist/assets/index-<hash>.js, ...  built in ~5s
   cd .. && docthread serve   # now http://localhost:8000/app/ serves the built app
   ```
4. Or run the nginx container (needs Docker):
   ```bash
   docker build -t docthread-web web/
   docker run --rm -p 8080:8080 -e DOCTHREAD_API_URL=http://host.docker.internal:8000 docthread-web
   # http://localhost:8080/app/
   ```
5. Quality checks, exactly what CI should run:
   ```bash
   cd web
   npx tsc --noEmit       # no output means no type errors
   npm run lint           # no output means clean
   npm test -- --run      # Test Files  4 passed | 1 skipped (5)   Tests  32 passed | 1 skipped (33)
   ```

## Tests

`web/src/lib/sse.test.ts` (every split point of a stream, including inside multi-byte characters, CRLF, comments, ids, a stream without a final blank line, reading a `ReadableStream`), `web/src/lib/api.test.ts` (bearer header, no token to public endpoints, error body to `ApiError` with code, request id and `Retry-After`, plain-text errors, 401 callback, network errors, 204, path encoding, multipart upload, streaming and a rejected stream), `web/src/components/chat/chat.test.tsx` (citation linking for numbered and chunk-id markers, chips, `MessageView` badges and grounding warning, the `Composer` Enter/Stop behaviour, and `useChat` folding events, stopping and errors) and `web/src/pages/pages.test.tsx` (sign-in error state, SSO button, JWT in `sessionStorage` and not `localStorage`, the one-time key reveal, metric thresholds).

`web/src/lib/api.live.test.ts` runs the real client against a running server, including Stop:

```bash
DOCTHREAD_LIVE_URL=http://localhost:8000 DOCTHREAD_LIVE_KEY=sk_live_... npm test -- --run api.live
#  ✓ src/lib/api.live.test.ts (1 test)
```

## Production notes

- **Token storage.** The JWT lives in memory and `sessionStorage`, which JavaScript on the page can read. That is why the nginx config sends a strict `Content-Security-Policy` (scripts only from this origin) and why tokens are short-lived (`DOCTHREAD_JWT_TTL_S`, default 15 minutes). When the token expires the next call gets 401 and the UI signs out; sign in again or use SSO.
- **Streaming through proxies.** Any proxy between the browser and the API must not buffer `text/event-stream`. `web/nginx.conf` sets `proxy_buffering off` and a 300 s read timeout. If answers appear all at once at the end, a proxy is buffering (common with some ingress controllers: set `nginx.ingress.kubernetes.io/proxy-buffering: "off"`).
- **Separate origins.** If you host the UI on another domain than the API, add it to `DOCTHREAD_CORS_ORIGINS` and widen `connect-src` in the CSP. Same origin is simpler and safer.
- **Read-only container.** The web image renders its config into `/tmp` and runs as user 101, so it works with `readOnlyRootFilesystem: true` and a `/tmp` emptyDir.
- **What the UI does not protect.** Hiding the Admin menu is convenience only; the API enforces roles and groups on every request.
- **Failure modes.** API down: sign-in shows "API not reachable", other pages show a toast with `network_error`. Guardrail block: the assistant message shows the server message (for example "Your message was blocked by a guardrail.") with the request id. Rate limit: toast with `rate_limited (429)`.

## Build on it

- [ ] Add a "Copy as cURL" button to the Search playground that prints the exact `POST /v1/search` call.
- [ ] Show the `trace` steps of an answer (route, retrieval, rerank, generate timings) in a collapsible panel under each message.
- [ ] Add a Prompts page that lists `GET /v1/prompts` and shows which version the chat uses.
- [ ] Write a component test for `KnowledgePage` that fakes a 202 upload and checks the progress row reaches "succeeded".

## Course mapping

Covers the "chat UI" branch of the DocuMind course from krishnaik06/AIsystemdesign (a chat front end on top of the RAG API), extended with streaming over SSE with Stop, citations, multi-tenant sign-in, admin, insights and evaluation screens. The code here is written fresh for DocThread.
