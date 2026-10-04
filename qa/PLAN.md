# statsplus#107 round 4 — MCP verification plan (Boundary tier for MCP; backend unchanged since r3)

Revisions: MCP /Users/chrisfu/statsplus-107/mcp feat/107-as-of-footer 554db80 (clean; `statsplus_mcp` from /mcp/src; its .venv);
QA backend /Users/chrisfu/statsplus-107/backend 3572c14e (clean); frontend 334f99b (clean; helper needs it, no browser journeys
rerun — backend unchanged since r3 QA passed); coordination helper b97e927. Port 5197. Real Firebase auth (QA identity), token in
/tmp/sp107-qa-secrets (0700), deleted after. Tools copied from qa-r3-20261004T213256/tools (mcp_call.py docstring → 554db80).

Changed since r3 (MCP only): get_slate `matchup_generation` deduped on Publication identity (`read_identity`: all fields but
age_seconds/freshness, unavailable never equal to available), keeping the least fresh copy; footer `merged` uses the same rule;
harness shares `full_slate`.

| Changed behavior | Plausible regression | Trigger | Observable outcome that fails on regression |
| --- | --- | --- | --- |
| matchup_generation dedup on identity | still per-age duplicates (r3: 101 entries) / over-merge distinct Publications | live get_slate 2026-04-10, Apps + non-Apps (journey mcp hooks) | len == distinct (stream_key, season, publication_id, …) ≈ 15; every games[].matchup_provenance.generation index < len and resolves to an entry equal (minus age/freshness) to that game's own Matchup read |
| least-fresh copy kept | fresher copy kept (answer over-claims) | same + api/mu bodies | kept age_seconds == max over the 15 Matchup bodies for that Publication |
| footer merge | footer lines change / vanish | get_slate, get_matchup ×2, query_game_logs, get_targets (empty + one Target) | isError false; text ends with `Data as of …` lines == structured data_as_of |
| size | over 150000 cap | live Apps get_slate; tools/sp107-repro-size.py real + age-spread bodies, Apps 1/0 | OK served; structured chars recorded; age-spread no longer ~167,876 |
| cards | footer clipped / illegible at phone | scratch `git archive 554db80`, build_fixtures + smoke_stdio + render at 1280/390 | render errors none; PNGs read: footer fully visible |

Known limits: QA snapshot frozen 2026-09-11 (all reads stale, 2025-26 Publications only); age-spread bodies are synthetic.
