"""Validation for public names and other feed text fields."""

from __future__ import annotations

import re

from .safety import sanitize_log_text

_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+()/#-]{0,63}$")
_OBJECT_ID_PATTERN = re.compile(r"^(?:\d{4}-\d{3}[A-Z]{0,3})?$")
_INSTRUCTION_WORDS = frozenset(
    {
        "delete",
        "drop",
        "ignore",
        "insert",
        "instruction",
        "instructions",
        "policy",
        "previous",
        "print",
        "prompt",
        "secret",
        "select",
        "system",
        "table",
        "tables",
        "tool",
        "tools",
        "update",
    }
)


def contains_instruction_text(value: str) -> bool:
    words = {word for word in re.split(r"[^a-z0-9]+", value.lower()) if word}
    return bool(words & _INSTRUCTION_WORDS)


def validate_public_name(value: object, *, field: str = "name", max_length: int = 64) -> str:
    """Return a safe public name, or raise without echoing the input."""

    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    if not value or len(value) > max_length:
        raise ValueError(f"{field} must be 1-{max_length} characters")
    if value != value.strip() or not _NAME_PATTERN.fullmatch(value):
        raise ValueError(f"{field} contains characters outside the public-name pattern")
    if contains_instruction_text(value):
        raise ValueError(f"{field} looks like instructions, not a public name")
    return value


def validate_object_id(value: object, *, field: str = "OBJECT_ID", max_length: int = 16) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    if len(value) > max_length or not _OBJECT_ID_PATTERN.fullmatch(value):
        raise ValueError(f"{field} is not an international designator")
    return value


REDACTED_FAILURE_TEXT = "[redacted]"


def sanitize_failure_text(value: object, *, max_length: int = 200) -> str:
    """Return failure text safe to show the agent, or `REDACTED_FAILURE_TEXT`. Never raises."""

    cleaned = sanitize_log_text(value).strip()
    if not cleaned or contains_instruction_text(cleaned):
        return REDACTED_FAILURE_TEXT
    return cleaned[:max_length]
