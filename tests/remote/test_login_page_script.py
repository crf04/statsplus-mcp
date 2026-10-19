"""Executes the served `/login` page's script under Node, with Firebase and the browser stubbed, so
the sign-in behavior (not just the HTML text) is tested."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from statsplus_mcp.remote.login import login_page_html

RUNNER = Path(__file__).with_name("login_page_runner.js")
FLOW = "flow-123"
CALLBACK = "https://mcp.statsplus.test/login/callback"


def _run(*, redirect_result, callback_status=200, click=False) -> dict:
    assert shutil.which("node"), "node is required to run the login page script"
    html = login_page_html(
        api_key="k", auth_domain="mcp.statsplus.test", project_id="p", flow_id=FLOW, callback_url=CALLBACK
    )
    script = re.search(r'<script type="module">(.*?)</script>', html, re.S).group(1)
    scenario = {"redirectResult": redirect_result, "callbackStatus": callback_status, "click": click}
    out = subprocess.run(
        ["node", str(RUNNER)],
        input=json.dumps({"script": script, "scenario": scenario}),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


def test_without_a_redirect_result_the_button_is_enabled_and_a_click_starts_one_redirect():
    loaded = _run(redirect_result=None)
    assert loaded["signInCalls"] == 0
    assert loaded["buttonEnabledOnLoad"] is True
    assert loaded["fetchCalls"] == []

    clicked = _run(redirect_result=None, click=True)
    assert clicked["signInCalls"] == 1
    assert clicked["buttonDisabled"] is True


def test_a_returned_user_is_posted_to_the_callback_and_the_page_follows_the_redirect():
    state = _run(redirect_result="user")
    assert len(state["fetchCalls"]) == 1
    call = state["fetchCalls"][0]
    assert call["url"] == CALLBACK
    assert call["init"]["method"] == "POST"
    assert call["init"]["body"] == {"flow": FLOW, "id_token": "id-token", "refresh_token": "refresh-token"}
    assert state["replaced"] == ["https://claude.ai/api/mcp/auth_callback?code=abc"]
    assert state["signInCalls"] == 0


def test_a_refused_callback_shows_the_server_reason_and_re_enables_the_button():
    state = _run(redirect_result="user", callback_status=400)
    assert state["replaced"] == []
    assert state["status"] == "callback refused"
    assert state["statusClass"] == "error"
    assert state["buttonDisabled"] is False


def test_an_unexpected_callback_failure_shows_a_retry_line_not_the_response():
    state = _run(redirect_result="user", callback_status=500)
    assert state["replaced"] == []
    assert state["status"] == "Sign-in didn't complete. Please try again."
    assert state["buttonDisabled"] is False


def test_a_failed_redirect_result_shows_a_retry_line_and_never_the_raw_error():
    state = _run(redirect_result="reject")
    assert state["status"] == "Google sign-in didn't finish. Please try again."
    assert state["statusClass"] == "error"
    assert state["buttonDisabled"] is False
    assert state["fetchCalls"] == []
    # Only the code is logged: the error object carries Google tokens.
    assert state["consoleErrors"] == [
        ["CourtAI sign-in failed:", "auth/account-exists-with-different-credential"]
    ]
