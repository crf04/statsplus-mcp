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
"""

from __future__ import annotations

_PAGE = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Sign in to CourtAI</title>
</head>
<body>
<h1>Sign in to CourtAI</h1>
<p id="status">Loading...</p>
<button id="sign-in" type="button" disabled>Sign in with Google</button>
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

  async function finish(user) {{
    statusEl.textContent = "Finishing sign-in...";
    const idToken = await user.getIdToken();
    const response = await fetch({callback_url!r}, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ flow: {flow_id!r}, id_token: idToken, refresh_token: user.refreshToken }}),
    }});
    if (!response.ok) {{
      statusEl.textContent = "Sign-in failed: " + (await response.text());
      button.disabled = false;
      return;
    }}
    const body = await response.json();
    window.location.replace(body.redirect);
  }}

  // Leaves for Google; the page reloads at this same URL (flow id included) afterwards.
  button.addEventListener("click", () => {{
    button.disabled = true;
    statusEl.textContent = "Redirecting to Google...";
    signInWithRedirect(auth, new GoogleAuthProvider()).catch((error) => {{
      statusEl.textContent = "Sign-in failed: " + error;
      button.disabled = false;
    }});
  }});

  (async () => {{
    try {{
      const result = await getRedirectResult(auth);
      if (result && result.user) {{
        await finish(result.user);
        return;
      }}
    }} catch (error) {{
      statusEl.textContent = "Sign-in failed: " + error;
      button.disabled = false;
      return;
    }}
    // Enable the button only once Firebase has finished initializing.
    await auth.authStateReady();
    button.disabled = false;
    statusEl.textContent = "Sign in with the Google account you use for CourtAI.";
  }})();
</script>
</body>
</html>
"""


def login_page_html(
    *, api_key: str, auth_domain: str, project_id: str, flow_id: str, callback_url: str
) -> str:
    return _PAGE.format(
        api_key=api_key,
        auth_domain=auth_domain,
        project_id=project_id,
        flow_id=flow_id,
        callback_url=callback_url,
    )
