"""get_position_defense: the backend's position groups and adjusted ranks (crf04/statsplus#638)."""

from typing import Any, Literal

from statsplus_mcp.api import StatsPlusAPI
from statsplus_mcp.results import ToolOutput, read_from
from statsplus_mcp.vocabulary import CATALOGUE_SPELLINGS, either_spelling

Stat = Literal[
    "PTS", "REB", "AST", "3PM", "3PA", "FTA", "STL", "BLK", "TOV", "PRA", "PR", "PA", "RA", "SB",
    "FGA", "FGM", "FG2A", "FG2M", "FTM", "OREB", "DREB",
]  # fmt: skip
StatArg = either_spelling(Stat, CATALOGUE_SPELLINGS)

READING = (
    "Reading: give the position and stat. Ranks compare production with expected production "
    "for the same minutes. The per-game total is unadjusted."
)


async def run(
    api: StatsPlusAPI, stat: str, season: str | None, *, default_season: str | None = None
) -> ToolOutput:
    body = await api.position_defense(stat, season or default_season)
    data: dict[str, Any] = {"season": body["season"], "stat": stat}
    heading = f"Defense by position, {stat}, {body['season']} regular season"
    if body["status"] == "unavailable":
        data.update(status="unavailable", reason=body["reason"])
        lines = [f"{heading} unavailable ({body['reason']}). No teams ranked."]
        return read_from(body, ToolOutput(data, lines, unavailable="all"), default_season)

    data["as_of"] = body["as_of"]
    lines = [
        f"{heading} through {body['as_of']}.",
        "Rank 30 is the highest % vs expected, rank 1 the lowest. Expected production uses each player's "
        "per-minute rate against other opponents in the same season, applied to his minutes against "
        "this team. The comparison excludes players with fewer than 100 minutes against other opponents.",
        "Per game is the group's raw total per team game, including those players. All includes unlabelled players.",
    ]
    rows = []
    for row in body["rows"]:
        lines.append(f"{row['position']} {stat}")
        teams = []
        for entry in row["teams"]:
            rank, games = entry["rank"], entry["games"]
            allowed, delta = entry["allowed_per_game"], entry["vs_expected"]
            per_game = round(allowed, 2) if allowed is not None else None
            percent = f"{delta:+.2%}" if delta is not None else None
            teams.append(
                {
                    "team": entry["tricode"],
                    "rank": rank,
                    "games": games,
                    "allowed_per_game": per_game,
                    "vs_expected": percent,
                }
            )
            place = f"rank {rank}" if rank is not None else "unranked"
            lines.append(
                f"  {entry['tricode']} {place}, {percent or 'n/a'} vs expected, "
                f"{per_game if per_game is not None else 'n/a'} per game ({games} {'game' if games == 1 else 'games'})"
            )
        rows.append({"position": row["position"], "teams": teams})
    data["rows"] = rows
    return read_from(body, ToolOutput(data, lines, reading=READING), default_season)
