"""
Parishad — Mandatory Trust Boundary PII, Enterprise Credentials, and Secrets Redaction.

Normalizes Unicode homoglyphs (NFKC) and scrubs JWTs, GitHub/Slack/AWS/GCP tokens,
private keys, database URLs, and customer PII before storage or LLM processing.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple
from pydantic import BaseModel, Field as PyField


_PATTERNS: List[Tuple[str, re.Pattern[str], str]] = [
    ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[PRIVATE_KEY_REDACTED]"),
    ("JWT_TOKEN", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[JWT_TOKEN_REDACTED]"),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,255}\b"), "[GITHUB_TOKEN_REDACTED]"),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,250}\b"), "[SLACK_TOKEN_REDACTED]"),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[AWS_KEY_REDACTED]"),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"), "[GCP_KEY_REDACTED]"),
    ("OPENAI_OR_ANTHROPIC_KEY", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9\-_]{20,200}\b"), "[OPENAI_KEY_REDACTED]"),
    ("DB_CONNECTION_URI", re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|sqlite)://[^\s\"'<>]+", re.IGNORECASE), "[DB_URI_REDACTED]"),
    ("BEARER_TOKEN", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [TOKEN_REDACTED]"),
    ("URL_CREDENTIALS", re.compile(r"(https?://)([^/\s:@]+):([^/\s@]+)@"), r"\1[USER_REDACTED]:[PASS_REDACTED]@"),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL_REDACTED]"),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN_REDACTED]"),
    ("CREDIT_CARD", re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[CREDIT_CARD_REDACTED]"),
    ("PHONE_NUMBER", re.compile(r"(?<!\d)(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)"), "[PHONE_REDACTED]"),
    ("IPV4_INTERNAL", re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})\b"), "[IPV4_REDACTED]"),
]


class RedactedItem(BaseModel):
    """A single redacted PII occurrence."""
    type: str = PyField(..., description="Category of PII detected (e.g. 'email', 'ssn').")
    original: str = PyField(..., description="The original matched text.")
    replacement: str = PyField(..., description="The placeholder that replaced it.")


@dataclass
class RedactionResult:
    clean_text: str
    redacted_count: int = 0
    categories_triggered: List[str] = field(default_factory=list)
    redacted_items: List[RedactedItem] = field(default_factory=list)
    is_clean: bool = True

    @property
    def has_pii(self) -> bool:
        return self.redacted_count > 0

    def __iter__(self):
        yield self.clean_text
        yield self.redacted_items


class PIIRedactor:
    """Mandatory trust-boundary redactor for PII, enterprise credentials, and secrets."""

    def __init__(self, patterns: Optional[List[Tuple[str, re.Pattern[str], str]]] = None):
        self.patterns = patterns or _PATTERNS

    def redact(self, text: str) -> RedactionResult:
        if not text:
            return RedactionResult(clean_text="", redacted_count=0, categories_triggered=[], redacted_items=[], is_clean=True)

        normalized = unicodedata.normalize("NFKC", text)
        current = normalized
        total_count = 0
        categories: List[str] = []
        items: List[RedactedItem] = []

        for label, pattern, replacement in self.patterns:
            matches = list(pattern.finditer(current))
            if matches:
                if label not in categories:
                    categories.append(label)
                # Record items
                for m in matches:
                    items.append(RedactedItem(type=label, original=m.group(0), replacement=replacement))
                current, count = pattern.subn(replacement, current)
                total_count += count

        return RedactionResult(
            clean_text=current,
            redacted_count=total_count,
            categories_triggered=categories,
            redacted_items=items,
            is_clean=total_count == 0,
        )


_default_redactor = PIIRedactor()


def redact_text(text: str) -> dict:
    res = _default_redactor.redact(text)
    return {
        "clean_text": res.clean_text,
        "redacted_count": res.redacted_count,
        "categories": res.categories_triggered,
        "has_pii": res.has_pii,
    }


def redact(text: str, *, enforce: bool = True) -> RedactionResult:
    """Backwards-compatible interface for existing pipeline callers."""
    if not text:
        return RedactionResult(clean_text=text or "", is_clean=True)

    res = _default_redactor.redact(text)
    if not enforce:
        return RedactionResult(
            clean_text=text,
            redacted_count=res.redacted_count,
            categories_triggered=res.categories_triggered,
            redacted_items=res.redacted_items,
            is_clean=res.is_clean,
        )
    return res


def register_pattern(name: str, pattern: str | re.Pattern[str], replacement: str, **kwargs: Any) -> None:
    p = pattern if isinstance(pattern, re.Pattern) else re.compile(pattern, re.IGNORECASE)
    _PATTERNS.insert(0, (name, p, replacement))


def clear_registry() -> None:
    _PATTERNS.clear()
