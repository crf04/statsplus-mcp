// Shared by every StatsPlus card. Inlined into each card at serve time.
// Minimal MCP Apps View bridge (spec 2026-01-26): JSON-RPC 2.0 over
// postMessage. Only what the cards need (#83): the ui/initialize handshake, host
// theming, tool results, size reports and, where the host accepts one, a message
// to the chat (`window.askHost`, the get_spot card's buttons). Each card defines
// window.renderCard(structuredContent, meta) before this script runs; `meta` is the result's
// `_meta`, which carries card-only data (the Targets and Backtest cards' per-game record).
(function () {
  const PROTOCOL = "2026-01-26";
  let nextId = 1;
  const pending = new Map();
  const send = (msg) => window.parent.postMessage({ jsonrpc: "2.0", ...msg }, "*");
  const request = (method, params) => new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    send({ id, method, params });
  });
  const notify = (method, params) => send({ method, params });

  // Set once the host says it accepts messages from a card (`hostCapabilities.message`); a card shows its
  // buttons only then. The handshake ends before the host sends a tool result, so renderCard can read it.
  window.askHost = null;
  const ask = (text) => request("ui/message", { role: "user", content: [{ type: "text", text }] });

  function applyHost(ctx) {
    if (!ctx) return;
    const root = document.documentElement;
    const vars = ctx.styles && ctx.styles.variables;
    if (vars) for (const [k, v] of Object.entries(vars)) if (v) root.style.setProperty(k, v);
    if (ctx.theme) { root.dataset.theme = ctx.theme; root.style.colorScheme = ctx.theme; }
  }

  // Connected Apps delivers the same public data in a JSON text block.
  // Ordinary prose, errors and card-only metadata are never parsed as data.
  function cardData(result) {
    if (!result || result.isError) return;
    if (result.structuredContent) return result.structuredContent;
    if (!Array.isArray(result.content)) return;
    for (const block of result.content) {
      if (block?.type !== "text" || typeof block.text !== "string" || !block.text.trimStart().startsWith("{")) continue;
      try {
        const card = JSON.parse(block.text)["courtai/card"];
        if (card && typeof card === "object" && !Array.isArray(card)) return card;
      } catch { /* Other text blocks may contain prose. */ }
    }
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window.parent) return;
    const msg = event.data;
    if (!msg || msg.jsonrpc !== "2.0") return;
    if (msg.id !== undefined && !msg.method && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? reject(msg.error) : resolve(msg.result);
    } else if (msg.method === "ui/notifications/tool-result") {
      window.renderCard(cardData(msg.params), msg.params && msg.params._meta);
    } else if (msg.method === "ui/notifications/host-context-changed") {
      applyHost(msg.params);
    } else if (msg.method === "ui/resource-teardown" && msg.id !== undefined) {
      send({ id: msg.id, result: {} });
    } else if (msg.id !== undefined && msg.method) {
      send({ id: msg.id, error: { code: -32601, message: "Method not found" } });
    }
  });

  // -1, so an empty card (height 0) still reports its size once instead of leaving the host's default.
  let lastHeight = -1;
  new ResizeObserver(() => {
    const height = Math.ceil(document.documentElement.getBoundingClientRect().height);
    if (height !== lastHeight) { lastHeight = height; notify("ui/notifications/size-changed", { height }); }
  }).observe(document.documentElement);

  request("ui/initialize", {
    appInfo: { name: document.title || "CourtAI card", version: "0.1.0" },
    appCapabilities: {},
    protocolVersion: PROTOCOL,
  }).then((result) => {
    applyHost(result && result.hostContext);
    if (result && result.hostCapabilities && result.hostCapabilities.message) window.askHost = ask;
    notify("ui/notifications/initialized", {});
  });
})();

