"""The Firebase Google sign-in page the MCP serves at `/login`.

Signs in with `signInWithRedirect(GoogleAuthProvider)` when the visitor clicks the
sign-in button, never a popup (crf04/statsplus#237): popups are blocked by Safari
without a click and by ad blockers even with one. The browser leaves for Google and
returns to this same URL, `?flow=...` included, where `getRedirectResult` yields the
user; the page then posts the Firebase ID token and `user.refreshToken` to
`/login/callback`. `authDomain` is this server's own host, which `/__/auth/*` proxies
to Firebase's handler (Firebase redirect best practices, option 3), so the redirect
survives storage partitioning. Owner console steps (the redirect URI on the Google
OAuth client, the authorized domain) are listed under "Unmet live checks" in
README.md's remote-server section.

The page wears the web app's brand (statsplus-frontend `src/theme.css` and
`public/logo.svg`), names the app asking for access, and shows only plain-language
errors: a 400 callback's own text, which `provider.py` keeps free of jargon, or a fixed
retry line otherwise; a Firebase failure logs only its error code to the console.
"""

from __future__ import annotations

from html import escape

# statsplus-frontend public/logo.svg, the mark marketplace listings use.
_LOGO = """<svg class="mark" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" aria-hidden="true">
<rect width="512" height="512" rx="112" fill="#F97316"/>
<g transform="translate(256 256) scale(0.86) translate(-250 -298)">
<g fill="#FFFFFF"><circle cx="225" cy="149" r="44"/><circle cx="388" cy="296" r="51"/></g>
<g stroke="#FFFFFF" stroke-width="38">
<line x1="225" y1="185" x2="225" y2="352"/><line x1="122" y1="234" x2="225" y2="243"/>
<line x1="225" y1="252" x2="360" y2="290"/><line x1="225" y1="345" x2="138" y2="462"/>
<line x1="225" y1="345" x2="296" y2="462"/>
</g></g></svg>"""

_FAVICON = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 512 512'%3E"
    "%3Crect width='512' height='512' rx='112' fill='%23F97316'/%3E"
    "%3Cg transform='translate(256 256) scale(0.86) translate(-250 -298)'%3E"
    "%3Cg fill='%23fff'%3E%3Ccircle cx='225' cy='149' r='44'/%3E%3Ccircle cx='388' cy='296' r='51'/%3E%3C/g%3E"
    "%3Cg stroke='%23fff' stroke-width='38'%3E"
    "%3Cline x1='225' y1='185' x2='225' y2='352'/%3E%3Cline x1='122' y1='234' x2='225' y2='243'/%3E"
    "%3Cline x1='225' y1='252' x2='360' y2='290'/%3E%3Cline x1='225' y1='345' x2='138' y2='462'/%3E"
    "%3Cline x1='225' y1='345' x2='296' y2='462'/%3E%3C/g%3E%3C/g%3E%3C/svg%3E"
)

_GOOGLE_G = """<svg class="g" viewBox="0 0 48 48" aria-hidden="true">
<path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>
<path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>
<path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>
<path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/>
</svg>"""

# statsplus-frontend src/theme.css tokens: warm ink ground, one amber accent, Barlow.
_STYLE = """
:root {
  --ink: #0d0b07; --surface: #16130d; --line: rgba(255,255,255,0.08);
  --text: #efe9dc; --dim: #9b937f; --gold: #e8a33d; --miss: #e07a7a;
  --display: 'Barlow Condensed', 'Arial Narrow', sans-serif;
  --sans: 'Barlow', -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
}
* { box-sizing: border-box; }
html, body { margin: 0; min-height: 100%; }
body {
  min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center;
  padding: 24px 16px; color: var(--text); font: 16px/1.5 var(--sans);
  background: radial-gradient(1200px 600px at 50% -10%, #17130b 0%, var(--ink) 60%) fixed var(--ink);
}
main {
  width: 100%; max-width: 400px; padding: 32px 28px; border-radius: 14px;
  background: var(--surface); border: 1px solid var(--line); box-shadow: 0 20px 60px rgba(0,0,0,0.45);
}
.brand { display: flex; align-items: center; gap: 10px; margin-bottom: 24px; }
.mark { width: 36px; height: 36px; flex: none; }
.brand span { font: 700 22px/1 var(--display); letter-spacing: 0.02em; }
h1 { margin: 0 0 8px; font: 700 28px/1.15 var(--display); letter-spacing: 0.01em; }
.lede { margin: 0 0 20px; color: var(--dim); }
ul { margin: 0 0 24px; padding: 0; list-style: none; border-top: 1px solid var(--line); }
li { display: flex; gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--line); font-size: 15px; }
li::before { content: ""; flex: none; width: 8px; height: 8px; margin-top: 8px; border-radius: 50%; background: var(--gold); }
button {
  width: 100%; display: flex; align-items: center; justify-content: center; gap: 12px;
  min-height: 48px; padding: 0 16px; border: 0; border-radius: 8px; cursor: pointer;
  background: #fff; color: #1f1f1f; font: 600 16px/1 var(--sans);
}
button:hover:not(:disabled) { background: #f1f1f1; }
button:focus-visible { outline: 2px solid var(--gold); outline-offset: 3px; }
button:disabled { opacity: 0.55; cursor: default; }
.g { width: 20px; height: 20px; }
#status { min-height: 1.5em; margin: 14px 0 0; text-align: center; font-size: 14px; color: var(--dim); }
#status.error { color: var(--miss); }
footer { margin-top: 20px; font-size: 13px; color: var(--dim); text-align: center; }
footer a { color: var(--dim); }
"""

_HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0d0b07">
<meta name="robots" content="noindex">
<title>{title}</title>
<link rel="icon" href="{favicon}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@700&family=Barlow:wght@400;600&display=swap">
<style>{style}</style>
</head>
<body>
<main>
<div class="brand">{logo}<span>CourtAI</span></div>
"""

_FOOT = """</main>
<footer>CourtAI's official connector &middot; <a href="https://courtai.app">courtai.app</a>
&middot; <a href="https://courtai.app/privacy">Privacy</a> &middot; <a href="https://courtai.app/terms">Terms</a></footer>
</body>
</html>
"""

_SIGN_IN = """<h1>{heading}</h1>
<p class="lede">{lede}</p>
<ul>
<li>It can read your CourtAI data. When you ask, it can save Targets and Saved Filter Sets, and edit or delete a Target. It never edits or deletes a Saved Filter Set.</li>
<li>New to CourtAI? Signing in creates your account. Already use it? Pick the same Google account.</li>
<li>You can disconnect CourtAI at any time from {host_settings}.</li>
</ul>
<button id="sign-in" type="button" disabled>{google_g}Continue with Google</button>
<p id="status" role="status">Loading&hellip;</p>
<script type="module">
  import {{ initializeApp }} from "https://www.gstatic.com/firebasejs/10.12.0/firebase-app.js";
  import {{
    getAuth,
    GoogleAuthProvider,
    signInWithRedirect,
    getRedirectResult,
  }} from "https://www.gstatic.com/firebasejs/10.12.0/firebase-auth.js";

  const statusEl = document.getElementById("status");
  const button = document.getElementById("sign-in");
  const app = initializeApp({{
    apiKey: {api_key!r},
    authDomain: {auth_domain!r},
    projectId: {project_id!r},
  }});
  const auth = getAuth(app);

  function showStatus(text, isError) {{
    statusEl.textContent = text;
    statusEl.className = isError ? "error" : "";
  }}

  // Firebase errors read like "FirebaseError: auth/...": keep them out of the page. Log the
  // code only: an account-conflict error carries Google tokens in `customData._tokenResponse`.
  function failed(error) {{
    console.error("CourtAI sign-in failed:", (error && error.code) || "unknown");
    showStatus("Google sign-in didn't finish. Please try again.", true);
    button.disabled = false;
  }}

  async function finish(user) {{
    showStatus("Finishing sign-in\\u2026", false);
    const idToken = await user.getIdToken();
    const response = await fetch({callback_url!r}, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ flow: {flow_id!r}, id_token: idToken, refresh_token: user.refreshToken }}),
    }});
    if (!response.ok) {{
      // A 400 carries `/login/callback`'s plain-language reason; anything else (a 500 from a
      // JWKS outage, a proxy page) is not ours to show.
      showStatus(
        response.status === 400 ? await response.text() : "Sign-in didn't complete. Please try again.",
        true,
      );
      button.disabled = false;
      return;
    }}
    const body = await response.json();
    showStatus("Signed in. Returning you to {app_short}\\u2026", false);
    window.location.replace(body.redirect);
  }}

  // Leaves for Google; the page reloads at this same URL (flow id included) afterwards.
  button.addEventListener("click", () => {{
    button.disabled = true;
    showStatus("Opening Google\\u2026", false);
    signInWithRedirect(auth, new GoogleAuthProvider()).catch(failed);
  }});

  (async () => {{
    try {{
      const result = await getRedirectResult(auth);
      if (result && result.user) {{
        await finish(result.user);
        return;
      }}
    }} catch (error) {{
      failed(error);
      return;
    }}
    // Enable the button only once Firebase has finished initializing.
    await auth.authStateReady();
    button.disabled = false;
    showStatus("", false);
  }})();
</script>
"""

_ERROR = """<h1>{heading}</h1>
<p class="lede">{message}</p>
"""


def _head(title: str) -> str:
    return _HEAD.format(title=escape(title), favicon=_FAVICON, style=_STYLE, logo=_LOGO)


def login_page_html(
    *,
    api_key: str,
    auth_domain: str,
    project_id: str,
    flow_id: str,
    callback_url: str,
    app_name: str | None = None,
) -> str:
    """`app_name` is the app asking for access ("Claude"), from the flow's allowlisted
    redirect URI; None for a loopback redirect, which any local app can use."""

    if app_name:
        heading = f"Connect CourtAI to {app_name}"
        lede = f"{app_name} is asking to read your CourtAI slates, matchups, game logs and saved Targets."
        if app_name == "Antigravity":
            # Its callback page shows the code to copy, so anyone who started the flow could ask for it.
            lede += " Paste the code you get only into Antigravity, never into a website or a message."
        host_settings = f"{app_name}'s connector settings"
        app_short = app_name
    else:
        heading = "Connect CourtAI"
        lede = "An app on this computer is asking to read your CourtAI slates, matchups, game logs and saved Targets."
        host_settings = "that app's settings"
        app_short = "the app"
    body = _SIGN_IN.format(
        heading=escape(heading),
        lede=escape(lede),
        host_settings=escape(host_settings),
        app_short=escape(app_short),
        google_g=_GOOGLE_G,
        api_key=api_key,
        auth_domain=auth_domain,
        project_id=project_id,
        flow_id=flow_id,
        callback_url=callback_url,
    )
    return _head("Sign in to CourtAI") + body + _FOOT


def login_error_html(message: str) -> str:
    """The branded page `/login` shows instead of the sign-in button when its flow is unusable."""

    body = _ERROR.format(heading="This sign-in link can't be used", message=escape(message))
    return _head("Sign in to CourtAI") + body + _FOOT
