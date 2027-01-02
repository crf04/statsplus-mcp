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

const base = ["slate", "matchup", "game-logs", "targets", "backtest", "rotation", "spot", "minutes", "positions"].map(load);
const edges = [
  { ...loadFixture("matchup", "matchup-unscheduled"), name: "matchup-unscheduled" },
  { ...loadFixture("matchup", "matchup-no-line"), name: "matchup-no-line" },
  { ...loadFixture("game-logs", "game-logs-empty"), name: "game-logs-empty" },
  { ...loadFixture("game-logs", "game-logs-thin"), name: "game-logs-thin" },
  { ...loadFixture("game-logs", "game-logs-namesake"), name: "game-logs-namesake" },
  { ...loadFixture("game-logs", "game-logs-user-line"), name: "game-logs-user-line" },
  { ...loadFixture("game-logs", "game-logs-closing"), name: "game-logs-closing" },
  { ...loadFixture("game-logs", "game-logs-closing-only"), name: "game-logs-closing-only" },
  { ...loadFixture("game-logs", "game-logs-posted-line"), name: "game-logs-posted-line" },
  { ...loadFixture("game-logs", "game-logs-line-sources"), name: "game-logs-line-sources" },
  { ...loadFixture("game-logs", "game-logs-selected-season"), name: "game-logs-selected-season" },
  ...["slate", "matchup", "matchup-unscheduled"].map((name) => ({
    ...loadFixture(name.split("-")[0], `${name}-selected-season`),
    name: `${name}-selected-season`,
  })),
  ...["slate", "matchup", "game-logs"].flatMap((card) =>
    ["fresh", "stale", "unavailable"].map((s) => ({ ...loadFixture(card, `${card}-as-of-${s}`), name: `${card}-as-of-${s}` }))
  ),
  // An Apps host mounts the card for every call; an answer with no card view must draw nothing.
  { ...loadFixture("matchup", "matchup-as-of-empty-slate"), name: "matchup-as-of-empty-slate", empty: true },
  // crf04/statsplus#550: the game-wide Matchup and a team's `without` split.
  { ...loadFixture("matchup", "matchup-game"), name: "matchup-game" },
  { ...loadFixture("rotation", "rotation-split"), name: "rotation-split" },
  { ...loadFixture("slate", "slate-as-of-full"), name: "slate-as-of-full" },
  // crf04/statsplus#233: the rotation card's overtime game.
  { ...loadFixture("rotation", "rotation-ot"), name: "rotation-ot" },
  // A player-mode call: an Apps host still mounts the card, which must draw nothing.
  { ...loadFixture("rotation", "rotation-player"), name: "rotation-player", empty: true },
  { ...loadFixture("spot", "spot-full"), name: "spot-full", messages: true },
  { ...loadFixture("spot", "spot-season"), name: "spot-season" },
  { ...loadFixture("spot", "spot-closing"), name: "spot-closing" },
  { ...loadFixture("spot", "spot-needs-choice"), name: "spot-needs-choice", empty: true },
  // The get_minutes card: one view per kind of question, a finished date, and an answer with no read.
  ...["minutes-slate", "minutes-game", "minutes-player", "minutes-asked", "minutes-compare", "minutes-without", "minutes-final"].map((name) => ({ ...loadFixture("minutes", name), name })),
  { ...loadFixture("minutes", "minutes-needs-choice"), name: "minutes-needs-choice", empty: true },
  // crf04/statsplus#656: the get_board hit rates card. board-slate and board-game are real production rows, written
  // by hand to fixtures/ (see the pull request); the rest come from build_fixtures.py. Every other get_board answer
  // draws nothing.
  ...["board-slate", "board-game", "board-edges", "board-one-game", "board-long-stat", "board-no-line"]
    .filter((name) => fs.existsSync(new URL(`fixtures/${name}.json`, import.meta.url)))
    .map((name) => ({ ...loadFixture("board", name), name })),
  ...["board-plain", "board-unavailable"].map((name) => ({ ...loadFixture("board", name), name, empty: true })),
  // crf04/statsplus#668: the defense by position card. positions-live-* are real production answers, written by
  // hand to fixtures/ (see the pull request); any other Base draws nothing.
  ...["positions-five", "positions-thin", "positions-live-groups", "positions-live-five"]
    .filter((name) => fs.existsSync(new URL(`fixtures/${name}.json`, import.meta.url)))
    .map((name) => ({ ...loadFixture("positions", name), name })),
  { ...loadFixture("positions", "positions-other-base"), name: "positions-other-base", empty: true },
  // crf04/statsplus#154: the Targets (T2) and Backtest (B1) cards' edge states.
  ...["targets-unavailable", "targets-as-of-stale"].map((name) => ({ ...loadFixture("targets", name), name })),
  ...["backtest-full", "backtest-empty", "backtest-needs-choice"].map((name) => ({ ...loadFixture("backtest", name), name })),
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
// ONLY=rotation renders just the jobs whose file name starts with it.
const only = process.env.ONLY || "";
const jobs = [
  ...base.flatMap((c) => variants.map((v) => ({ ...c, ...v, file: `${c.card}-${v.name}` }))),
  ...base.flatMap((c) => variants.map((v) => ({ ...c, ...v, jsonCard: true, file: `gemini-${c.card}-${v.name}` }))),
  ...edges.flatMap((c) => variants.map((v) => ({ ...c, ...v, file: `${c.name}-${v.name}` }))),
].filter((j) => j.file.startsWith(only));

async function rotationChecks(page, frame, j) {
  const where = (step) => `${j.file} [${step}]`;
  const rows = () => frame.locator(".only-phone .row").count();
  if (j.width > 520) {
    if ((await frame.locator(".only-phone .row").first().isVisible().catch(() => false))) errors.push(`${where("layout")}: phone layout shown on a wide card`);
    if ((await frame.locator(".only-desk .row").count()) === 0) errors.push(`${where("layout")}: no rows`);
    return;
  }
  if (await frame.locator(".only-desk .row").first().isVisible().catch(() => false)) errors.push(`${where("layout")}: wide layout shown on a phone card`);
  const folds = frame.locator(".only-phone [data-fold]");
  if ((await folds.count()) === 0) { errors.push(`${where("fold")}: no fold`); return; }
  const before = await rows();
  await folds.first().click();
  if ((await rows()) <= before) errors.push(`${where("fold")}: did not expand`);
  if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) errors.push(`${where("fold open")}: horizontal overflow`);
  await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-fold-open.png`, import.meta.url).pathname });
  await frame.locator(".only-phone [data-fold]").first().click();
  if ((await rows()) !== before) errors.push(`${where("fold")}: did not collapse`);
}

// The get_board hit rates card: ten rows, both toggle ends, a column sort, "Show all" and the game picker, by
// mouse and keyboard, with no sideways scroll and every team code whole.
async function boardChecks(page, frame, j) {
  const where = (step) => `${j.file} [${step}]`;
  const shot = (step) => page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-${step}.png`, import.meta.url).pathname });
  const fits = async (step) => {
    if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) errors.push(`${where(step)}: horizontal overflow`);
    const cut = await frame.evaluate(() => [...document.querySelectorAll(".who")].filter((w) => {
      const cell = w.closest("td").getBoundingClientRect(), tm = w.querySelector(".tm").getBoundingClientRect(), st = w.querySelector(".st");
      return tm.right > cell.right + 0.5 || (st && st.getBoundingClientRect().right > cell.right + 0.5);
    }).map((w) => w.textContent));
    if (cut.length) errors.push(`${where(step)}: team code or tag cut off for ${JSON.stringify(cut.slice(0, 3))}`);
  };
  const v = j.meta["courtai/board"];
  const rows = () => frame.locator("tbody tr").count();
  await fits("opens");
  if (!v.rows.length) {
    const said = (await frame.locator(".none").innerText()).trim();
    if (said !== v.none) errors.push(`${where("none")}: "${said}", expected the text's "${v.none}"`);
    if (await frame.locator("table").count()) errors.push(`${where("none")}: a table drawn with no rows`);
    return;
  }
  if ((await rows()) !== Math.min(10, v.rows.length)) errors.push(`${where("rows")}: ${await rows()} rows`);
  if ((await frame.locator("select").count()) !== (v.games.length > 1 ? 1 : 0)) errors.push(`${where("picker")}: picker shown with ${v.games.length} games`);
  const lowest = frame.locator('[data-v="under"]');
  await lowest.focus();
  await page.keyboard.press("Enter");
  if ((await lowest.getAttribute("aria-pressed")) !== "true") errors.push(`${where("lowest")}: Enter did not press Lowest`);
  if (!(await frame.evaluate(() => document.activeElement && document.activeElement.dataset.v === "under"))) errors.push(`${where("lowest")}: focus lost on redraw`);
  await fits("lowest");
  await shot("lowest");
  await frame.locator('[data-v="over"]').click();
  await frame.locator('[data-v="last_5"]').click();
  if ((await frame.locator('th[aria-sort="descending"]').innerText()).trim() !== "Last 5") errors.push(`${where("sort")}: Last 5 not sorted`);
  await fits("sort");
  await shot("sort-last-5");
  await frame.locator('[data-v="last_10"]').click();
  if (v.rows.length > 10) {
    await frame.locator("[data-more]").click();
    if ((await rows()) !== v.rows.length) errors.push(`${where("all")}: ${await rows()} rows, expected ${v.rows.length}`);
    await fits("all");
    await shot("all");
    await frame.locator("[data-less]").click();
    if ((await rows()) !== 10) errors.push(`${where("fewer")}: ${await rows()} rows after Show fewer`);
  }
  if (v.games.length > 1) {
    const game = v.games.at(-1).label;
    await frame.locator("select").selectOption(game);
    const want = Math.min(10, v.rows.filter((r) => r.game === game).length);
    if ((await rows()) !== want) errors.push(`${where("game")}: ${await rows()} rows for ${game}, expected ${want}`);
    await fits("game");
    await shot("game");
    await frame.locator("select").selectOption("");
  }
}

