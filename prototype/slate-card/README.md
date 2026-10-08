# PROTOTYPE: get_slate card (throwaway, not for main)

Question: what should the `get_slate` card show, and how should it look, now that it shows only each
entry's top Base slice?

Hosted with no sign-in: https://statsplus-slate-card-proto.vercel.app (`?variant=` keys). Data: the
real 2026-04-10 production Slate and every Matchup (`capture.py` -> `build.py` -> `mock/slate.js`).

Rounds: A-D layouts (ranked board, game board, spotlight + heatmap, Base lanes); E-H matchup visuals
(Diet strips, matchup map, court + butterflies, tornado); E1-E4 strip variants; M1-M3 Matchup cards.

## Verdict (Chris, 2026-10-08)

**E, Diet strips.** Players ranked by Season PTS Matchup Score; each Base is one bar of his Diet, cut by
his share of each slice and coloured by what the opponent allows in it (green = more than league,
red = less). Big green blocks read as "his volume where they leak". E1-E4 were not chosen.

**Matchup card: M1, court sheet** (Chris, 2026-10-08). M2 and M3 were not chosen.
