"""Resolving the names Claude uses (teams, games, players) to backend identities.

Game ids and player ids never reach the model, except a player id a tool gives
to tell apart two namesakes on one team. An ambiguous player returns
candidates instead of a guess; two active players with an identical display
name are flagged, not resolved.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any

_TEAM_SUFFIX = re.compile(r"\s*\(([A-Za-z]{2,3})\)\s*$")
_GAME_SEPARATORS = re.compile(r"\s*(?:@|\bvs\.?\b|\bv\.?\b|\bat\b|,|/|-)\s*", re.IGNORECASE)
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold()
    folded = re.sub(r"[^a-z0-9 ]+", " ", folded)
    return " ".join(folded.split())


def valid_date(value: str | None) -> bool:
    return value is None or bool(DATE_PATTERN.match(value))


def game_label(game: dict[str, Any]) -> str:
    return f"{game['away_team']['tricode']} @ {game['home_team']['tricode']}"


# Team names by tricode. The live Slate sends `name` as the string "None", so a
# game named by city or nickname ("Pistons at Hornets") is matched here instead.
TEAM_NAMES = {
    "ATL": "Atlanta Hawks",
    "BKN": "Brooklyn Nets",
    "BOS": "Boston Celtics",
    "CHA": "Charlotte Hornets",
    "CHI": "Chicago Bulls",
    "CLE": "Cleveland Cavaliers",
    "DAL": "Dallas Mavericks",
    "DEN": "Denver Nuggets",
    "DET": "Detroit Pistons",
    "GSW": "Golden State Warriors",
    "HOU": "Houston Rockets",
    "IND": "Indiana Pacers",
    "LAC": "LA Clippers",
    "LAL": "Los Angeles Lakers",
    "MEM": "Memphis Grizzlies",
    "MIA": "Miami Heat",
    "MIL": "Milwaukee Bucks",
    "MIN": "Minnesota Timberwolves",
    "NOP": "New Orleans Pelicans",
    "NYK": "New York Knicks",
    "OKC": "Oklahoma City Thunder",
    "ORL": "Orlando Magic",
    "PHI": "Philadelphia 76ers",
    "PHX": "Phoenix Suns",
    "POR": "Portland Trail Blazers",
    "SAC": "Sacramento Kings",
    "SAS": "San Antonio Spurs",
    "TOR": "Toronto Raptors",
    "UTA": "Utah Jazz",
    "WAS": "Washington Wizards",
}
# Short forms other sites use, each read as its tricode (the backend's dialects, and ESPN's WSH).
TEAM_SHORT_FORMS = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "PHO": "PHX", "SA": "SAS", "WSH": "WAS"}


def _tricode_of(text: str) -> str:
    """A short form as its tricode; any other text as given, uppercased."""

    text = text.upper()
    return TEAM_SHORT_FORMS.get(text, text)


def _team_matches(part: str, team: dict[str, Any]) -> bool:
    wanted = normalize(_tricode_of(normalize(part)))
    tricode = str(team.get("tricode", ""))
    if not wanted:
        return False
    if wanted == normalize(tricode):
        return True
    # An exact tricode names only its own team: "ORL" is not the start of "New Orleans".
    if wanted.upper() in TEAM_NAMES:
        return False
    names = {normalize(str(team.get("name") or "")), normalize(TEAM_NAMES.get(tricode.upper(), ""))}
    names -= {"", "none"}
    return any(wanted == name or f" {wanted}" in f" {name}" for name in names)


def resolve_team(query: str) -> str | None:
    """ "CHA", "Charlotte", "Hornets" -> "CHA"; anything naming no single team -> None."""

    hits = [tricode for tricode in TEAM_NAMES if _team_matches(query, {"tricode": tricode})]
    return hits[0] if len(hits) == 1 else None


def team_list() -> list[str]:
    return [f"{name} ({tricode})" for tricode, name in sorted(TEAM_NAMES.items(), key=lambda t: t[1])]


@dataclass
class GameMatch:
    game: dict[str, Any] | None
    candidates: list[str]


def resolve_game(query: str, games: list[dict[str, Any]]) -> GameMatch:
    """ "DET @ CHA", "Pistons at Hornets", "CHA" -> the one Slate game those teams play."""

    parts = [p for p in _GAME_SEPARATORS.split(query.strip()) if p and p.strip()]
    matches = [
        game
        for game in games
        if parts
        and all(any(_team_matches(p, game[side]) for side in ("away_team", "home_team")) for p in parts)
    ]
    if len(matches) == 1:
        return GameMatch(matches[0], [])
    return GameMatch(None, [game_label(g) for g in (matches or games)])


@dataclass(frozen=True)
class Candidate:
    name: str
    team: str | None = None
    key: Any = None  # canonical id when known; never shown to the model


@dataclass
class PlayerMatch:
    player: Candidate | None
    needs_choice: list[dict[str, Any]]
    reason: str | None = None  # "ambiguous", "identical_names" or "not_found"


def _choice(candidate: Candidate) -> dict[str, Any]:
    return {"name": candidate.name, "team": candidate.team} if candidate.team else {"name": candidate.name}


def split_team_suffix(query: str) -> tuple[str, str | None]:
    """`"Jalen Williams (MEM)"` -> (`"Jalen Williams"`, `"MEM"`); no suffix -> (query, None)."""

    suffix = _TEAM_SUFFIX.search(query)
    if not suffix:
        return query.strip(), None
    return query[: suffix.start()].strip(), _tricode_of(suffix.group(1))


def resolve_player(query: str, candidates: list[Candidate]) -> PlayerMatch:
    query, team = split_team_suffix(query)
    pool = [c for c in candidates if team is None or (c.team or "").upper() == team]
    wanted = normalize(query)
    tokens = wanted.split()

    exact = [c for c in pool if normalize(c.name) == wanted]
    if exact:
        hits = exact
    else:
        hits = [
            c for c in pool if tokens and all(_prefix_of_some(t, normalize(c.name).split()) for t in tokens)
        ]

    distinct = {(normalize(c.name), c.team, c.key): c for c in hits}
    hits = list(distinct.values())
    if len(hits) == 1:
        return PlayerMatch(hits[0], [])
    if not hits:
        return PlayerMatch(None, [], "not_found")
    same_name = len({normalize(c.name) for c in hits}) == 1
    choices = sorted((_choice(c) for c in hits), key=lambda c: (c["name"], c.get("team") or ""))
    return PlayerMatch(None, choices, "identical_names" if same_name else "ambiguous")


def _prefix_of_some(token: str, words: list[str]) -> bool:
    return any(word.startswith(token) for word in words)


def _tellers(choice: dict[str, Any]) -> str:
    """What tells a namesake apart: his team, and his player id when a tool gives one (namesakes on one team)."""

    tellers = [str(choice[key]) for key in ("team", "player_id") if key in choice]
    if "player_id" in choice:
        tellers[-1] = f"player id {tellers[-1]}"
    return f" ({', '.join(tellers)})" if tellers else ""


def namesake_choice(candidates: list[dict[str, Any]]) -> PlayerMatch:
    """The backend's candidates for a name it could not pick (`{player_id, name, team}`) as a choice to ask
    the user: namesakes on one team are told apart by player id, which the backend accepts in the name's
    place."""

    shared = Counter((c["name"], c.get("team")) for c in candidates)
    choices = sorted(
        (
            {
                "name": c["name"],
                **({"team": c["team"]} if c.get("team") else {}),
                **({"player_id": c["player_id"]} if shared[(c["name"], c.get("team"))] > 1 else {}),
            }
            for c in candidates
        ),
        key=lambda c: (c["name"], c.get("team") or "", c.get("player_id") or 0),
    )
    return PlayerMatch(None, choices, "identical_names")


def needs_choice_lines(query: str, match: PlayerMatch) -> list[str]:
    if match.reason == "identical_names":
        head = (
            f'"{query}" matches {len(match.needs_choice)} active players with the identical display name. '
            "They are flagged, not resolved: ask the user which one they mean"
        )
        options = [f"- {c['name']}{_tellers(c)}" for c in match.needs_choice]
        tail = [
            "Pass the player as 'Name (TEAM)' where a team tells them apart"
            + (
                ", or as the player id where it does not."
                if any("player_id" in c for c in match.needs_choice)
                else "."
            )
        ]
    else:
        head = f'"{query}" matches {len(match.needs_choice)} players. Ask the user which one they mean'
        options = [
            f"- {c['name']}" + (f" ({c['team']})" if c.get("team") else "") for c in match.needs_choice
        ]
        tail = []
    return [head + ":", *options, *tail]