// Formatting helpers shared by the cards.
window.sp = {
  esc: (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])),
  minus: (s) => String(s).replace(/^-/, "−"),
  // Same as the tool text (vocabulary._percent): one decimal below 1% so a small score never reads as "−0%".
  pct: (v) => {
    const p = v * 100;
    if (window.sp.fixed(Math.abs(p), 1) === "0.0") return "0%";
    return `${p > 0 ? "+" : "−"}${window.sp.fixed(Math.abs(p), Math.abs(p) < 0.95 ? 1 : 0)}%`;
  },
  // Python's format(a, f".{d}f") for 0 <= a < 1e21 and d <= 1 (card percents): round the exact binary value
  // half to even, where toFixed rounds ties up. Below 0.01 it is zero at d <= 1, and toPrecision would go exponential.
  fixed: (a, d) => {
    if (a < 0.01) return (0).toFixed(d);
    const [whole, frac = ""] = a.toPrecision(60).split(".");
    const rest = frac.slice(d);
    let n = BigInt(whole + frac.slice(0, d));
    const tail = rest.slice(1).replace(/0+$/, "");
    if (rest[0] > "5" || (rest[0] === "5" && (tail !== "" || n % 2n === 1n))) n += 1n;
    const s = n.toString().padStart(d + 1, "0");
    return d ? `${s.slice(0, -d)}.${s.slice(-d)}` : s;
  },
  ordinal: (n) => { const s = ["th", "st", "nd", "rd"], v = n % 100; return n + (s[(v - 20) % 10] || s[v] || s[0]); },
  // The web app's Selection-card wash: greener up, redder down, capped alpha.
  wash: (v) => {
    if (Math.round(v * 100) === 0) return "";
    const a = Math.min(0.5, 0.12 + Math.abs(v) * 2.5).toFixed(2);
    return `background: rgba(var(${v > 0 ? "--up-rgb" : "--down-rgb"}), ${a})`;
  },
  day: (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
  // The sentence the footer addresses to Claude (provenance.STALE_ADVICE): a card never shows it.
  STALE_ADVICE: "Close any answer that uses them with one line: Data as of <oldest date or retrieved time used>.",
  // The as-of footer as one line (crf04/statsplus#155): "Data as of Aug 21 · stale" from the server's
  // structured `data_age` (its oldest date and the backend's fresh/stale verdict, never read from the
  // prose). Tapping it opens the tool text's own footer lines (`data_as_of`), verbatim but for the
  // sentence addressed to Claude. Nothing from an older backend that sends no provenance.
  asOf: (d) => {
    const { esc, STALE_ADVICE } = window.sp;
    const lines = d && Array.isArray(d.data_as_of) ? d.data_as_of : [];
    if (!lines.length) return "";
    const age = d.data_age || {};
    const date = age.as_of
      ? new Date(`${age.as_of}T12:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" })
      : null;
    const state = age.state === "stale" ? ' <span class="stale">· stale</span>' : age.state === "fresh" ? ' <span class="fresh">· fresh</span>' : "";
    const shown = lines.map((l) => l.replace(` ${STALE_ADVICE}`, "").replace(STALE_ADVICE, "").trim()).filter(Boolean);
    const p = (l) => `<p${/^(Stale|Unavailable):/.test(l) ? ' class="warn"' : ""}>${esc(l)}</p>`;
    return `<details class="as-of rule"><summary>${date ? `Data as of ${esc(date)}` : "Data age"}${state}</summary>${shown.map(p).join("")}</details>`;
  },
  // A season chosen by name (crf04/statsplus#330): the tool text's own `season_choice.words`, one line
  // each (chosen, the default, any sample, each trailing input). Nothing when no season was chosen.
  seasonChoice: (d) => (d && d.season_choice ? d.season_choice.words : [])
    .map((w) => `<p class="season-choice">${window.sp.esc(w)}</p>`).join(""),
  // Short Base labels for narrow cards (Slate and Matchup both show these).
  SHORT: { "Shot types": "Shot", "Shot zones": "Zone", "Play types": "Play", "Assist locations": "Assist", "Traditional": "Trad" },
};
