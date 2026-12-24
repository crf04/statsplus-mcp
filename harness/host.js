import { AppBridge, PostMessageTransport } from "@modelcontextprotocol/ext-apps/app-bridge";
window.mountCard = async ({ html, structured, text, meta, theme, width, jsonCard, messages }) => {
  const log = (window.__log = { initialized: false, sizes: [], messages: [] });
  const frame = document.createElement("iframe");
  frame.setAttribute("sandbox", "allow-scripts");
  frame.style.cssText = `width:${width}px;height:40px;border:0;display:block`;
  document.getElementById("slot").appendChild(frame);
  const LIGHT = { "--color-text-primary": "#141413", "--color-text-secondary": "#5e5d59", "--color-text-tertiary": "#87867f",
    "--color-border-tertiary": "rgba(31,30,29,0.15)", "--color-border-secondary": "rgba(31,30,29,0.3)", "--color-background-secondary": "#f0eee6",
    "--font-sans": "ui-sans-serif, system-ui, sans-serif", "--color-text-warning": "#a15c07" };
  const DARK = { "--color-text-primary": "#faf9f5", "--color-text-secondary": "#c2c0b6", "--color-text-tertiary": "#9c9a92",
    "--color-border-tertiary": "rgba(222,220,209,0.15)", "--color-border-secondary": "rgba(222,220,209,0.3)", "--color-background-secondary": "#30302e",
    "--font-sans": "ui-sans-serif, system-ui, sans-serif", "--color-text-warning": "#e8a54b" };
  const bridge = new AppBridge(null, { name: "harness-host", version: "0.0.0" }, messages ? { message: { text: {} } } : {},
    { hostContext: { theme, displayMode: "inline", styles: { variables: theme === "dark" ? DARK : LIGHT } } });
  bridge.onsizechange = ({ height }) => { log.sizes.push(height); if (height) frame.style.height = `${height}px`; };
  bridge.onmessage = async (params) => { log.messages.push(params); return {}; };
  bridge.oninitialized = async () => {
    log.initialized = true;
    await bridge.sendToolInput({ arguments: { game: "DET @ CHA", player: "Cade Cunningham" } });
    const result = { content: [{ type: "text", text }] };
    if (jsonCard) result.content.push({ type: "text", text: JSON.stringify({ "courtai/card": structured }) });
    else result.structuredContent = structured;
    if (meta) result._meta = meta; // card-only data, e.g. the Targets and Backtest cards' per-game record
    await bridge.sendToolResult(result);
  };
  // Like a real host: listen first, then load the View.
  await bridge.connect(new PostMessageTransport(frame.contentWindow, frame.contentWindow));
  frame.srcdoc = html;
};
