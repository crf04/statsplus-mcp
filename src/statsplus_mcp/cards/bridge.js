// Shared by every StatsPlus card. Inlined into each card at serve time.
// Minimal MCP Apps View bridge (spec 2026-01-26): JSON-RPC 2.0 over
// postMessage. Only what a display-only card needs (#83): the ui/initialize
// handshake, host theming, tool results and size reports. Each card defines
// window.renderCard(structuredContent) before this script runs.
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

  function applyHost(ctx) {
    if (!ctx) return;
    const root = document.documentElement;
    const vars = ctx.styles && ctx.styles.variables;
    if (vars) for (const [k, v] of Object.entries(vars)) if (v) root.style.setProperty(k, v);
    if (ctx.theme) { root.dataset.theme = ctx.theme; root.style.colorScheme = ctx.theme; }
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
      window.renderCard(msg.params && msg.params.structuredContent);
    } else if (msg.method === "ui/notifications/host-context-changed") {
      applyHost(msg.params);
    } else if (msg.method === "ui/resource-teardown" && msg.id !== undefined) {
      send({ id: msg.id, result: {} });
    } else if (msg.id !== undefined && msg.method) {
      send({ id: msg.id, error: { code: -32601, message: "Method not found" } });
    }
  });

  let lastHeight = 0;
  new ResizeObserver(() => {
    const height = Math.ceil(document.documentElement.getBoundingClientRect().height);
    if (height !== lastHeight) { lastHeight = height; notify("ui/notifications/size-changed", { height }); }
  }).observe(document.documentElement);

  request("ui/initialize", {
    appInfo: { name: document.title || "StatsPlus card", version: "0.1.0" },
    appCapabilities: {},
    protocolVersion: PROTOCOL,
  }).then((result) => {
    applyHost(result && result.hostContext);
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
  // The as-of footer: the tool text's own footer lines (`data_as_of`), verbatim; nothing from an
  // older backend that sends no provenance. Stale and unavailable lines are marked for emphasis.
  asOf: (d) => {
    const lines = d && Array.isArray(d.data_as_of) ? d.data_as_of : [];
    if (!lines.length) return "";
    const p = (l) => `<p${/^(Stale|Unavailable):/.test(l) ? ' class="warn"' : ""}>${window.sp.esc(l)}</p>`;
    return `<div class="as-of rule">${lines.map(p).join("")}</div>`;
  },
  // Short Base labels for narrow cards (Slate and Matchup both show these).
  SHORT: { "Shot types": "Shot", "Shot zones": "Zone", "Play types": "Play", "Assist locations": "Assist", "Traditional": "Trad" },
};
