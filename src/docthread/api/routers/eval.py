"""Run the evaluation suite (admin) and list past reports."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from docthread.api.deps import get_container, require_permission
from docthread.api.schemas import ERRORS, EvalRequest
from docthread.core.errors import DocThreadError
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/eval", tags=["eval"], responses=ERRORS)


class NotImplementedYet(DocThreadError):
    status_code = 501
    code = "not_implemented"


def _runner() -> Any:
    try:
        from docthread.evaluation import runner
    except ImportError as exc:
        raise NotImplementedYet("Evaluation module is not installed") from exc
    return runner


@router.post("/run", response_model=dict[str, Any], summary="Run an eval dataset (admin)")
async def run(
    body: EvalRequest | None = None,
    principal: Principal = Depends(require_permission("eval:run")),
    c: Any = Depends(get_container),
) -> dict[str, Any]:
    dataset = body.dataset if body else "golden"
    report = await run_in_threadpool(_runner().run_eval, c, dataset)
    c.auth.audit(principal, "eval.run", dataset, {"run_id": report.get("run_id")})
    return report


@router.get("/runs", response_model=list[dict[str, Any]], summary="Past eval reports")
def runs(
    principal: Principal = Depends(require_permission("eval:run")), c: Any = Depends(get_container)
) -> list:
    lister = getattr(_runner(), "list_runs", None)
    return lister(c) if lister else []
