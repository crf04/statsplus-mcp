# statsplus#107 round 4 — MCP verification (live QA over stdio + offline replay + cards)

Revisions: MCP 554db80 (clean; imports /mcp/src; its .venv); QA backend 3572c14e (clean); frontend 334f99b (clean, helper only);
coordination helper b97e927. Port 5197, QA identity, real Firebase custom-token auth. Command:
`python3 -B tools/drive.py r4-mcp r4-mcp.jsonl 5197` (SHA-256 in EXECUTED-JSONL.sha256). Attempt 1 failed at launch
("QA backend failed to start", details withheld; lock free; a direct `qa-backend.py serve` then reached ready) — kept in attempt1-failed/;
its owned runtime held only the withheld stderr and was removed. Attempt 2: launch ready, session cleanedUp true, runtime absent.

| Check | Verdict | Evidence |
| --- | --- | --- |
| Four tools over real stdio, Apps and non-Apps: isError false | passed | mcp-calls/*.json, mcp-analysis.txt/json |
| Footer: text ends with structured `data_as_of`; non-Apps text identical in length | passed | mcp-analysis.json |
| get_slate matchup_generation = 15 (15 distinct identities = 15 distinct (stream, season, publication_id)) | passed | mcp-apps.json |
| every game's 15 indices in range and resolve, in order, to its own Matchup body's reads by identity; sources equal | passed | analyze_mcp.py vs api/mu (15/15 compared) |
| least fresh kept (max age; unreported age counts least fresh) on real and age-spread bodies | passed | least-fresh.log |
| size: Apps get_slate 24,207 structured chars live; replay real 24,207 / age-spread 24,278 (r3: 167,876 over cap) | passed | repro-size.log |
| empty get_targets (no Targets): footer = sources only (generation []), no `Data as of` line | passed (expected: backend sends no Publication read) | mcp-*-targets-empty.json |
| cards at 1280/390 from `git archive 554db80` | passed (render errors none; phone PNGs read) | ../mcp-cards-r4/ |

Note: mcp-analysis.txt "footer==sc False" on the empty get_targets row is an analyzer artifact (it compares before falling back to the Stale/Unavailable lines); "text ends with data_as_of True" is the check.
Limits: QA snapshot frozen 2026-09-11 (all reads stale, 2025-26 only); age-spread bodies synthetic; least-fresh not observable live (MCP and API reads are separate); full-Slate card fixture repeats one Matchup (DET @ CHA x15, duplicate Cade rows) by construction.
