"""Detect when the assistant's question should use a numeric-only chat input."""

from __future__ import annotations

import re
from typing import Any

_NUMERIC_FIELD_RE = re.compile(
    r"(몇\s*(?:살|개|번|분|명|잔|원|시간|일|kcal)|"
    r"나이|연령|금액|예산|월세|용돈|개월|년생|수량|인원|퍼센트)"
)
_NON_NUMERIC_QUESTION_RE = re.compile(
    r"(몇\s*시|시간대|언제|어디|누구|무엇|뭐|어떻게|왜|이름|학교|직장|장소)"
)
_EXPLICIT_NUMERIC_FIELD_RE = re.compile(
    r"(몇\s*(?:살|개|번|분|명|잔|원|시간)|나이|연령|금액|예산|월세|용돈|개월|년생|수량|인원|퍼센트)"
)


def normalize_input_type(value: Any) -> str:
    """Normalize explicit input-type metadata to ``number`` or ``text``."""
    raw = str(value or "").strip().lower()
    return "number" if raw == "number" else "text"


def infer_input_type(text: str) -> str:
    """Return ``number`` only when the final question clearly asks for a number."""
    raw = str(text or "").strip()
    if not raw:
        return "text"
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    last_line = lines[-1] if lines else raw
    if "?" not in last_line and "？" not in last_line:
        return "text"
    if not _NUMERIC_FIELD_RE.search(last_line):
        return "text"
    if _NON_NUMERIC_QUESTION_RE.search(last_line) and not _EXPLICIT_NUMERIC_FIELD_RE.search(last_line):
        return "text"
    return "number"
