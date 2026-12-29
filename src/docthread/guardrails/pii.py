"""Small PII and secret detectors for questions and answers (the ingestion path has its own scanner).

Each detector is a regex plus an optional validator (Luhn for card numbers, digit counts for phones),
so random digit strings are not reported as card numbers.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass


def luhn_ok(number: str) -> bool:
    digits = [int(d) for d in re.sub(r"\D", "", number)]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


@dataclass(frozen=True)
class Detector:
    kind: str
    pattern: re.Pattern[str]
    validate: Callable[[str], bool] | None = None

    def find(self, text: str) -> list[re.Match[str]]:
        return [m for m in self.pattern.finditer(text) if self.validate is None or self.validate(m.group(0))]


PII_DETECTORS: tuple[Detector, ...] = (
    Detector("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    Detector("credit_card", re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), luhn_ok),
    Detector("aadhaar", re.compile(r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b")),
    Detector("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    Detector("us_ssn", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    Detector("iban", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")),
    Detector(
        "phone",
        re.compile(r"(?<![\w-])(?:\+\d{1,3}[ -]?)?(?:\(?\d{2,5}\)?[ -]?)?\d{3,5}[ -]?\d{4,5}(?![\w-])"),
        lambda s: 10 <= len(re.sub(r"\D", "", s)) <= 13,
    ),
    Detector(
        "ip_address", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
    ),
)

SECRET_DETECTORS: tuple[Detector, ...] = (
    Detector(
        "private_key",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
    ),
    Detector("docthread_api_key", re.compile(r"\bsk_live_[A-Za-z0-9_\-]{16,}")),
    Detector("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    Detector("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    Detector("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    Detector("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    Detector("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    Detector("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    Detector(
        "password_assignment", re.compile(r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key)\s*[:=]\s*\S{6,}")
    ),
)


@dataclass
class Redaction:
    text: str
    found: dict[str, int]

    @property
    def any(self) -> bool:
        return bool(self.found)


def redact(text: str, detectors: tuple[Detector, ...]) -> Redaction:
    """Replace each match with [KIND]. Earlier detectors win where matches overlap."""
    spans: list[tuple[int, int, str]] = []
    for det in detectors:
        for m in det.find(text):
            if any(m.start() < e and s < m.end() for s, e, _ in spans):
                continue
            spans.append((m.start(), m.end(), det.kind))
    found: dict[str, int] = {}
    out = text
    for s, e, kind in sorted(spans, reverse=True):
        out = out[:s] + f"[{kind.upper()}]" + out[e:]
        found[kind] = found.get(kind, 0) + 1
    return Redaction(out, found)


def redact_pii(text: str) -> Redaction:
    return redact(text, PII_DETECTORS)


def redact_secrets(text: str) -> Redaction:
    return redact(text, SECRET_DETECTORS)


def redact_all(text: str) -> Redaction:
    """Secrets first (they are more specific), then PII."""
    return redact(text, SECRET_DETECTORS + PII_DETECTORS)
