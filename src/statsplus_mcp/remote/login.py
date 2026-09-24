"""The Firebase Google sign-in page the MCP serves at `/login`.

Runs `signInWithPopup(GoogleAuthProvider)` client-side and posts the resulting
Firebase ID token and `user.refreshToken` to `/login/callback`. This page's own
domain must be added to Firebase Auth's authorized domains (crf04/statsplus#81);
that is an owner console step, listed under "Unmet live checks" in README.md's
remote-server section.
"""

from __future__ import annotations

_PAGE = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Sign in to StatsPlus</title>
</head>
<body>
<h1>Sign in to StatsPlus</h1>
<p id="status">Starting sign-in...</p>
<script type="module">
  import {{ initializeApp }} from "https://www.gstatic.com/firebasejs/10.12.0/firebase-app.js";
  import {{
    getAuth,
    GoogleAuthProvider,
    signInWithPopup,
  }} from "https://www.gstatic.com/firebasejs/10.12.0/firebase-auth.js";

  const statusEl = document.getElementById("status");
  const app = initializeApp({{
    apiKey: {api_key!r},
    authDomain: {auth_domain!r},
    projectId: {project_id!r},
  }});
  const auth = getAuth(app);

  async function run() {{
    try {{
      const result = await signInWithPopup(auth, new GoogleAuthProvider());
      const idToken = await result.user.getIdToken();
      const refreshToken = result.user.refreshToken;
      statusEl.textContent = "Finishing sign-in...";
      const response = await fetch({callback_url!r}, {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ flow: {flow_id!r}, id_token: idToken, refresh_token: refreshToken }}),
      }});
      if (!response.ok) {{
        statusEl.textContent = "Sign-in failed: " + (await response.text());
        return;
      }}
      const body = await response.json();
      window.location.replace(body.redirect);
    }} catch (error) {{
      statusEl.textContent = "Sign-in failed: " + error;
    }}
  }}
  run();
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
