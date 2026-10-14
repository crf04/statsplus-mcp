// Shared by the Targets and Backtest cards (crf04/statsplus#154): the web app's Target record
// (statsplus-frontend src/targets/TargetRecord.js), drawn from the tool's Backtest summary
// (structuredContent: every figure is the tool text's own string, never recomputed here) and its
// card-only per-game record (_meta["courtai/record"]: {columns, players, games}, oldest first), whose
// margins only colour the squares. Inlined into each card's script at serve time; window.sp (bridge.js)
// is read lazily, since the bridge runs after the card's own script.
window.rec = (() => {
  const esc = (s) => window.sp.esc(s == null ? "" : s);
  const fin = Number.isFinite;
  const unit = (c) => (c.endsWith("/36") ? c : c.endsWith("%") ? "pp" : c === "PTS/FGA" ? "PTS/FGA" : `${c}/game`);
  // Green or red by the sign of the tool's one-decimal string, as the web colours its rounded figure.
  const tone = (text) => { const v = parseFloat(String(text == null ? "" : text)); return v > 0 ? "hit" : v < 0 ? "miss" : ""; };
  const r1 = (v) => { if (!fin(v)) return null; const d = Number(v.toFixed(1)); return Object.is(d, -0) ? 0 : d; };
  const sgn = (v) => { const d = r1(v); return d === null ? "—" : `${d > 0 ? "+" : ""}${d.toFixed(1)}`; };
  const n1 = (v) => (v == null || !fin(v) ? "—" : v.toFixed(1));
  const gn = (v) => (v == null || !fin(v) ? "—" : String(Number(v.toFixed(1))));
  const mdy = (iso) => new Date(`${iso}T12:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  const day = (iso) => new Date(`${iso}T12:00:00Z`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
  const margin = (g, c) => { const m = g.margins && g.margins[c]; return m == null ? null : m; };
  // TargetRecord.scaleFor / grade: a margin's colour step is its size against the 90th percentile.
  const scaleFor = (games, c) => {
    const m = games.map((g) => margin(g, c)).filter((x) => x !== null).map(Math.abs).sort((a, b) => a - b);
    return m[Math.min(m.length - 1, Math.floor(m.length * 0.9))] || 1;
  };
  const grade = (m, s) => (m === null ? "g-na" : m === 0 ? "g-neutral"
    : `g-${m > 0 ? "hit" : "miss"}-${Math.min(4, Math.max(1, Math.ceil((Math.abs(m) / s) * 4)))}`);
  const games = (r) => (r && Array.isArray(r.games) ? r.games : []);
  const tipText = (r, g, c) => {
    const p = r.players[g.player] || {};
    return `${mdy(g.date)} · ${p.name} · ${gn(g.values[c])} ${c} · season ${n1((p.season || {})[c])} · ${sgn(margin(g, c))}`;
  };

  // A Conditions sentence (get_targets' or backtest_draft_target's words) as the web's short chip.
  function condChip(words) {
    let m = words.match(/where (.+?) played (at least|under|fewer than) (\d+) minutes/);
    if (m) return `${m[1].split(" ").slice(-1)[0]} ${m[2] === "at least" ? "≥" : "<"} ${m[3]} min`;
    if ((m = words.match(/more than (\d+) minutes/))) return `games > ${m[1]} min`;
    const from = words.match(/(?:on or after|from) (\d{4}-\d\d-\d\d)/), to = words.match(/(?:on or before|to|through) (\d{4}-\d\d-\d\d)/);
    if (from || to) return [from && `from ${mdy(from[1])}`, to && `to ${mdy(to[1])}`].filter(Boolean).join(" ");
    return words;
  }
  const condChips = (conditions) => (conditions && conditions.length
    ? `<div class="conds">${conditions.map((c) => `<span class="cond" title="${esc(c)}">${esc(condChip(c))}</span>`).join("")}</div>` : "");
  const playerMinutes = (conditions) => {
    const m = (conditions || []).map((c) => c.match(/more than (\d+) minutes/)).find(Boolean);
    return m ? m[1] : null;
  };
  // TargetRecord's empty sentence: a player-minutes Condition can be why no appearance is left.
  const emptyText = (opponent, conditions) => (playerMinutes(conditions) !== null
    ? "No qualifying appearances match these backtest conditions."
    : `Nobody qualifying has faced ${opponent} yet.`);

  // The Backtest season line: season, the opponent games the Conditions kept, the minutes floor.
  function btLabel(season, considered, opponent, conditions) {
    const c = considered || {};
    const kept = c.kept != null && c.kept !== c.played ? ` · <span class="num">${c.kept} of ${c.played}</span> ${esc(opponent)} games kept` : "";
    const floor = playerMinutes(conditions);
    const mins = floor !== null ? ` · <span class="num">games over ${floor} min</span>` : "";
    return `<p class="btlabel">Backtest · ${esc(season)}${kept}${mins}</p>`;
  }

  function strip(summary, playerGames, graded, id) {
    const tiles = summary.map((c) => {
      const used = c.used != null ? `<small>${c.used} of ${playerGames} player-games used</small>` : "";
      return `<li class="stat"><button type="button" aria-pressed="${c.column === graded}" data-grade="${id}|${esc(c.column)}">
        <small>${esc(c.column)}</small><b class="${tone(c.mean_difference)}">${esc(c.mean_difference || "—")} <span class="unit">${esc(unit(c.column))}</span></b>
        <small>${esc(c.relative_difference || "—")} vs baseline</small><small class="hr">Hit rate <b>${esc(c.hit_rate || "—")}</b></small>${used}</button></li>`;
    }).join("");
    return `<ul class="strip" aria-label="Backtest summary"><li class="sample"><b>${playerGames}</b> <small>player-games</small></li><li class="brk" aria-hidden="true"></li>${tiles}</ul>`;
  }

  function waffle(r, graded, id, empty) {
    const list = games(r);
    if (!list.length) return `<p class="none">${esc(empty)}</p>`;
    const s = scaleFor(list, graded);
    return `<ul class="waffle" data-rec="${id}" aria-label="${list.length} games, oldest to newest, graded by ${esc(graded)} margin">${list
      .map((g, i) => `<li tabindex="0" data-i="${i}" class="${grade(margin(g, graded), s)}" aria-label="${esc(tipText(r, g, graded))}"></li>`).join("")}</ul>
      <p class="tip" data-tip="${id}">&nbsp;</p>`;
  }

  const KEYS = ["miss-4", "miss-3", "miss-2", "miss-1", "neutral", "hit-1", "hit-2", "hit-3", "hit-4"];
  const key = (graded, proxy) => `<div class="key"><span>short by more</span>${KEYS.map((k) => `<i class="g-${k}"></i>`).join("")}<span>beat by more</span>
    <details><summary>${esc(graded)} vs the player’s own season average</summary><p>${esc(proxy)}</p></details></div>`;

  // The record under its season line: strip, waffle (or the empty sentence), key.
  const record = ({ summary, playerGames, graded, id, rec, proxy, empty }) =>
    `<div class="record">${strip(summary, playerGames, graded, id)}${waffle(rec, graded, id, empty)}${key(graded, proxy)}</div>`;

  // T2's one-line distribution: every graded margin, worst to best.
  function dist(r, graded) {
    const list = games(r), s = scaleFor(list, graded);
    const ms = list.map((g) => margin(g, graded)).filter((x) => x !== null).sort((a, b) => a - b);
    return `<span class="dist" title="${ms.length} player-games, worst to best on ${esc(graded)}">${ms.map((m) => `<i class="${grade(m, s)}"></i>`).join("")}</span>`;
  }

  // The web's Games list (TargetGameRows): newest first, 12 rows until "Show all".
  function gamesList(r, columns, graded, all) {
    const list = games(r), s = scaleFor(list, graded), newest = [...list].reverse(), shown = all ? newest : newest.slice(0, 12);
    const rows = shown.map((g) => {
      const p = r.players[g.player] || {}, m = margin(g, graded);
      const rest = columns.filter((c) => c !== graded).map((c) => `<span>${esc(c)} ${gn(g.values[c])} <em class="${tone(sgn(margin(g, c)))}">${sgn(margin(g, c))}</em></span>`).join("");
      return `<li><i class="sq ${grade(m, s)}"></i><time datetime="${esc(g.date)}">${mdy(g.date)}</time>
        <span class="who"><b>${esc(p.name)}</b> <small>${esc(p.team)}</small></span>
        <span class="line"><b>${gn(g.values[graded])}</b> ${esc(graded)}<small> vs ${n1((p.season || {})[graded])}</small></span>
        <span class="mg ${tone(sgn(m))}">${sgn(m)}</span><span class="rest">${rest}</span></li>`;
    }).join("");
    const more = list.length > 12 ? `<button type="button" class="more" data-all>${all ? "Show first 12 games" : `Show all ${list.length} games`}</button>` : "";
    return `<section class="games" aria-label="Backtest games"><div class="gh"><span>Games</span><small>${list.length} · newest first · graded on ${esc(graded)}</small></div><ol>${rows}</ol>${more}</section>`;
  }

  // Hover, focus or tap on a square shows its game under the waffle (the web's per-square title).
  function wireTips(recordOf, gradedOf) {
    const root = document;
    const show = (event) => {
      const li = event.target.closest && event.target.closest(".waffle li");
      if (!li) return;
      const id = li.parentElement.dataset.rec, r = recordOf(id), g = games(r)[+li.dataset.i];
      const tip = root.querySelector(`[data-tip="${id}"]`);
      if (!g || !tip) return;
      root.querySelectorAll(".waffle li.on").forEach((x) => x.classList.remove("on"));
      li.classList.add("on");
      tip.textContent = tipText(r, g, gradedOf(id));
    };
    for (const type of ["mouseover", "focusin", "click"]) root.addEventListener(type, show);
  }

  return { esc, unit, tone, day, mdy, condChips, emptyText, btLabel, strip, waffle, key, record, dist, gamesList, wireTips, games };
})();
