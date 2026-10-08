// Render every card the way a host does, through the official host-side
// AppBridge from @modelcontextprotocol/ext-apps, which schema-checks every
// message. Reads what harness/smoke_stdio.py saved from the real server
// (out/), plus the real tool-shaped empty and thin game-log states built by
// harness/build_fixtures.py (fixtures/), and writes light/dark x
// desktop/phone screenshots.
import { chromium } from "playwright-core";
import fs from "node:fs";

const read = (p) => fs.readFileSync(new URL(p, import.meta.url), "utf8");
const bundle = read("host.bundle.js");
const load = (card) => ({ card, html: read(`out/${card}.html`), ...JSON.parse(read(`out/${card}.json`)) });
const loadFixture = (card, name) => ({
  card,
  html: read(`out/${card}.html`),
  ...JSON.parse(read(`fixtures/${name}.json`)),
});

const base = ["slate", "matchup", "game-logs"].map(load);
const edges = [
  { ...loadFixture("matchup", "matchup-unscheduled"), name: "matchup-unscheduled" },
  { ...loadFixture("game-logs", "game-logs-empty"), name: "game-logs-empty" },
  { ...loadFixture("game-logs", "game-logs-thin"), name: "game-logs-thin" },
  ...["slate", "matchup", "game-logs"].flatMap((card) =>
    ["fresh", "stale", "unavailable"].map((s) => ({ ...loadFixture(card, `${card}-as-of-${s}`), name: `${card}-as-of-${s}` }))
  ),
  { ...loadFixture("matchup", "matchup-as-of-empty-slate"), name: "matchup-as-of-empty-slate" },
  { ...loadFixture("slate", "slate-as-of-full"), name: "slate-as-of-full" },
];
// DESKTOP_WIDTH / PHONE_WIDTH override the card widths (e.g. 1280 and 390 for PR evidence).
const desktop = Number(process.env.DESKTOP_WIDTH) || 640;
const phone = Number(process.env.PHONE_WIDTH) || 340;
const variants = [
  { name: "desktop-light", theme: "light", width: desktop, bg: "#faf9f5" },
  { name: "desktop-dark", theme: "dark", width: desktop, bg: "#262624" },
  { name: "phone-light", theme: "light", width: phone, bg: "#faf9f5" },
  { name: "phone-dark", theme: "dark", width: phone, bg: "#262624" },
];
const jobs = [
  ...base.flatMap((c) => variants.map((v) => ({ ...c, ...v, file: `${c.card}-${v.name}` }))),
  ...edges.flatMap((c) => variants.map((v) => ({ ...c, ...v, file: `${c.name}-${v.name}` }))),
];

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined });
const errors = [];
fs.mkdirSync(new URL("screenshots/", import.meta.url), { recursive: true });
for (const j of jobs) {
  const page = await browser.newPage({
    // Taller than the tallest card (phone Matchup ~2800px): a shorter viewport leaves the
    // iframe below the fold unpainted in the #slot screenshot.
    viewport: { width: j.width + 40, height: 3200 },
    deviceScaleFactor: 2,
    colorScheme: j.theme,
  });
  page.on("console", (m) => m.type() === "error" && errors.push(`${j.file}: ${m.text()}`));
  page.on("pageerror", (e) => errors.push(`${j.file}: ${e.message}`));
  await page.setContent(
    `<!doctype html><body style="margin:0;padding:20px;background:${j.bg}"><div id="slot" style="border:1px solid rgba(127,127,127,.3);border-radius:12px;overflow:hidden;width:${j.width}px"></div><script>${bundle}</script></body>`
  );
  await page.evaluate((a) => window.mountCard(a), { html: j.html, structured: j.structured, text: j.text, theme: j.theme, width: j.width });
  await page.waitForFunction(() => window.__log.initialized && window.__log.sizes.length > 0, null, { timeout: 5000 });
  await page.waitForTimeout(300);
  const frame = page.frames()[1];
  const overflow = await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  if (overflow) errors.push(`${j.file}: horizontal overflow`);
  // The Slate card shows every ranked player (the tool returns at most 10) at both widths, with one
  // strip per Base and one segment per Diet slice.
  if (j.card === "slate" && j.structured && j.structured.top) {
    const shown = await frame.locator(".item").count();
    const expected = j.structured.top.length;
    if (shown !== expected) errors.push(`${j.file}: expected ${expected} shown Slate items, got ${shown}`);
    const strips = await frame.locator(".strip").count();
    const segments = await frame.locator(".seg > span").count();
    const bases = j.structured.top.flatMap((t) => t.bases);
    const slices = bases.reduce((n, b) => n + b.slices.length, 0);
    // Segment width must equal its share of the strip (the strip less its 1px gaps), tiny shares included.
    const widths = await frame.evaluate(() =>
      [...document.querySelectorAll(".seg")].map((seg) => ({
        total: seg.getBoundingClientRect().width,
        widths: [...seg.children].map((c) => c.getBoundingClientRect().width),
      }))
    );
    const strips2 = j.structured.top.flatMap((t) => t.bases.map((b) => b.slices.map((x) => parseFloat(x.share))));
    widths.forEach((w, n) => {
      const shares = strips2[n];
      const sum = shares.reduce((a, b) => a + b, 0);
      const room = w.total - (shares.length - 1);
      shares.forEach((sh, k) => {
        const want = sum ? (room * sh) / sum : 0;
        if (Math.abs(w.widths[k] - want) > 1) {
          errors.push(`${j.file}: strip ${n} segment ${k} is ${w.widths[k].toFixed(1)}px, expected ${want.toFixed(1)}px for share ${sh}%`);
        }
      });
    });
    if (strips !== bases.length || segments !== slices) {
      errors.push(`${j.file}: expected ${bases.length} strips / ${slices} segments, got ${strips} / ${segments}`);
    }
  }
  // The game-log legend derives its label from display.line.source (LINE_SOURCE_LABEL in game-logs.html)
  // rather than a hard-coded string.
  if (j.card === "game-logs" && j.structured && j.structured.line) {
    const label = { season_average: "Season avg", posted_line: "Line" }[j.structured.line.source] || j.structured.line.source;
    const legend = await frame.locator(".legend").first().innerText().catch(() => "");
    if (j.structured.games && j.structured.games.length && !legend.includes(label)) {
      errors.push(`${j.file}: legend missing line-source label "${label}" (got "${legend}")`);
    }
  }
  // crf04/statsplus#107: the card shows the tool text's as-of footer (`data_as_of`), line for line.
  const asOf = (j.structured && j.structured.data_as_of) || [];
  const shownAsOf = await frame.locator(".as-of p").allInnerTexts();
  if (JSON.stringify(shownAsOf) !== JSON.stringify(asOf)) {
    errors.push(`${j.file}: as-of footer ${JSON.stringify(shownAsOf)}, expected ${JSON.stringify(asOf)}`);
  }
  if (asOf.length && !j.text.endsWith(asOf.join("\n"))) errors.push(`${j.file}: as-of footer is not the text's last lines`);
  const height = (await page.evaluate(() => window.__log.sizes)).at(-1);
  console.log(`${j.file.padEnd(30)} height=${height}px`);
  await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}.png`, import.meta.url).pathname });
  // The Matchup card is a court sheet (crf04/statsplus-mcp#28): PTS first, and each market tile switches
  // the market inside the card. Every market is selected in turn and its court and butterflies counted.
  if (j.card === "matchup" && j.structured && j.structured.markets && j.structured.markets.length) {
    const d = j.structured;
    const spatialOf = (m) => (m.bases || []).find((b) => ["Shot zones", "Assist locations"].includes(b.base));
    const first = (d.markets.find((m) => m.market === "PTS") || d.markets[0]).market;
    const selected = await frame.locator(".tile.on .k").innerText();
    if (selected !== first) errors.push(`${j.file}: selected market ${selected}, expected ${first} first`);
    const average = (j.text.match(/average (\d+\.\d)\./) || [])[1];
    const shownAverage = (await frame.locator(".tile.minutes .v").innerText()).trim();
    if (average && shownAverage !== average) errors.push(`${j.file}: MIN tile ${shownAverage}, text says ${average}`);
    const order = [first, ...d.markets.map((m) => m.market).filter((x) => x !== first)];
    for (const market of order) {
      const m = d.markets.find((x) => x.market === market);
      await frame.locator(`[data-market="${market}"]`).click();
      const where = `${j.file} [${market}]`;
      if ((await frame.locator(".tile.on .k").innerText()) !== market) errors.push(`${where}: tile did not select`);
      const spatial = spatialOf(m);
      const courts = await frame.locator(".court").count();
      if (courts !== (spatial ? 1 : 0)) errors.push(`${where}: ${courts} courts, expected ${spatial ? 1 : 0}`);
      if (spatial) {
        const aria = await frame.locator(".court").getAttribute("aria-label");
        if (aria !== `${spatial.base} half court`) errors.push(`${where}: court is "${aria}", expected ${spatial.base}`);
        const sized = await frame.evaluate(() => {
          const box = document.querySelector(".courtbox").getBoundingClientRect().width;
          return [box, document.querySelector(".court").getBoundingClientRect().width];
        });
        if (Math.abs(sized[0] - sized[1]) > 1) errors.push(`${where}: court ${sized[1]}px in a ${sized[0]}px box`);
        const labels = await frame.locator(".rl").count();
        if (labels < 1) errors.push(`${where}: court has no labels`);
      }
      const butterflies = (m.bases || []).filter((b) => b !== spatial);
      const rows = await frame.locator(".bf .lab").count();
      const expected = butterflies.reduce((n, b) => n + b.slices.length, 0);
      if (rows !== expected) errors.push(`${where}: ${rows} butterfly rows, expected ${expected}`);
      if ((await frame.locator(".bf").count()) !== butterflies.length) errors.push(`${where}: butterfly count`);
      if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) {
        errors.push(`${where}: horizontal overflow`);
      }
      const shownAsOf2 = await frame.locator(".as-of p").allInnerTexts();
      if (JSON.stringify(shownAsOf2) !== JSON.stringify(asOf)) errors.push(`${where}: as-of footer changed`);
      if (market === "AST" || (market === order[1] && !d.markets.some((x) => x.market === "AST"))) {
        await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-${market}.png`, import.meta.url).pathname });
      }
    }
  }
  await page.close();
}
await browser.close();
console.log("errors:", errors.length ? errors : "none");
process.exitCode = errors.length ? 1 : 0;
