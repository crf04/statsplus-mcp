"""With no season chosen, the Slate, Matchup and Game-log cards render byte for byte as before
crf04/statsplus#330.

Each card renders the omitted-season answers pinned in `golden/omitted-season.json`.
`golden/omitted-season-cards.json` holds that HTML, recorded from origin/main's cards before they showed a
season choice; its Game-log entries were rerecorded for that card's new look (crf04/statsplus#384). Regenerate it only for an intended change to an omitted-season card:
`STATSPLUS_UPDATE_GOLDEN=1 .venv/bin/python -m pytest tests/test_omitted_season_cards.py`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from card_js import needs_node, render_card

pytestmark = needs_node

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
CARDS = {
    "mixed-pool:get_slate": "slate",
    "mixed-pool:get_matchup": "matchup",
    "mixed-pool:get_matchup_unscheduled": "matchup",
    "mixed-pool:query_game_logs": "game-logs",
    "past-season:query_game_logs": "game-logs",
}


def test_every_card_renders_an_omitted_season_answer_exactly_as_before():
    answers = json.loads((GOLDEN / "omitted-season.json").read_text())
    rendered = {key: render_card(card, answers[key]["structured"]) for key, card in CARDS.items()}
    assert all("season-choice" not in html for html in rendered.values())

    pinned = GOLDEN / "omitted-season-cards.json"
    if os.environ.get("STATSPLUS_UPDATE_GOLDEN"):
        pinned.write_text(json.dumps(rendered, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    assert rendered == json.loads(pinned.read_text())
