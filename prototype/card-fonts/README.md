# PROTOTYPE: MCP card fonts (throwaway, not for main)

Question: which typeface should the CourtAI MCP cards (Slate, Matchup, Game logs) use instead of
inheriting the host's `--font-sans`?

Hosted with no sign-in: https://statsplus-card-fonts-proto.vercel.app (`?variant=A..E`, `&theme=dark`).
Data: the real cards as served by this checkout's server against production, 2026-04-10
(`capture.py` -> `mock/cards.js`, with `STATSPLUS_HIDE_DATA_AGE=1` as on prod).

Variants: A current (host font, ui-monospace numbers) · B Broadcast (Barlow Condensed caps + Barlow,
tabular numbers) · C Terminal (JetBrains Mono everywhere) · D Editorial (Fraunces names, Inter body,
Roboto Mono numbers) · E Product (Geist + Geist Mono).

Shipping note: cards run under the host's CSP. Web fonts need either
`_meta.ui.csp.resourceDomains` listing fonts.googleapis.com and fonts.gstatic.com on each card
resource, or the font files inlined as base64 `@font-face`. The card must also set its own
`font-family` rather than read the host's `--font-sans`.

## Verdict

Pending.
