"""DocThread Python SDK: typed sync and async clients for the DocThread RAG platform REST API.

Quick start::

    from docthread_sdk import Client

    with Client("http://localhost:8000", api_key="sk_live_...") as client:
        answer = client.chat.ask("When is a late fee charged?")
        print(answer.answer, [c.label for c in answer.citations])

Configuration falls back to the ``DOCTHREAD_BASE_URL`` and ``DOCTHREAD_API_KEY`` environment variables.
"""

from ._version import USER_AGENT, __version__
from .async_client import AsyncClient
from .client import Client
from .errors import (
    AuthenticationError,
    BadRequestError,
    BudgetExceededError,
    ConflictError,
    DocThreadAPIError,
    DocThreadConnectionError,
    DocThreadError,
    DocThreadTimeoutError,
    GuardrailBlockedError,
    JobFailedError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    StreamError,
    UnsupportedFileError,
    ValidationError,
)
from .models import (
    Answer,
    Citation,
    DoneEvent,
    ErrorEvent,
    IngestResult,
    Job,
    MetaEvent,
    RetrievalEvent,
    RouteEvent,
    SearchHit,
    SearchResponse,
    SourcesEvent,
    StreamEvent,
    TokenEvent,
    UnknownEvent,
)

__all__ = [
    "USER_AGENT",
    "Answer",
    "AsyncClient",
    "AuthenticationError",
    "BadRequestError",
    "BudgetExceededError",
    "Citation",
    "Client",
    "ConflictError",
    "DoneEvent",
    "ErrorEvent",
    "GuardrailBlockedError",
    "IngestResult",
    "Job",
    "JobFailedError",
    "MetaEvent",
    "NotFoundError",
    "PermissionDeniedError",
    "RateLimitError",
    "RetrievalEvent",
    "RouteEvent",
    "SearchHit",
    "SearchResponse",
    "ServerError",
    "SourcesEvent",
    "StreamError",
    "StreamEvent",
    "DocThreadAPIError",
    "DocThreadConnectionError",
    "DocThreadError",
    "DocThreadTimeoutError",
    "TokenEvent",
    "UnknownEvent",
    "UnsupportedFileError",
    "ValidationError",
    "__version__",
]
