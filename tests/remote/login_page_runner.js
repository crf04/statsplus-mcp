// Runs the served /login page's module script under Node with Firebase and the browser stubbed.
// stdin: {script, scenario}; stdout: the observable state as JSON.
const { script, scenario } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const state = { signInCalls: 0, fetchCalls: [], replaced: [] };
const status = { textContent: "", className: "" };
const button = {
  disabled: true,
  handler: null,
  addEventListener(type, fn) { if (type === "click") this.handler = fn; },
};
const document = { getElementById: (id) => ({ "sign-in": button, status })[id] };
const window = { location: { replace: (url) => state.replaced.push(url) } };
const fetch = async (url, init) => {
  state.fetchCalls.push({ url, init: { ...init, body: JSON.parse(init.body) } });
  return {
    ok: scenario.callbackStatus < 300,
    status: scenario.callbackStatus,
    text: async () => "callback refused",
    json: async () => ({ redirect: "https://claude.ai/api/mcp/auth_callback?code=abc" }),
  };
};
const stubs = {
  initializeApp: (config) => ({ config }),
  getAuth: () => ({ authStateReady: async () => {} }),
  GoogleAuthProvider: class {},
  getRedirectResult: async () => {
    if (scenario.redirectResult === "reject") {
      const error = new Error("redirect failed");
      error.code = "auth/account-exists-with-different-credential";
      error.customData = { _tokenResponse: { oauthAccessToken: "google-access-token" } };
      throw error;
    }
    return scenario.redirectResult === null ? null : {
      user: { getIdToken: async () => "id-token", refreshToken: "refresh-token" },
    };
  },
  signInWithRedirect: async () => { state.signInCalls += 1; },
};
const body = script.replace(/import\s*\{[^}]*\}\s*from\s*"https:[^"]*";/g, "");
state.consoleErrors = [];
console.error = (...args) => state.consoleErrors.push(args);
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

(async () => {
  await new AsyncFunction("document", "window", "fetch", ...Object.keys(stubs), body)(
    document, window, fetch, ...Object.values(stubs));
  await settle();
  state.buttonEnabledOnLoad = !button.disabled;
  if (scenario.click) {
    button.handler();
    await settle();
  }
  console.log(JSON.stringify({ ...state, buttonDisabled: button.disabled, status: status.textContent, statusClass: status.className }));
})();
