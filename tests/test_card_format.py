"""The cards' percent helper must print what the tool text prints for the same value (#83)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from statsplus_mcp.vocabulary import percent_text

BRIDGE = Path(__file__).resolve().parents[1] / "src/statsplus_mcp/cards/bridge.js"
# Load bridge.js with just enough of a browser stubbed for its handshake to start, then call window.sp.pct.
RUN = """
globalThis.window = { parent: { postMessage() {} }, addEventListener() {} };
globalThis.document = { documentElement: { style: { setProperty() {} }, dataset: {} }, body: {}, addEventListener() {} };
globalThis.ResizeObserver = class { observe() {} };
eval(require("fs").readFileSync(process.argv[1], "utf8"));
console.log(JSON.stringify(JSON.parse(require("fs").readFileSync(0, "utf8")).map(window.sp.pct)));
"""
VALUES = [
    -0.0047,
    0.004,
    -0.001,
    -0.0004,
    0,
    0.0613,
    -0.0935,
    0.0096,
    -0.0094,
    -0.0005,
    0.0025,
    -0.025,
    1e-8,
    -1e-9,
]


def card_pct(values):
    out = subprocess.run(
        ["node", "-e", RUN, str(BRIDGE)], input=json.dumps(values), capture_output=True, text=True, check=True
    ).stdout
    return json.loads(out)


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


@needs_node
def test_card_percent_reads_like_the_tool_text():
    assert card_pct(VALUES) == [
        "−0.5%", "+0.4%", "−0.1%", "0%", "0%", "+6%", "−9%", "+1%", "−0.9%", "−0.1%", "+0.2%", "−2%", "0%", "0%",
    ]  # fmt: skip


@needs_node
def test_card_percent_matches_the_tool_text_on_every_six_decimal_score_near_a_boundary():
    # Backend scores carry about six decimals; sweep them across 0, the 0.95% switch and the 2.5% tie.
    values = [
        k / 1_000_000
        for r in (range(-12_000, 12_001), range(24_000, 26_001), range(-26_000, -23_999))
        for k in r
    ]
    assert card_pct(values) == [percent_text(v).replace("-", "−") for v in values]


# The as-of footer (crf04/statsplus#107): every card prints the tool text's footer lines verbatim.
AS_OF = """
globalThis.window = { parent: { postMessage() {} }, addEventListener() {} };
globalThis.document = { documentElement: { style: { setProperty() {} }, dataset: {} }, body: {}, addEventListener() {} };
globalThis.ResizeObserver = class { observe() {} };
eval(require("fs").readFileSync(process.argv[1], "utf8"));
console.log(JSON.stringify(JSON.parse(require("fs").readFileSync(0, "utf8")).map(window.sp.asOf)));
"""


def card_as_of(payloads):
    out = subprocess.run(
        ["node", "-e", AS_OF, str(BRIDGE)],
        input=json.dumps(payloads),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


@needs_node
def test_card_as_of_prints_the_footer_lines_and_nothing_without_them():
    footer = [
        "Data as of the 2026-09-23 Diets & the 2026-09-22 play-type defense.",
        "Stale: game logs (15 days old). State this in the same sentence as any fact drawn from them.",
        "Unavailable: injuries.",
    ]
    assert card_as_of([{"data_as_of": footer}, {}, {"data_as_of": None}, None]) == [
        '<div class="as-of rule">'
        "<p>Data as of the 2026-09-23 Diets &amp; the 2026-09-22 play-type defense.</p>"
        '<p class="warn">Stale: game logs (15 days old). State this in the same sentence as any fact drawn '
        "from them.</p>"
        '<p class="warn">Unavailable: injuries.</p>'
        "</div>",
        "",
        "",
        "",
    ]
