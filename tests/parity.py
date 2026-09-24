"""Text/structured parity: every value in structuredContent must appear in the text."""

from __future__ import annotations

import re
from typing import Any

from statsplus_mcp.vocabulary import percent_text


def _forms(value: float) -> set[str]:
    forms = {str(value), f"{value:g}", percent_text(value)}
    if value == int(value):
        forms.add(str(int(value)))
    return forms


def missing_from_text(data: Any, text: str, path: str = "$") -> list[str]:
    """Paths whose values the text does not state. Booleans and nulls are checked by dedicated tests."""

    missing: list[str] = []
    if isinstance(data, dict):
        for key, value in data.items():
            missing += missing_from_text(value, text, f"{path}.{key}")
    elif isinstance(data, list):
        for index, value in enumerate(data):
            missing += missing_from_text(value, text, f"{path}[{index}]")
    elif isinstance(data, bool) or data is None:
        pass
    elif isinstance(data, int):
        if not re.search(rf"(?<![\d.]){data}(?![\d])", text):
            missing.append(f"{path}={data}")
    elif isinstance(data, float):
        if not any(form in text for form in _forms(data)):
            missing.append(f"{path}={data}")
    elif isinstance(data, str) and data not in text:
        missing.append(f"{path}={data!r}")
    return missing
