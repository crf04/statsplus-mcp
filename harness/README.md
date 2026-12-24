# Card harness

Renders the served `ui://` cards through the official host-side `AppBridge`
(`@modelcontextprotocol/ext-apps`), which schema-checks every message. It is not
part of `./scripts/check.sh` (it needs Node and a browser binary that neither the
Python venv nor CI necessarily has); run it alongside the gate when a card
changes.

1. `.venv/bin/python harness/build_fixtures.py` builds tool-shaped
   `structuredContent` fixtures for states the fixture `/api` cannot produce on
   its own: the empty and thin (<5 games) game-log states, the Unscheduled
   Matchup variant of the Matchup card, and the Targets and Backtest cards' edge
   states (an unavailable Backtest, 15 games, empty, `needs_choice`).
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
