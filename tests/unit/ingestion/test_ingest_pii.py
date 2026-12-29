from __future__ import annotations

from pathlib import Path

import pytest

from docthread.core.errors import PIIRejected
from docthread.ingestion.pii import (
    PIIScanner,
    apply_policy,
    iban_valid,
    luhn_valid,
    verhoeff_check_digit,
    verhoeff_valid,
)

AADHAAR_BASE = "23456789012"
AADHAAR = AADHAAR_BASE + verhoeff_check_digit(AADHAAR_BASE)


def test_luhn() -> None:
    assert luhn_valid("4111 1111 1111 1111")
    assert luhn_valid("5500-0000-0000-0004")
    assert not luhn_valid("4111 1111 1111 1112")
    assert not luhn_valid("1234")


def test_verhoeff() -> None:
    assert verhoeff_check_digit("236") == "3" and verhoeff_valid("2363")
    assert verhoeff_valid(AADHAAR)
    wrong = AADHAAR[:-1] + str((int(AADHAAR[-1]) + 1) % 10)
    assert not verhoeff_valid(wrong)


def test_iban() -> None:
    assert iban_valid("GB82 WEST 1234 5698 7654 32")
    assert iban_valid("DE89370400440532013000")
    assert not iban_valid("GB82 WEST 1234 5698 7654 33")


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("mail ravi.k@example.co.in now", "EMAIL"),
        ("call +44 20 7946 0958 today", "PHONE"),
        ("call +91 98765 43210 today", "PHONE"),
        ("call 98765 43210 today", "PHONE"),
        ("call (555) 123-4567 today", "PHONE"),
        ("card 4111-1111-1111-1111 on file", "CARD"),
        ("iban GB82 WEST 1234 5698 7654 32 ok", "IBAN"),
        ("ssn 123-45-6789 ok", "SSN"),
        ("pan ABCPE1234F ok", "PAN"),
        (f"aadhaar {AADHAAR[:4]} {AADHAAR[4:8]} {AADHAAR[8:]} ok", "AADHAAR"),
        ("host 192.168.10.25 up", "IPV4"),
        ("key AKIAABCDEFGHIJKLMNOP here", "AWS_KEY"),
        ("api_key = 'sk_" "test_abcdefgh12345678'", "SECRET"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345", "SECRET"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END RSA PRIVATE KEY-----", "PRIVATE_KEY"),
    ],
)
def test_detects_each_type(text: str, kind: str) -> None:
    found = PIIScanner().scan(text)
    assert [m.type for m in found] == [kind]
    redacted, counts = PIIScanner().redact(text)
    assert f"[REDACTED:{kind}]" in redacted and counts == {kind: 1}


@pytest.mark.parametrize(
    "text",
    [
        "card 4111 1111 1111 1112 fails Luhn",
        f"aadhaar {AADHAAR[:-1]}{(int(AADHAAR[-1]) + 1) % 10} fails Verhoeff",
        "SEV1 means more than 10,000 customers; error E-317; due 21 days after 2026-12-05.",
        "version 1.2.3 and 999.1.1.1 are not addresses",
        "ssn-like 000-12-3456 is invalid",
    ],
)
def test_no_false_positives(text: str) -> None:
    assert PIIScanner().scan(text) == []


def test_sample_documents_are_clean() -> None:
    docs = Path(__file__).resolve().parents[3] / "data" / "sample" / "docs"
    for f in docs.glob("*.md"):
        assert PIIScanner().counts(f.read_text()) == {}, f.name


def test_redaction_counts_multiple_types() -> None:
    text = "a@b.io and c@d.io; ip 10.0.0.1"
    out, counts = PIIScanner().redact(text)
    assert out == "[REDACTED:EMAIL] and [REDACTED:EMAIL]; ip [REDACTED:IPV4]"
    assert counts == {"EMAIL": 2, "IPV4": 1}


def test_policies() -> None:
    text = "contact a@b.io"
    assert apply_policy(text, "off").text == text
    red = apply_policy(text, "redact")
    assert red.text == "contact [REDACTED:EMAIL]" and red.action == "redacted" and red.found
    assert apply_policy("nothing here", "redact").action == "none"
    with pytest.raises(PIIRejected) as err:
        apply_policy(text, "reject", source="x.md")
    assert err.value.details == {"pii_found": {"EMAIL": 1}}
    assert "a@b.io" not in str(err.value.message)


def test_metrics_recorded() -> None:
    from docthread.observability.metrics import PII_FOUND

    before = PII_FOUND.labels("SSN", "redacted")._value.get()
    apply_policy("ssn 123-45-6789", "redact")
    assert PII_FOUND.labels("SSN", "redacted")._value.get() == before + 1


def test_scanner_type_subset() -> None:
    assert PIIScanner(["EMAIL"]).counts("a@b.io 10.0.0.1") == {"EMAIL": 1}
