"""Serves the built web app (web/dist) at /app with single-page-app fallback to index.html."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse, Response


def mount_web(app: FastAPI, dist: str | Path) -> bool:
    root = Path(dist).resolve()
    index = root / "index.html"
    if not index.is_file():
        return False

    @app.get("/", include_in_schema=False)
    def _root() -> Response:
        return RedirectResponse("/app/", status_code=307)

    @app.get("/app", include_in_schema=False)
    @app.get("/app/{path:path}", include_in_schema=False)
    def _spa(path: str = "") -> Response:
        target = (root / path).resolve() if path else index
        if target.is_relative_to(root) and target.is_file():
            cache = "public, max-age=31536000, immutable" if "/assets/" in f"/{path}" else "no-cache"
            return FileResponse(target, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return True
