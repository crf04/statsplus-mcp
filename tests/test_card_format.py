"""The cards' percent helper must print what the tool text prints for the same value (#83)."""

from card_js import BRIDGE, needs_node, run_js
from statsplus_mcp.vocabulary import percent_text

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
    return run_js([BRIDGE.read_text()], "input.map(window.sp.pct)", values)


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
