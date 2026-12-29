"""PII and secret scanner used at ingestion, before anything is stored.

Detects: EMAIL, PHONE (E.164, Indian, US), CARD (Luhn checked), IBAN (mod-97 checked), SSN (US),
PAN (India), AADHAAR (India, Verhoeff checked), IPV4, and secrets: AWS_KEY, PRIVATE_KEY, SECRET
(api_key=..., token=..., password=..., Bearer ...).

Policy (DOCTHREAD_PII_POLICY): off = no scan, redact = replace with [REDACTED:TYPE], reject = refuse the file.
Matched values are never logged or returned by `apply_policy`; only counts by type.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from docthread.core.errors import PIIRejected

# --------------------------------------------------------------------------- checksums


def luhn_valid(number: str) -> bool:
    digits = [int(d) for d in number if d.isdigit()]
    if len(digits) < 12:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_VD = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VP = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_VINV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(number: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed([d for d in number if d.isdigit()])):
        c = _VD[c][_VP[i % 8][int(ch)]]
    return c == 0


def verhoeff_check_digit(number: str) -> str:
    c = 0
    for i, ch in enumerate(reversed([d for d in number if d.isdigit()])):
        c = _VD[c][_VP[(i + 1) % 8][int(ch)]]
    return str(_VINV[c])


def iban_valid(value: str) -> bool:
    s = value.replace(" ", "").upper()
    if not 15 <= len(s) <= 34 or not s[:2].isalpha() or not s[2:4].isdigit():
        return False
    rearranged = s[4:] + s[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1


# --------------------------------------------------------------------------- patterns

_ND = r"(?<![\w+])"  # not preceded by a word char or '+'
_NA = r"(?!\w)"  # not followed by a word char

# (type, regex, validator) in priority order: earlier types win when matches overlap.
_RULES: list[tuple[str, re.Pattern[str], object]] = [
    (
        "PRIVATE_KEY",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\s\S]+?-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----"
        ),
        None,
    ),
    ("AWS_KEY", re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[A-Z0-9]{16}\b"), None),
    (
        "SECRET",
        re.compile(
            r"(?i)\b(?:aws_secret_access_key|api[_-]?key|apikey|secret(?:[_-]?key)?|access[_-]?token"
            r"|auth[_-]?token|token|password|passwd|pwd)\b\s*[:=]\s*[\"']?[A-Za-z0-9_\-./+=~]{8,}"
        ),
        None,
    ),
    ("SECRET", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-.=~+/]{16,}"), None),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"), None),
    ("CARD", re.compile(_ND + r"\d(?:[ -]?\d){12,18}" + _NA), luhn_valid),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b"), iban_valid),
    ("AADHAAR", re.compile(_ND + r"[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}" + _NA), verhoeff_valid),
    ("SSN", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"), None),
    ("PAN", re.compile(r"\b[A-Z]{3}[ABCFGHLJPT][A-Z]\d{4}[A-Z]\b"), None),
    ("PHONE", re.compile(r"\+[1-9]\d{0,2}[ -]?\d(?:[ -]?\d){6,13}" + _NA), None),  # E.164 / intl
    ("PHONE", re.compile(_ND + r"(?:0|91[ -]?)?[6-9]\d{4}[ -]?\d{5}" + _NA), None),  # India mobile
    ("PHONE", re.compile(_ND + r"(?:1[ .-]?)?\(?[2-9]\d{2}\)?[ .-]\d{3}[ .-]\d{4}" + _NA), None),  # US
    (
        "IPV4",
        re.compile(
            _ND
            + r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
            + r"(?![\w.]*\d)"
        ),
        None,
    ),
]

PII_TYPES = sorted({t for t, _, _ in _RULES})


@dataclass
class PIIMatch:
    type: str
    start: int
    end: int
    value: str = field(repr=False)


@dataclass
class PIIOutcome:
    text: str
    counts: dict[str, int]
    action: str  # off | none | redacted | rejected

    @property
    def found(self) -> bool:
        return bool(self.counts)


class PIIScanner:
    def __init__(self, types: list[str] | None = None) -> None:
        self.types = set(types or PII_TYPES)

    def scan(self, text: str) -> list[PIIMatch]:
        """All non-overlapping matches, highest-priority type first, then left to right."""
        taken: list[PIIMatch] = []
        for typ, pattern, check in _RULES:
            if typ not in self.types:
                continue
            for m in pattern.finditer(text):
                if check is not None and not check(m.group(0)):  # type: ignore[operator]
                    continue
                if any(m.start() < t.end and t.start < m.end() for t in taken):
                    continue
                taken.append(PIIMatch(typ, m.start(), m.end(), m.group(0)))
        return sorted(taken, key=lambda x: x.start)

    def counts(self, text: str) -> dict[str, int]:
        return dict(Counter(m.type for m in self.scan(text)))

    def redact(self, text: str) -> tuple[str, dict[str, int]]:
        matches = self.scan(text)
        out, cur = [], 0
        for m in matches:
            out.append(text[cur : m.start])
            out.append(f"[REDACTED:{m.type}]")
            cur = m.end
        out.append(text[cur:])
        return "".join(out), dict(Counter(m.type for m in matches))


_default = PIIScanner()


def apply_policy(
    text: str, policy: str, scanner: PIIScanner | None = None, *, source: str = ""
) -> PIIOutcome:
    """Apply off/redact/reject. Raises PIIRejected (with counts only, never values) under `reject`."""
    if policy == "off":
        return PIIOutcome(text, {}, "off")
    sc = scanner or _default
    if policy == "reject":
        counts = sc.counts(text)
        if counts:
            _record(counts, "rejected")
            raise PIIRejected(
                f"'{source or 'document'}' contains personal data or secrets", details={"pii_found": counts}
            )
        return PIIOutcome(text, {}, "none")
    redacted, counts = sc.redact(text)
    _record(counts, "redacted")
    return PIIOutcome(redacted, counts, "redacted" if counts else "none")


def _record(counts: dict[str, int], action: str) -> None:
    try:
        from docthread.observability.metrics import PII_FOUND

        for typ, n in counts.items():
            PII_FOUND.labels(typ, action).inc(n)
    except Exception:  # noqa: BLE001,S110 - metrics never break ingestion
        pass