// The defense by position card: every stat of it, a column sort and "Show all", by mouse and keyboard, with no
// sideways scroll and no figure cut off.
async function positionsChecks(page, frame, j) {
  const where = (step) => `${j.file} [${step}]`;
  const shot = (step) => page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-${step}.png`, import.meta.url).pathname });
  const v = j.meta["courtai/positions"];
  const fits = async (step) => {
    const wide = await frame.evaluate(() => [
      document.documentElement.scrollWidth > document.documentElement.clientWidth ? "card" : "",
      ...[...document.querySelectorAll("td, th, .seg button")].filter((c) => c.scrollWidth > c.clientWidth + 1).map((c) => c.textContent),
    ].filter(Boolean));
    if (wide.length) errors.push(`${where(step)}: overflow in ${JSON.stringify(wide.slice(0, 3))}`);
  };
  const teams = () => frame.locator('tbody th[scope="row"]').allInnerTexts();
  await fits("opens");
  for (const stat of Object.keys(v.stats)) {
    if (v.main.includes(stat)) await frame.locator(`.seg [data-v="${stat}"]`).click();
    else await frame.locator("select").selectOption(stat);
    const thin = v.stats[stat].filter((c) => c.thin).length;
    if (!!thin !== !!(await frame.locator(".note").count())) errors.push(`${where(stat)}: ${thin} thin positions and the wrong note`);
    await fits(stat);
  }
  const first = v.stats[Object.keys(v.stats).at(-1)], last = first.at(-1);
  const head = frame.locator("thead button").last();
  await head.focus();
  await page.keyboard.press("Enter");
  if (!(await frame.evaluate((p) => document.activeElement.dataset.v === p, last.position))) errors.push(`${where("sort")}: focus lost on redraw`);
  const want = last.teams.filter((t) => t[1] !== null)[0][0];
  if ((await teams())[0] !== want) errors.push(`${where("sort")}: ${(await teams())[0]} first, expected ${want}`);
  await shot("sorted");
  const more = frame.locator(".more");
  if (await more.count()) {
    await more.click();
    if ((await teams()).length !== 30) errors.push(`${where("all")}: ${(await teams()).length} teams`);
    await fits("all");
    await shot("all");
    await more.click();
    if ((await teams()).length !== 10) errors.push(`${where("fewer")}: ${(await teams()).length} teams`);
  }
}

// The get_minutes card: a Slate's biggest change opens his game, and Q shows a lineup without a player.
async function minutesChecks(page, frame, j) {
  const where = (step) => `${j.file} [${step}]`;
  const shot = (step) => page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-${step}.png`, import.meta.url).pathname });
  const fits = async (step) => {
    if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) errors.push(`${where(step)}: horizontal overflow`);
  };
  await fits("opens");
  const view = j.meta["courtai/minutes"], opens = view.players ? ".cmp" : view.sitting ? ".moves" : "";
  if (opens) {
    if (!(await frame.locator(opens).count())) errors.push(`${where("asked")}: no rows`);
    if (await frame.locator(".line").count()) errors.push(`${where("asked")}: a lineup shown before it is opened`);
    const full = frame.locator(".full-view");
    if (!(await full.count())) return;
    await full.click();
  }
  if (view.games.length > 1) {
    if (await frame.locator(".line").count()) errors.push(`${where("slate")}: a lineup shown before a game is picked`);
    await frame.locator(".change").first().click();
    if ((await frame.locator(".games [aria-pressed=true]").count()) !== 1) errors.push(`${where("pick")}: no game opened`);
    await fits("pick");
    await shot("picked");
    const asked = frame.locator(".games [aria-pressed=false]", { hasText: " Q" });
    if (await asked.count()) await asked.first().click();
  }
  if (!(await frame.locator(".line").count())) errors.push(`${where("lineup")}: no rows`);
  const q = frame.locator(".q[aria-pressed=false]");
  if (await q.count()) {
    await q.first().click();
    if (!(await frame.locator(".sits").count())) errors.push(`${where("sits")}: nobody sits`);
    if (!(await frame.locator(".gain").count())) errors.push(`${where("sits")}: nobody gains`);
    await fits("sits");
    await shot("sits");
  }
}

