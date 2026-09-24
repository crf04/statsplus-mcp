"""Text/structured parity: every value in structuredContent must appear in the text.

A number is only found in its labelled context. A bare "30 anywhere in the text"
check is satisfied by the "1-30" scale text, so it could never catch a missing
rank; instead each numeric key names the words that must sit next to its value.
"""

from __future__ import annotations

import re
from typing import Any

from statsplus_mcp.vocabulary import percent_text

# Where an integer stands in the text, by the key that holds it. `{v}` is the value.
# A key not listed needs its own name right before the value ("PTS 31", "MIN 38").
INT_CONTEXT: dict[str, tuple[str, ...]] = {
    "opponent_rank": (r"\branks? {v}(?![\d.\-–])",),
    "rank_in_base": (r"\(#{v} in ",),
    "game_count": (r"\b{v} games\b",),
    "games": (r"(?<![\d.]){v} games\b",),
    "excluded_thin": (r"\({v} thin\b",),
    "live_count": (r"\b{v} live\b",),
    "last_n": (r"\b[Ll]ast {v}\b",),
}


def _float_forms(value: float) -> set[str]:
    forms = {str(value), f"{value:g}", percent_text(value)}
    if value == int(value):
        forms.add(str(int(value)))
    return forms


def _int_found(key: str | None, value: int, text: str) -> bool:
    if key in INT_CONTEXT:
        patterns = INT_CONTEXT[key]
    elif key:
        patterns = (rf"\b{re.escape(key)}:? {{v}}(?![\d.])",)
    else:
        patterns = (r"(?<![\d.]){v}(?![\d.])",)
    return any(re.search(pattern.format(v=value), text) for pattern in patterns)


def missing_from_text(data: Any, text: str, path: str = "$", key: str | None = None) -> list[str]:
    """Paths whose values the text does not state. Booleans and nulls are checked by dedicated tests."""

    missing: list[str] = []
    if isinstance(data, dict):
        for child_key, value in data.items():
            missing += missing_from_text(value, text, f"{path}.{child_key}", child_key)
    elif isinstance(data, list):
        if key == "ranks" and len(data) == 2 and all(isinstance(v, int) for v in data):
            # A rank range reads "ranks low-high".
            if f"ranks {data[0]}-{data[1]}" not in text:
                missing.append(f"{path}={data}")
            return missing
        for index, value in enumerate(data):
            missing += missing_from_text(value, text, f"{path}[{index}]", key)
    elif isinstance(data, bool) or data is None:
        pass
    elif isinstance(data, int):
        if not _int_found(key, data, text):
            missing.append(f"{path}={data}")
    elif isinstance(data, float):
        if not any(form in text for form in _float_forms(data)):
            missing.append(f"{path}={data}")
    elif isinstance(data, str) and data not in text:
        missing.append(f"{path}={data!r}")
    return missing
