"""Presentation-safe normalization for untrusted model reply text."""
from __future__ import annotations

import re

# A complete provider response can contain several reasoning blocks. An unmatched
# opening tag suppresses the rest of the reply; an unmatched closing tag suppresses
# its prefix because that prefix may be reasoning whose opening tag was lost.
_THINK_BLOCK = re.compile(r"<think\s*>.*?(?:</think\s*>|\Z)", re.IGNORECASE | re.DOTALL)
_THINK_CLOSE = re.compile(r"</think\s*>", re.IGNORECASE)
_THINK_OPEN = re.compile(r"<think\s*>", re.IGNORECASE)


def without_model_reasoning(value: str) -> str:
    """Remove model ``<think>`` reasoning while preserving ordinary markup/text.

    Provider adapters in this repository are non-streaming, so this complete-text
    filter runs before tool planning, persistence, and reply events. The frontend
    applies the same rule to legacy/imported content and as a display/speech guard.
    """
    if not isinstance(value, str) or not value:
        return value if isinstance(value, str) else ""
    if not _THINK_OPEN.search(value) and not _THINK_CLOSE.search(value):
        return value
    text = _THINK_BLOCK.sub("", value)
    closing = list(_THINK_CLOSE.finditer(text))
    if closing:
        # Fail closed if a stream/router left only a closing tag behind.
        text = text[closing[-1].end():]
    # Remove any unmatched opening tag left by an unusual nested/malformed reply.
    opening = _THINK_OPEN.search(text)
    if opening:
        text = text[:opening.start()]
    return text.strip()