// crf04/statsplus#154: the Targets and Backtest cards draw the web app's Target record from the tool's
// summary and its card-only `_meta["courtai/record"]`. A Targets row opens on a tap, a summary tile regrades
// the waffle, the waffle has one square per player-game, the tiles wrap two per row on a phone, and the
// Backtest's Games list shows 12 rows until "Show all".
async function spotChecks(page, frame, j) {
  const where = (step) => `${j.file} [${step}]`;
  const v = j.meta["courtai/spot"];
  if ((await frame.locator(".bar").count()) !== v.games.length) errors.push(`${where("bars")}: one bar per game`);
  const chips = frame.locator(".ln");
  if ((await chips.count()) > 1) {
    const line = Number(await chips.nth(1).getAttribute("data-line"));
    await chips.nth(1).click();
    const want = `${v.games.filter((g) => (g.value ?? 0) > line).length}/${v.games.length}`;
    const got = await frame.locator(".stats b").first().innerText();
    if (got !== want) errors.push(`${where("line")}: ${got} over ${line}, expected ${want}`);
    if ((await frame.locator(".at").textContent()) !== String(line)) errors.push(`${where("line")}: the drawn line did not move`);
    await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-line.png`, import.meta.url).pathname });
    await chips.nth(0).click();
  }
  const lanes = frame.locator("[data-lane]");
  if ((await lanes.count()) !== v.missing.length) errors.push(`${where("lanes")}: one row per missing teammate`);
  if (v.missing.length) {
    await lanes.first().click();
    const dim = await frame.locator(".bar.dim").count(), want = v.games.length - v.missing[0].missed.length;
    if (dim !== want) errors.push(`${where("lanes")}: ${dim} bars dimmed, expected ${want}`);
    await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-lane.png`, import.meta.url).pathname });
    await lanes.first().press("Enter");
    if (await frame.locator(".bar.dim").count()) errors.push(`${where("lanes")}: Enter did not clear the teammate`);
  }
  // Labels in the plot's gutters stay inside the card and off the bars.
  const clipped = await frame.evaluate(() => {
    const width = document.querySelector(".plot").getBoundingClientRect(), first = document.querySelector(".bar").getBoundingClientRect();
    return [...document.querySelectorAll(".plot text")].filter((t) => {
      const b = t.getBoundingClientRect();
      return b.width && (b.right > width.right + 2 || b.left < width.left - 2 || (t.classList.contains("name") && b.right > first.left + 1));
    }).map((t) => t.textContent);
  });
  if (clipped.length) errors.push(`${where("labels")}: ${JSON.stringify(clipped)} overlap or leave the card`);
  const collided = await frame.evaluate(() => {
    const boxes = [...document.querySelectorAll(".plot text")].map((t) => [t.textContent, t.getBoundingClientRect()]).filter(([, b]) => b.width);
    return boxes.flatMap(([a, x], i) => boxes.slice(i + 1).filter(([, y]) => x.left < y.right - 1 && y.left < x.right - 1 && x.top < y.bottom - 3 && y.top < x.bottom - 3).map(([b]) => `${a} / ${b}`));
  });
  if (collided.length) errors.push(`${where("labels")}: ${JSON.stringify(collided)} collide`);
  await frame.locator(".hit").last().hover();
  if (!(await frame.locator(".tip").innerText()).includes(`${v.games.at(-1).MIN} min`)) errors.push(`${where("tip")}: no game on hover`);
  const asks = frame.locator("[data-ask]");
  if (!!(await asks.count()) !== !!j.messages) errors.push(`${where("asks")}: ${await asks.count()} buttons, host takes messages: ${!!j.messages}`);
  if (j.messages) {
    await asks.first().click();
    await page.waitForTimeout(100);
    const sent = await page.evaluate(() => window.__log.messages);
    if (sent.length !== 1 || sent[0].role !== "user" || !sent[0].content[0].text.includes(j.structured.player)) errors.push(`${where("asks")}: sent ${JSON.stringify(sent)}`);
  }
}

