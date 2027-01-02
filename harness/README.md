# Card harness

Renders the served `ui://` cards through the official host-side `AppBridge`
(`@modelcontextprotocol/ext-apps`), which schema-checks every message. It is not
part of `./scripts/check.sh` (it needs Node and a browser binary that neither the
Python venv nor CI necessarily has); run it alongside the gate when a card
changes.

1. `.venv/bin/python harness/build_fixtures.py` builds tool-shaped
   `structuredContent` fixtures for states the fixture `/api` cannot produce on
   its own: the empty and thin (<5 games) game-log states, the Unscheduled
   Matchup variant of the Matchup card, each card's as-of footer scenarios
   (fresh, stale, unavailable), the Targets and Backtest cards' edge states (an
   unavailable Backtest, 15 games, empty, `needs_choice`), and the spot, minutes,
   board and position card views (`spot-*`, `minutes-*`, `board-*`, `positions-*`).
2. `.venv/bin/python harness/smoke_stdio.py` drives the real server over real
   stdio and saves each served card to `harness/out/` (gitignored).
3. `cd harness && npm install && npm run render` renders every card at 640px and
   340px, light and dark, through the real `AppBridge`, and fails on any console
   error or horizontal overflow. For the Targets and Backtest cards it also opens
   a row, hovers the waffle, regrades it from a tile, checks the tiles wrap two
   per row at phone width and expands the Games list (`*-open.png`,
   `*-all.png`). Set `CHROMIUM_PATH` if `playwright-core` cannot find a
   Chromium or Chrome binary. Screenshots land in `harness/screenshots/`
   (gitignored).

| File | Role |
| --- | --- |
| `host.js` | `window.mountCard`: the real `AppBridge` host side (theme/size CSS variables, message log) around an iframe, bundled by esbuild into `host.bundle.js` |
| `render.mjs` | Drives `host.bundle.js` in headless Chromium for each card x variant, asserts no console errors, horizontal overflow or DOM regressions, and writes `screenshots/*.png` |

`tests/card_js.py` runs a served card's scripts under Node with a stubbed browser
for the card tests (`test_card_format.py`, `test_card_as_of.py`).

# Routing eval

Asks Claude 76 questions a user would type under two or more wordings of the
tool descriptions, and checks the first tool, its arguments, what must never be
called and what must not be said. It reads the live API as the caller, through a
cache every wording shares. Tools that write are stubbed.

```sh
# Set the API credentials as for local stdio (README.md), then, from the repository root:
git worktree add /tmp/before origin/main
PYTHONPATH=/tmp/before/src .venv/bin/python harness/routing/wording.py > /tmp/old.json
.venv/bin/python harness/routing/wording.py > /tmp/new.json
.venv/bin/python harness/routing/run.py /tmp/routing /tmp/old.json /tmp/new.json
```

Decide what passes before you run it, and never edit `src/` while it runs: the
answers come from this checkout. Claude runs on your own plan, about 50,000
tokens a question. A new wording must not lose a question the old one always
passes, and must never delete or save unasked.

## Research answers

Run this second panel alongside the routing check when changing how assistants
choose evidence. Its seven questions cover lineup comparisons, roles, individual
games and an open question. Each has required facts in `routing/research.py`.
A question can pass by several paths. The existing restrictions on account
changes still apply.

```sh
.venv/bin/python harness/routing/run.py /tmp/routing /tmp/old.json /tmp/new.json --research
```

The first run saves anonymous worksheets in `/tmp/routing/review/`. Keep this
directory private. It contains the actual replies, which may include account
data. Generate all wordings before grading any. Review the files in shuffled
order before looking at the named runs. When adding a wording later, regrade
both sets together in a fresh review directory or disclose the unblinded run.

- For each requested fact, set its check to `true` or `false`. Check the
  answer against the recorded tool replies. Verify disputed game stats against
  NBA box scores and prices against the stored book and date.
- Mark `grounded` false for invented claims, wrong dates, or a misleading
  comparison. An off-floor rate can include whole games missed. The full-season
  rate includes the minutes apart and cannot stand in for minutes together.
- Mark `limits` true if the answer flags relevant sample or coverage limits,
  or none apply. An honest limitation can answer an unavailable split.
- Put the one-based numbers of avoidable calls in `avoidable` (`[]` for none).
  Count a conflicting filter or redundant read once. Allow a useful cross-check,
  extra context or a justified recovery. Explain disputed calls in `notes`.

Repeat the command to score the saved trials. Incomplete reviews stay pending.
Compare complete answers first, then avoidable work. Report a failure on
“Only the requested count” separately from a wrong number. Rejected calls and
successful repeats with identical arguments are reported separately. Neither
automatically fails an answer. Keep the routing results separate.
