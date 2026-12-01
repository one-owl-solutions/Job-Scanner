"""PII redaction applied to CV text BEFORE it leaves your machine.

Only the redacted text is sent to the LLM or stored. The raw CV is never
written to disk by the app. Redaction is pattern-based, so always eyeball the
preview in the UI: it catches the common identifiers, not everything.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Order matters: more specific patterns first.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("URL", re.compile(r"(?:https?://|www\.)\S+|(?:linkedin|github)\.com/\S+", re.I)),
    # Indian identifiers
    ("PAN", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")),
    ("AADHAAR", re.compile(r"\b[2-9][0-9]{3}[ -]?[0-9]{4}[ -]?[0-9]{4}\b")),
    ("PASSPORT", re.compile(r"\b[A-PR-WY][1-9][0-9]{6}\b")),
    ("DOB", re.compile(
        r"\b(?:DOB|D\.O\.B\.?|Date of Birth|Born)\s*[:\-]?\s*[\w ,./-]{6,20}", re.I)),
    ("PINCODE", re.compile(r"\b[1-9][0-9]{2}\s?[0-9]{3}\b(?=[^\n]{0,40}$)", re.M)),
]

# Phone candidates: +91 98450 12345, 098450-12345, +39 333 123 4567, (080) 2345 6789.
# Kept only if they hold 10-13 digits, so date ranges like 2018-2022 survive.
_PHONE_CANDIDATE = re.compile(r"(?<![\w])\+?\(?\d[\d\s().-]{7,18}\d(?![\w])")

# Lines that are usually a home address.
_ADDRESS_HINT = re.compile(
    r"^\s*(?:address|addr\.?|residence|current location)\s*[:\-]", re.I | re.M)


@dataclass
class RedactionResult:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def redact(text: str, extra_terms: list[str] | None = None) -> RedactionResult:
    """Replace identifiers with [TAG] placeholders.

    extra_terms: things only you know are identifying (your name, street,
    family names). Matched case-insensitively as whole words.
    """
    counts: dict[str, int] = {}

    def sub(tag: str, pattern: re.Pattern, s: str) -> str:
        new, n = pattern.subn(f"[{tag}]", s)
        if n:
            counts[tag] = counts.get(tag, 0) + n
        return new

    out = text

    # Address lines: keep the label, drop the rest of that line.
    lines = []
    for line in out.splitlines():
        m = _ADDRESS_HINT.match(line)
        if m:
            lines.append(f"{m.group(0)} [ADDRESS]")
            counts["ADDRESS"] = counts.get("ADDRESS", 0) + 1
        else:
            lines.append(line)
    out = "\n".join(lines)

    for tag, pat in _PATTERNS:
        out = sub(tag, pat, out)

    # Names after emails/URLs, so "ravi.sharma@x.com" is caught whole as EMAIL.
    for term in sorted({t.strip() for t in (extra_terms or []) if t and len(t.strip()) >= 2},
                       key=len, reverse=True):
        out = sub("NAME", re.compile(rf"\b{re.escape(term)}\b", re.I), out)

    def phone(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 13:
            counts["PHONE"] = counts.get("PHONE", 0) + 1
            return "[PHONE]"
        return m.group(0)

    out = _PHONE_CANDIDATE.sub(phone, out)
    return RedactionResult(out, counts)


def name_variants(full_name: str) -> list[str]:
    """'Bharath K Rao' -> ['Bharath K Rao', 'Bharath', 'Rao'] (skips initials)."""
    parts = [p for p in re.split(r"\s+", full_name.strip()) if p]
    return [full_name.strip()] + [p for p in parts if len(p.rstrip(".")) > 1] if parts else []
