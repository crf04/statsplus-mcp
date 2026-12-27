"""Run the cards' JavaScript under Node, with just enough of a browser stubbed: shared by the card tests.

The bridge's handshake starts and never completes (no host answers), which is all a card needs to
define `window.sp` and `window.renderCard`. `document.getElementById` hands out one stub element per
id that keeps whatever a card writes into it, so a test can read back the rendered HTML.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any

import pytest

from statsplus_mcp.server import CARDS_DIR, build_card

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

BRIDGE = CARDS_DIR / "bridge.js"
RUNNER = """
const { sources, expression, input } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const elements = {};
globalThis.window = { parent: { postMessage() {} }, addEventListener() {}, innerWidth: 1280 };
globalThis.document = {
  documentElement: { style: { setProperty() {} }, dataset: {}, clientWidth: 1280 },
  body: {},
  addEventListener() {},
  getElementById: (id) => (elements[id] ??= { id, innerHTML: "", textContent: "", className: "", clientWidth: 600 }),
};
globalThis.ResizeObserver = class { observe() {} };
for (const source of sources) (0, eval)(source);
Promise.resolve((0, eval)(`(input) => (${expression})`)(input)).then((value) => console.log(JSON.stringify(value)));
"""


def run_js(sources: list[str], expression: str, payload: Any) -> Any:
    """Evaluate `sources` in order, then the JS `expression` with `input` bound to `payload`; its
    JSON-able value, or the one its promise resolves to, is returned."""

    stdin = json.dumps({"sources": sources, "expression": expression, "input": payload})
    out = subprocess.run(["node", "-e", RUNNER], input=stdin, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def card_scripts(name: str) -> list[str]:
    """The served card's scripts (the card's own, then the inlined bridge), in document order."""

    return re.findall(r"<script>(.*?)</script>", build_card(name), re.S)


def render_card(name: str, structured: dict[str, Any], meta: dict[str, Any] | None = None) -> str:
    """The HTML the served card writes into its root for this structuredContent and card-only `_meta`."""

    expression = '(window.renderCard(input.d, input.meta), document.getElementById("root").innerHTML)'
    return run_js(card_scripts(name), expression, {"d": structured, "meta": meta})


def render_root(name: str, structured: dict[str, Any]) -> tuple[str, str]:
    """The root's HTML and class after rendering: an empty card leaves both blank, so no class pads it."""

    expression = '(window.renderCard(input), [document.getElementById("root").innerHTML, document.getElementById("root").className])'
    html, cls = run_js(card_scripts(name), expression, structured)
    return html, cls