async function recordChecks(page, frame, j) {
  const where = (step) => `${j.file} [${step}]`;
  const overflow = async (step) => {
    if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) errors.push(`${where(step)}: horizontal overflow`);
  };
  const shot = (suffix) => page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-${suffix}.png`, import.meta.url).pathname });
  const twoPerRow = async (step) => {
    const tops = await frame.evaluate(() => [...document.querySelectorAll(".strip .stat")].map((e) => Math.round(e.getBoundingClientRect().top)));
    const rows = Object.values(tops.reduce((acc, t) => ((acc[t] = (acc[t] || 0) + 1), acc), {}));
    const want = j.width < 520 ? (n) => n <= 2 : () => true;
    if (tops.length >= 2 && (!rows.every(want) || (j.width < 520 && rows[0] !== 2))) errors.push(`${where(step)}: tiles per row ${JSON.stringify(rows)}`);
  };
  const regrade = async (step, record) => {
    const tiles = frame.locator(".strip .stat button");
    if ((await tiles.count()) < 2) return;
    const before = await frame.locator(".waffle li").evaluateAll((l) => l.map((x) => x.className).join());
    await tiles.nth(1).click();
    if ((await tiles.nth(1).getAttribute("aria-pressed")) !== "true") errors.push(`${where(step)}: tile did not select`);
    const after = await frame.locator(".waffle li").evaluateAll((l) => l.map((x) => x.className).join());
    const columns = record && record.columns;
    if (before === after && columns && record.games.some((g) => g.margins[columns[0]] !== g.margins[columns[1]])) errors.push(`${where(step)}: waffle did not regrade`);
    await overflow(`${step} regraded`);
    await tiles.nth(0).click();
  };
  const records = (j.meta && j.meta["courtai/record"]) || null;
  if (j.card === "targets") {
    const d = j.structured;
    if ((await frame.locator(".row-top").count()) !== d.targets.length) errors.push(`${where("rows")}: one row per Target`);
    // Open the first row (the Target with the most fits).
    const order = d.targets.map((t, i) => [t, i]).sort((a, b) => b[0].fits.length - a[0].fits.length);
    const [first, index] = order[0];
    await frame.locator(".row-top").first().click();
    if ((await frame.locator(".row.open").count()) !== 1) errors.push(`${where("open")}: row did not open`);
    const b = first.backtest;
    if (b && !b.unavailable) {
      const squares = await frame.locator(".row.open .waffle li").count();
      if (b.player_games && squares !== b.player_games) errors.push(`${where("open")}: ${squares} squares, expected ${b.player_games}`);
      await frame.locator(".row.open .waffle li").first().hover();
      const tip = await frame.locator(".row.open .tip").innerText();
      if (b.player_games && !/ · season /.test(tip)) errors.push(`${where("open")}: waffle tip "${tip}"`);
      await twoPerRow("open");
      await regrade("open", Array.isArray(records) ? records[index] : null);
    }
    await overflow("open");
    await page.waitForTimeout(150);
    await shot("open");
    await frame.locator(".row-top").first().click();
    if ((await frame.locator(".row.open").count()) !== 0) errors.push(`${where("close")}: row did not close`);
  } else if (j.structured.draft) {
    const games = records ? records.games.length : 0;
    if ((await frame.locator(".waffle li").count()) !== games) errors.push(`${where("waffle")}: one square per player-game`);
    if ((await frame.locator(".qrow").count()) !== j.structured.draft.qualifiers.length) errors.push(`${where("rails")}: one rail per Qualifier`);
    await twoPerRow("strip");
    await regrade("strip", records);
    const rows = await frame.locator(".games li").count();
    if (rows !== Math.min(12, games)) errors.push(`${where("games")}: ${rows} rows, expected ${Math.min(12, games)}`);
    if (games > 12) {
      await frame.locator("[data-all]").click();
      if ((await frame.locator(".games li").count()) !== games) errors.push(`${where("all")}: Show all did not list ${games}`);
      await overflow("all");
      await page.waitForTimeout(150);
      await shot("all");
    }
  }
}

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined });
const errors = [];
fs.mkdirSync(new URL("screenshots/", import.meta.url), { recursive: true });
for (const j of jobs) {
  const page = await browser.newPage({
    // Taller than the tallest card (phone Matchup ~2800px): a shorter viewport leaves the
    // iframe below the fold unpainted in the #slot screenshot.
    viewport: { width: j.width + 40, height: j.card === "board" ? 7200 : 3200 },
    deviceScaleFactor: 2,
    colorScheme: j.theme,
  });
  page.on("console", (m) => m.type() === "error" && errors.push(`${j.file}: ${m.text()}`));
  page.on("pageerror", (e) => errors.push(`${j.file}: ${e.message}`));
  await page.setContent(
    `<!doctype html><body style="margin:0;padding:20px;background:${j.bg}"><div id="slot" style="border:1px solid rgba(127,127,127,.3);border-radius:12px;overflow:hidden;width:${j.width}px"></div><script>${bundle}</script></body>`
  );
  await page.evaluate((a) => window.mountCard(a), { html: j.html, structured: j.structured, text: j.text, meta: j.meta, jsonCard: j.jsonCard, messages: j.messages, theme: j.theme, width: j.width });
  await page.waitForFunction(() => window.__log.initialized && window.__log.sizes.length > 0, null, { timeout: 5000 });
  await page.waitForTimeout(300);
  const frame = page.frames()[1];
  const overflow = await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  if (overflow) errors.push(`${j.file}: horizontal overflow`);
  // The Slate card shows every ranked player (the tool returns at most 10 in each of its top and bottom
  // lists) at both widths, with one strip per Base and one segment per Diet slice.
  if (j.card === "slate" && j.structured && j.structured.top) {
    const listed = [...j.structured.top, ...(j.structured.bottom || [])];
    const shown = await frame.locator(".item").count();
    const expected = listed.length;
    if (shown !== expected) errors.push(`${j.file}: expected ${expected} shown Slate items, got ${shown}`);
    const strips = await frame.locator(".strip").count();
    const segments = await frame.locator(".seg > span").count();
    const bases = listed.flatMap((t) => t.bases);
    const slices = bases.reduce((n, b) => n + b.slices.length, 0);
    // Segment width must equal its share of the strip (the strip less its 1px gaps), tiny shares included.
    const widths = await frame.evaluate(() =>
      [...document.querySelectorAll(".seg")].map((seg) => ({
        total: seg.getBoundingClientRect().width,
        widths: [...seg.children].map((c) => c.getBoundingClientRect().width),
      }))
    );
    const strips2 = listed.flatMap((t) => t.bases.map((b) => b.slices.map((x) => parseFloat(x.share))));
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
  // crf04/statsplus#384: the chart's one line is tagged with what it is (a posted line's source and value, a
  // named line as given, the season average); closing lines keep a legend naming their books instead.
  if (j.card === "game-logs" && j.structured && j.structured.line && j.structured.games && j.structured.games.length) {
    const l = j.structured.line;
    if (l.source === "closing") {
      const legend = await frame.locator(".legend").first().innerText().catch(() => "");
      if (!legend.includes("Closing line")) errors.push(`${j.file}: legend "${legend}" does not name the closing lines`);
    } else {
      const want = { posted_line: `${l.provider} ${l.value}`, user: `Your line ${l.value}`, season_average: "Season avg" }[l.source];
      const tag = await frame.locator(".chart .tag").innerText().catch(() => "");
      if (!want || !tag.startsWith(want)) errors.push(`${j.file}: line tag "${tag}", expected it to start "${want}"`);
    }
  }
  // crf04/statsplus#274 and #384: one chip per posted line value, each one line tall; a chip opens its sources
  // in one row, and choosing the last line's source redraws and recounts.
  if (j.card === "game-logs" && j.structured && j.structured.line && j.structured.line.posted_by != null) {
    const where = (step) => `${j.file} [${step}]`;
    const overflow = async (step) => {
      if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) errors.push(`${where(step)}: horizontal overflow`);
    };
    const { providers, books } = j.structured.line.prices;
    const lines = [...new Set([...providers, ...books].map((s) => s.line))];
    const groups = frame.locator(".grp");
    if ((await groups.count()) !== lines.length) errors.push(`${where("groups")}: ${await groups.count()} chips, expected ${lines.length}`);
    const heights = await frame.evaluate(() => [...document.querySelectorAll(".grp")].map((e) => e.getBoundingClientRect().height));
    if (heights.some((h) => h > 26)) errors.push(`${where("groups")}: a line chip wraps (${heights.map(Math.round).join(", ")} px tall)`);
    const on = await frame.locator(".grp.on > b").innerText();
    if (on !== String(j.structured.line.value)) errors.push(`${where("groups")}: chip ${on} starts counted, expected ${j.structured.line.value}`);
    const counted = frame.locator(".grp.on");
    await counted.click();
    const size = [...providers, ...books].filter((s) => s.line === Number(on)).length;
    if ((await frame.locator(".ticker .src").count()) !== size) errors.push(`${where("open")}: ${await frame.locator(".ticker .src").count()} sources, expected ${size}`);
    const chosen = await frame.locator(".ticker .src.on").innerText().catch(() => "");
    if (!chosen.toLowerCase().startsWith(j.structured.line.provider.toLowerCase())) errors.push(`${where("open")}: source "${chosen}" starts chosen, expected ${j.structured.line.provider}`);
    await overflow("open");
    await page.waitForTimeout(100);
    await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-open.png`, import.meta.url).pathname });
    await counted.click();
    await frame.locator(".grp:not(.on)").last().click();
    await frame.locator(".ticker .src").last().click();
    const over = await frame.locator(".metric .v").nth(2).innerText();
    if (over !== "5/11") errors.push(`${where("chosen")}: Hit rate ${over}, expected 5/11`);
    const shown = await frame.evaluate(() => {
      const row = document.querySelector(".ticker").getBoundingClientRect(), on = document.querySelector(".ticker .src.on").getBoundingClientRect();
      return on.left >= row.left - 0.5 && on.right <= row.right + 0.5;
    });
    if (!shown) errors.push(`${where("chosen")}: the chosen source is scrolled out of its row`);
    await overflow("chosen");
    await page.waitForTimeout(100);
    await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-chosen.png`, import.meta.url).pathname });
    await frame.locator(".grp").first().click();
    await frame.locator(".ticker .src", { hasText: j.structured.line.provider }).first().click();
    await frame.locator(".grp").first().click();
  }
  // crf04/statsplus#155: the card ends with one data-age line, a closed <details> whose summary is the
  // server's `data_age` (oldest date, fresh/stale) and whose body is the tool text's footer lines
  // (`data_as_of`, crf04/statsplus#107) less the sentence addressed to Claude. No provenance, no line.
  // The hit rates and position cards show one plain line for the data's age instead.
  const asOf = (!j.empty && !["board", "positions"].includes(j.card) && j.structured && j.structured.data_as_of) || [];
  const ADVICE = "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.";
  const expectedLines = asOf.map((l) => l.replace(` ${ADVICE}`, "").trim()).filter(Boolean);
  const footers = await frame.locator(".as-of").count();
  let summaryText = null;
  if (footers !== (asOf.length ? 1 : 0)) errors.push(`${j.file}: ${footers} as-of footers, expected ${asOf.length ? 1 : 0}`);
  if (asOf.length) {
    const age = j.structured.data_age || {};
    summaryText = (await frame.locator(".as-of summary").innerText()).trim();
    const day = age.as_of ? new Date(`${age.as_of}T12:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" }) : null;
    const want = `${day ? `Data as of ${day}` : "Data age"}${age.state ? ` · ${age.state}` : ""}`;
    if (summaryText !== want) errors.push(`${j.file}: footer summary "${summaryText}", expected "${want}"`);
    if (await frame.locator(".as-of").evaluate((e) => e.open)) errors.push(`${j.file}: footer starts open`);
    const lineHeight = await frame.locator(".as-of").evaluate((e) => e.getBoundingClientRect().height);
    if (lineHeight > 40) errors.push(`${j.file}: closed footer is ${lineHeight}px tall, not one line`);
  }
  if (asOf.length && !j.text.endsWith(asOf.join("\n"))) errors.push(`${j.file}: as-of footer is not the text's last lines`);
  // crf04/statsplus#155: an identity warning (namesake, closest match) stays beside the title.
  if (j.card === "game-logs" && j.structured && j.structured.player) {
    const warning = j.structured.player.identity_warning || null;
    const shown = (await frame.locator(".identity").count()) ? (await frame.locator(".identity").innerText()).trim() : null;
    if (shown !== warning) errors.push(`${j.file}: identity warning "${shown}", expected "${warning}"`);
  }
  // crf04/statsplus#330: a season chosen by name is said under the title, line for line; none without one.
  if (["slate", "matchup", "game-logs"].includes(j.card) && j.structured && !j.empty) {
    const season = j.structured.season_choice ? j.structured.season_choice.words : [];
    const seasonShown = (await frame.locator(".season-choice").allInnerTexts()).map((t) => t.trim());
    if (JSON.stringify(seasonShown) !== JSON.stringify(season)) errors.push(`${j.file}: season lines ${JSON.stringify(seasonShown)}, expected ${JSON.stringify(season)}`);
  }
  const height = (await page.evaluate(() => window.__log.sizes)).at(-1);
  console.log(`${j.file.padEnd(30)} height=${height}px`);
  await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}.png`, import.meta.url).pathname });
  if (asOf.length) {
    await frame.locator(".as-of summary").click();
    await page.waitForTimeout(150);
    const shownAsOf = await frame.locator(".as-of p").allInnerTexts();
    if (JSON.stringify(shownAsOf) !== JSON.stringify(expectedLines)) {
      errors.push(`${j.file}: open footer ${JSON.stringify(shownAsOf)}, expected ${JSON.stringify(expectedLines)}`);
    }
    if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) errors.push(`${j.file}: horizontal overflow with the footer open`);
    await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-footer-open.png`, import.meta.url).pathname });
    await frame.locator(".as-of summary").click();
  }
  // crf04/statsplus#550: the game-wide Matchup's `Every slice` and the rotation split's fold add rows in place.
  const toggle = { "matchup-game": "[data-every]", "rotation-split": "[data-split-fold]" }[j.name];
  if (toggle && (await frame.locator(toggle).count())) {
    const before = await frame.locator(".sl, .srow").count();
    await frame.locator(toggle).click();
    await page.waitForTimeout(100);
    const after = await frame.locator(".sl, .srow").count();
    if (after <= before) errors.push(`${j.file}: ${toggle} shows ${after} rows, not more than ${before}`);
    if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) errors.push(`${j.file}: horizontal overflow after ${toggle}`);
    await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-toggled.png`, import.meta.url).pathname });
    await frame.locator(toggle).click();
  }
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
        // Geometry in court units: each region's shape sits where its name says, and its label sits in it.
        const geo = await frame.evaluate(() => {
          const box = document.querySelector(".courtbox").getBoundingClientRect();
          const out = { shapes: [], labels: {} };
          for (const el of document.querySelectorAll(".court [data-region]")) {
            const b = el.getBBox();
            out.shapes.push([el.dataset.region, Math.round(b.x), Math.round(b.y), Math.round(b.x + b.width), Math.round(b.y + b.height)]);
          }
          for (const el of document.querySelectorAll(".rl")) {
            const r = el.getBoundingClientRect();
            const key = el.dataset.region + (el.classList.contains("rot") ? (r.left - box.left < box.width / 2 ? "L" : "R") : "");
            out.labels[key] = [(r.left + r.width / 2 - box.left) / box.width, (r.top + r.height / 2 - box.top) / box.height];
          }
          return out;
        });
        const want = [["arc", 0, 0, 500, 400], ["corner", 0, 0, 30, 140], ["corner", 470, 0, 500, 140], ["mid", 30, 0, 470, 288], ["paint", 170, 0, 330, 190], ["rim", 190, 0, 310, 135]];
        // The 3-point arc bottoms out near y=288 in Chromium's bounding box; allow a few units either way.
        const close = (g, w) => g.length === w.length && g.every((v, i) => (i === 0 ? v === w[0] : Math.abs(v - w[i]) <= 4));
        if (geo.shapes.length !== want.length || !geo.shapes.every((g, i) => close(g, want[i]))) errors.push(`${where}: court geometry ${JSON.stringify(geo.shapes)}`);
        const at = (k) => geo.labels[k];
        const near = (a, b) => Math.abs(a - b) < 0.04;
        if (!(at("rim") && near(at("rim")[0], 0.5) && at("rim")[1] < 0.3)) errors.push(`${where}: rim label not under the hoop`);
        if (at("paint") && at("rim") && at("mid") && at("arc") && !(at("rim")[1] < at("paint")[1] && at("paint")[1] < at("mid")[1] && at("mid")[1] < at("arc")[1])) {
          errors.push(`${where}: labels are not ordered rim, paint, mid, arc down the court`);
        }
        if (at("cornerL") && !(at("cornerL")[0] < 0.1 && at("cornerR")[0] > 0.9)) errors.push(`${where}: corner labels are not in the corners`);
        const labels = await frame.locator(".rl").count();
        if (labels < 1) errors.push(`${where}: court has no labels`);
      }
      const butterflies = (m.bases || []).filter((b) => b !== spatial && b.base !== "Traditional");
      const trad = (m.bases || []).some((b) => b.base === "Traditional");
      if ((await frame.locator(".trad").count()) !== (trad ? 1 : 0)) errors.push(`${where}: Traditional rank-pill row`);
      const rows = await frame.locator(".bf .lab").count();
      const expected = butterflies.reduce((n, b) => n + b.slices.length, 0);
      if (rows !== expected) errors.push(`${where}: ${rows} butterfly rows, expected ${expected}`);
      if ((await frame.locator(".bf").count()) !== butterflies.length) errors.push(`${where}: butterfly count`);
      if (await frame.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)) {
        errors.push(`${where}: horizontal overflow`);
      }
      const summary2 = asOf.length ? (await frame.locator(".as-of summary").innerText()).trim() : null;
      if ((await frame.locator(".as-of").count()) !== (asOf.length ? 1 : 0) || summary2 !== summaryText) errors.push(`${where}: as-of footer changed`);
      if (market === "AST" || market === "PRA" || (market === order[1] && !d.markets.some((x) => x.market === "AST"))) {
        await page.locator("#slot").screenshot({ path: new URL(`screenshots/${j.file}-${market}.png`, import.meta.url).pathname });
      }
    }
  }
  if ((j.card === "targets" || j.card === "backtest") && j.structured) await recordChecks(page, frame, j);
  // crf04/statsplus#233: the phone layout folds players under 10 minutes into one line that expands in place
  // and collapses again; the wide layout has no fold.
  if (j.card === "spot" && !j.empty) await spotChecks(page, frame, j);
  if (j.card === "minutes" && !j.empty) await minutesChecks(page, frame, j);
  if (j.card === "board" && !j.empty) await boardChecks(page, frame, j);
  if (j.card === "positions" && !j.empty) await positionsChecks(page, frame, j);
  if (j.card === "rotation" && j.structured && j.structured.game) await rotationChecks(page, frame, j);
  if (j.empty) {
    const seen = await frame.evaluate(() => ({ text: document.body.innerText.trim(), height: Math.ceil(document.documentElement.getBoundingClientRect().height) }));
    const sizes = await page.evaluate(() => window.__log.sizes);
    if (sizes[sizes.length - 1] !== 0) errors.push(`${j.file}: reported sizes ${JSON.stringify(sizes)}, not 0`);
    if (seen.text !== "" || seen.height !== 0) errors.push(`${j.file}: an answer with no card view drew ${JSON.stringify(seen)}`);
  }
  await page.close();
}
await browser.close();
console.log("errors:", errors.length ? errors : "none");
process.exitCode = errors.length ? 1 : 0;
