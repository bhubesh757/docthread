"""The `docthread` command: run the API, workers and MCP server, and drive the platform from a terminal.

    docthread serve                      # API + web app on :8000
    docthread seed-demo                  # demo SQL db + sample docs in tenant "default"
    docthread ask "What is the late payment fee?" --stream
    docthread doctor                     # check config and connectivity

Commands that act on data run as an internal owner of --tenant (default "default"). They are for operators
on the server itself; remote users go through the API with an API key.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from docthread import __version__
from docthread.core.models import Principal

SAMPLE_DOCS = Path("data/sample/docs")
SAMPLE_GROUPS = {"field-crew-safety.md": ["field-crew"]}
DEFAULT_TENANT = "default"
PASSTHROUGH = ("worker", "scheduler")  # their own flags go to docthread.workers.*


# ----------------------------------------------------------------------------- helpers
def _container(args: argparse.Namespace) -> Any:
    if getattr(args, "_container", None) is not None:
        return args._container
    from docthread.container import get_container

    return get_container()


def _out(args: argparse.Namespace, data: Any) -> None:
    out = getattr(args, "_stdout", None) or sys.stdout
    if isinstance(data, str):
        out.write(data + "\n")
    else:
        out.write(json.dumps(data, indent=2, default=str) + "\n")
    out.flush()


def operator(tenant: str, groups: list[str] | None = None) -> Principal:
    """The CLI acts as an internal owner of one tenant (local operator access, audited as user 'cli')."""
    return Principal(
        user_id="cli", tenant_id=tenant, role="owner", groups=groups or [], auth_method="internal"
    )


def _dump(obj: Any) -> Any:
    from docthread.api.deps import to_dict

    return to_dict(obj)


def _split(raw: str | None) -> list[str] | None:
    items = [g.strip() for g in (raw or "").split(",") if g.strip()]
    return items or None


# ----------------------------------------------------------------------------- commands
def cmd_version(args: argparse.Namespace) -> int:
    _out(args, f"docthread {__version__}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run(
        "docthread.api.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        reload=args.reload,
        workers=None if args.reload else args.workers,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    """Delegates to docthread.workers.worker (flags: --poll, --once, --interval)."""
    from docthread.workers import worker

    return int(worker.main(args.rest) or 0)


def cmd_scheduler(args: argparse.Namespace) -> int:
    """Delegates to docthread.workers.scheduler (flags: --once, --interval)."""
    from docthread.workers import scheduler

    return int(scheduler.main(args.rest) or 0)


def cmd_ingest(args: argparse.Namespace) -> int:
    c = _container(args)
    results = c.ingestor.ingest_path(args.path, operator(args.tenant), groups=_split(args.groups))
    rows = [_dump(r) for r in results]
    _out(args, rows)
    return 0 if rows else 1


def cmd_ask(args: argparse.Namespace) -> int:
    c = _container(args)
    p = operator(args.tenant, _split(args.groups))
    out = getattr(args, "_stdout", None) or sys.stdout
    if args.stream:
        for ev in c.pipeline.stream(args.question, p, session_id=args.session):
            name, data = ev.get("event"), _dump(ev.get("data", {}))
            if name == "token":
                out.write(data.get("text", ""))
            elif name == "sources":
                out.write(
                    "\n\nSources:\n" + "".join(f"  - {x['label']}\n" for x in data.get("citations", []))
                )
            elif name == "error":
                out.write(f"\nerror: {data.get('code')}: {data.get('message')}\n")
                return 1
        out.write("\n")
        out.flush()
        return 0
    _out(args, _dump(c.pipeline.ask(args.question, p, session_id=args.session)))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    from docthread.api.routers.search import run_search

    c = _container(args)
    res = run_search(c, operator(args.tenant, _split(args.groups)), args.query, args.top_k)
    _out(args, res.model_dump())
    return 0


def gate_failures(summary: dict[str, Any], thresholds: dict[str, Any]) -> list[str]:
    """`min_hit_rate: 0.8` means summary['hit_rate'] >= 0.8; `max_false_refusal` means <=."""
    aliases = {"refusal": "refusal_accuracy", "false_refusal": "false_refusal_rate"}
    failures = []
    for key, limit in thresholds.items():
        kind, _, metric = key.partition("_")
        if kind not in ("min", "max") or limit is None:
            continue
        name = aliases.get(metric, metric)
        value = summary.get(name)
        if value is None:
            continue
        if (kind == "min" and value < float(limit)) or (kind == "max" and value > float(limit)):
            failures.append(f"{name} = {value:.3f} ({kind} {float(limit):.3f})")
    return failures


def cmd_eval(args: argparse.Namespace) -> int:
    from docthread.evaluation.runner import run_eval

    c = _container(args)
    report = run_eval(c, args.dataset, args.k)
    summary = report.get("summary", {})
    _out(args, {"run_id": report.get("run_id"), "summary": summary, "paths": report.get("paths")})
    if not args.gate:
        return 0
    from docthread.evaluation.dataset import load_thresholds

    failures = gate_failures(summary, load_thresholds())
    _out(args, "GATE PASS" if not failures else "GATE FAIL\n" + "\n".join(f"  - {f}" for f in failures))
    return 1 if failures else 0


def _ensure_tenant(c: Any, tenant: str, name: str, email: str) -> str | None:
    """Create the tenant if missing; returns the new owner key (printed once) or None if it existed."""
    from docthread.core.errors import NotFound

    try:
        c.auth.get_tenant(tenant)
        return None
    except NotFound:
        _, key = c.auth.create_tenant(name, email, tenant_id=tenant)
        return key


def cmd_seed_demo(args: argparse.Namespace) -> int:
    c = _container(args)
    try:
        from docthread.agents.sql_seed import seed

        db_path = seed(c.settings.sql_route_db)
        _out(args, f"SQL demo database: {db_path}")
    except ImportError:
        _out(args, "SQL seed not available; skipping")
    c.auth.ensure_bootstrap()  # with DOCTHREAD_BOOTSTRAP_ADMIN_KEY set, this creates tenant "default"
    key = _ensure_tenant(c, args.tenant, "Brightvale Energy (demo)", args.admin_email)
    if key:
        _out(args, f"Created tenant {args.tenant!r}. Owner API key (shown once, store it safely):\n  {key}")
    docs = Path(args.docs)
    p = operator(args.tenant)
    total = 0
    for f in sorted(docs.glob("*")):
        if not f.is_file() or f.name.startswith("."):
            continue
        r = _dump(
            c.ingestor.ingest_bytes(f.read_bytes(), f.name, p, groups=SAMPLE_GROUPS.get(f.name, ["public"]))
        )
        total += int(r.get("chunks", 0) or 0)
        _out(args, f"  {f.name}: {r.get('chunks', 0)} chunks{' (unchanged)' if r.get('skipped') else ''}")
    _out(args, f"Seeded tenant {args.tenant!r} with {total} chunks from {docs}")
    return 0


def cmd_create_tenant(args: argparse.Namespace) -> int:
    c = _container(args)
    tenant, key = c.auth.create_tenant(args.name, args.admin_email, tenant_id=args.id)
    _out(
        args,
        {
            "tenant": _dump(tenant),
            "owner_api_key": key,
            "note": "The key is shown once. Store it in your secret manager.",
        },
    )
    return 0


def _tenant_owner(c: Any, tenant: str) -> Principal:
    users = c.auth.list_users(operator(tenant))
    owners = [u for u in users if u.get("role") == "owner" and not u.get("disabled")]
    if not owners:
        raise SystemExit(f"tenant {tenant!r} has no active owner; create it with `docthread create-tenant`")
    u = owners[0]
    return Principal(
        user_id=u["id"],
        tenant_id=tenant,
        role="owner",
        groups=list(u.get("groups") or []),
        auth_method="internal",
    )


def cmd_create_key(args: argparse.Namespace) -> int:
    c = _container(args)
    owner = _tenant_owner(c, args.tenant)
    record, key = c.auth.create_api_key(
        owner,
        name=args.name,
        role=args.role,
        groups=_split(args.groups),
        expires_in_days=args.expires_in_days,
    )
    _out(
        args,
        {
            "id": _dump(record).get("id"),
            "name": args.name,
            "role": args.role or "owner",
            "key": key,
            "note": "The key is shown once.",
        },
    )
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from docthread.mcp_server.server import run_http, run_stdio
    from docthread.observability.logging import configure_logging

    c = _container(args)
    configure_logging(c.settings, stream=sys.stderr)  # stdout carries the MCP protocol in stdio mode
    if args.http:
        run_http(c, host=args.host, port=args.port)
    else:
        run_stdio(c)
    return 0


def doctor_checks(c: Any) -> list[tuple[str, bool, str]]:
    """(name, ok, detail) rows. Never prints secret values."""
    s = c.settings
    rows: list[tuple[str, bool, str]] = [
        ("version", True, __version__),
        ("mode", True, f"{s.mode} / env {s.env}"),
    ]
    rows.append(("database", _safe(c.db.ping), s.database_url.split("@")[-1]))
    rows.append(("vector store", _safe(lambda: _healthy(c.store.health())), s.vector_store))
    rows.append(
        (
            "llm",
            s.mode == "mock" or s.llm_provider == "ollama" or bool(s.llm_api_key),
            f"{s.llm_provider}:{s.llm_model}" + ("" if s.mode == "mock" else " (needs DOCTHREAD_LLM_API_KEY)"),
        )
    )
    weak = s.jwt_secret.get_secret_value() == "change-me-in-prod-please-32-bytes-min"
    rows.append(
        (
            "jwt secret",
            not (weak and s.env in ("staging", "prod")),
            "default value (set DOCTHREAD_JWT_SECRET)" if weak else "set",
        )
    )
    rows.append(("bootstrap key", True, "set" if s.bootstrap_admin_key else "not set (tenants via CLI only)"))
    rows.append(
        (
            "redis",
            s.redis_url is None or _safe(lambda: _redis_ping(s.redis_url)),
            s.redis_url and "configured" or "not configured",
        )
    )
    try:
        import mcp  # noqa: F401

        rows.append(("mcp sdk", True, "installed"))
    except ImportError:
        rows.append(("mcp sdk", True, "not installed (pip install 'docthread[mcp]')"))
    web = Path(getattr(s, "web_dist", "web/dist"))
    rows.append(("web app", True, f"{web} {'found' if (web / 'index.html').is_file() else 'not built'}"))
    return rows


def _healthy(h: Any) -> bool:
    return bool(h.get("ok", h.get("status", "ok") in ("ok", "up"))) if isinstance(h, dict) else bool(h)


def _redis_ping(url: str) -> bool:
    import redis

    return bool(redis.Redis.from_url(url, socket_connect_timeout=2).ping())


def _safe(fn: Any) -> bool:
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001 - doctor reports, never crashes
        return False


def cmd_doctor(args: argparse.Namespace) -> int:
    rows = doctor_checks(_container(args))
    for name, ok, detail in rows:
        _out(args, f"[{'ok' if ok else 'FAIL'}] {name:<14} {detail}")
    failed = [r for r in rows if not r[1]]
    _out(args, "All checks passed." if not failed else f"{len(failed)} check(s) failed.")
    return 1 if failed else 0


# ----------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="docthread", description="DocThread enterprise RAG platform")
    p.add_argument("--version", action="version", version=f"docthread {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name: str, fn: Any, help_: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.set_defaults(func=fn)
        return sp

    def tenant_arg(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--tenant", default=DEFAULT_TENANT, help="tenant id (default: default)")

    sp = add("serve", cmd_serve, "Run the API and web app with uvicorn")
    sp.add_argument("--host", default=os.environ.get("DOCTHREAD_HOST", "127.0.0.1"))
    sp.add_argument("--port", type=int, default=int(os.environ.get("DOCTHREAD_PORT", "8000")))
    sp.add_argument("--workers", type=int, default=1)
    sp.add_argument("--reload", action="store_true", help="auto-reload on code changes (dev only)")
    add("worker", cmd_worker, "Run a background job worker; extra flags (--once, --poll) are passed on")
    add("scheduler", cmd_scheduler, "Run the stale-document scheduler; extra flags (--once) are passed on")
    sp = add("ingest", cmd_ingest, "Ingest a file or directory")
    sp.add_argument("path")
    sp.add_argument("--groups", help="comma list, e.g. public,field-crew")
    tenant_arg(sp)
    sp = add("ask", cmd_ask, "Ask a question")
    sp.add_argument("question")
    sp.add_argument("--stream", action="store_true")
    sp.add_argument("--session")
    sp.add_argument("--groups", help="act as a user in these groups")
    tenant_arg(sp)
    sp = add("search", cmd_search, "Hybrid search without generation")
    sp.add_argument("query")
    sp.add_argument("--top-k", type=int, default=5)
    sp.add_argument("--groups")
    tenant_arg(sp)
    sp = add("eval", cmd_eval, "Run the evaluation dataset")
    sp.add_argument("--dataset", default="golden")
    sp.add_argument("--k", type=int, default=5)
    sp.add_argument("--gate", action="store_true", help="exit 1 when data/eval/thresholds.yaml is not met")
    sp = add("seed-demo", cmd_seed_demo, "Create the demo SQL db and ingest data/sample/docs")
    sp.add_argument("--docs", default=str(SAMPLE_DOCS))
    sp.add_argument("--admin-email", default="admin@brightvale.example")
    tenant_arg(sp)
    sp = add("create-tenant", cmd_create_tenant, "Create a tenant and print its owner API key")
    sp.add_argument("name")
    sp.add_argument("--admin-email", required=True)
    sp.add_argument("--id", help="tenant id (default: generated)")
    sp = add("create-key", cmd_create_key, "Create an API key for a tenant")
    sp.add_argument("--name", required=True)
    sp.add_argument("--role", choices=["owner", "admin", "member", "viewer", "service"])
    sp.add_argument("--groups")
    sp.add_argument("--expires-in-days", type=int)
    tenant_arg(sp)
    sp = add("mcp", cmd_mcp, "Run the MCP server (stdio by default)")
    sp.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    add("doctor", cmd_doctor, "Check configuration and connectivity")
    add("version", cmd_version, "Print the version")
    return p


def main(argv: list[str] | None = None, *, container: Any = None, stdout: Any = None) -> int:
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra and args.command not in PASSTHROUGH:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    args.rest = extra
    args._container, args._stdout = container, stdout
    from docthread.core.errors import DocThreadError

    try:
        return int(args.func(args) or 0)
    except DocThreadError as exc:
        _out(args, f"error: {exc.code}: {exc.message}")
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
