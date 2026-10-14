# PROTOTYPE: get_targets + backtest_draft_target cards (throwaway, not for main)

Question: what should the `get_targets` and `backtest_draft_target` chat cards look like, kept as
close as a chat card allows to the web app's Targets cards (`statsplus-frontend`
`src/targets/TargetsPage.js` TargetCard, `TargetRecord.js` summary strip + waffle, `TargetGameRows`)?

Hosted with no sign-in: https://statsplus-targets-card-proto.vercel.app (`?variant=` keys, `&skin=courtai|host`,
`&theme=light|dark`, `&w=desktop|phone`, `&t=<n>` picks the Target a B variant backtests).

Data: Chris's 11 saved Targets resolved on the 2026-04-10 Slate (`/user/targets/resolve` and
get_targets' structured output) and each Target's Backtest preview with per-game rows
(`capture.py` -> `build.py` -> `mock/targets.js`). Stat arithmetic is ported from the web app's
`statValues.js` / `TargetRecord.js`, so every number matches the web card.

Variants: T1 web card per Target · T2 compact rows that expand to the web record · T3 who fits
tonight (players grouped by game, each against his Target's record and his own games vs the
opponent) · B1 web Lab (draft rails, record, Games list) · B2 backtest by player.
Skin toggle: the web app's own dark palette (CourtAI) or mapped onto Claude's host theme.

Open for the implementation: the waffle needs per-game rows in the card's structured content
(today's tool text reports only per-player means), and the card's aggregates must agree with the
tool text (the web's weighted /36 and % aggregates vs the tool's current means). Web fonts (Barlow)
need `_meta.ui.csp.resourceDomains` or inlined @font-face (see prototype/card-fonts).

## Verdict (Chris, 2026-10-13)

**get_targets: T2, rows that expand.** One row per Target: opponent, Qualifiers, game chip, the
players who fit, the graded stat with hit rate and a one-line distribution of every Backtest game;
tapping a row opens the web app's full strip + waffle. T1 and T3 were not chosen.

**backtest_draft_target: B1, the web Lab.** Draft rails (threshold vs league average), the web
summary strip (click a tile to regrade), the waffle, and the newest-first Games list. B2 was not chosen.

**Skin: Claude's host theme** (like the Slate and Matchup cards), not the fixed CourtAI dark palette.
**Numbers: the web app's definitions** (weighted /36 and % aggregates, hit rate over player-games)
in both the card and the tool text, so Claude, the card and the web page agree.
