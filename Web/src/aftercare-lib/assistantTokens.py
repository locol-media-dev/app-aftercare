"""🔌 Connect an AI assistant: create, list and revoke assistant tokens (CORE-34).

Shown only when AFTERCARE_MCP_ENABLED is on. A new token is held in a local variable for
the one run that created it and is never put in st.session_state, so a rerun - any
click on this page - is enough to make it unrecoverable. That is the point: the page
says it's shown once, and it is.
"""

import io
import json
import os
import zipfile
from datetime import datetime

import requests
import streamlit as st

from apiClient import api_delete, api_get, api_post
from apiClient import AFTERCARE_API_PUBLIC_URL, AFTERCARE_API_URL, MCP_OAUTH_ENABLED, get_api_headers
from plainText import escape_markdown

# Pasted into an assistant on the person's computer: the public address (CORE-74).
MCP_URL = f"{AFTERCARE_API_PUBLIC_URL.rstrip('/')}/api/mcp"

SCOPE_LABELS = {
    "read": "Read: see your surveys, campaigns, ideas, drafts and voices",
    "write": "Edit: save survey answers, ideas, drafts and voices",
    "generate": "Generate (uses AI credit): story ideas, post ideas, drafts and voice analysis",
}
EXPIRY_OPTIONS = {"30 days": 30, "90 days": 90, "1 year": 365}


def _when(ts):
    if not ts:
        return "never"
    return datetime.fromtimestamp(ts).strftime("%d %b %Y, %H:%M")


def _fetch_tokens():
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/assistant-tokens", headers=get_api_headers(), timeout=10)
    except requests.exceptions.RequestException:
        st.error("Couldn't load your assistant tokens. Check your connection and reload.")
        return []
    if response.status_code != 200:
        st.error("Couldn't load your assistant tokens. Reload the page to try again.")
        return []
    return response.json()


def _error_detail(response, fallback):
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    # BackEnd's messages for this route are written for users (assistant_tokens.py);
    # anything else (a 422's validation list, a 429) gets the fallback.
    return detail if isinstance(detail, str) else fallback


SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..",
                                         "examples", "agent-skill"))


def _skill_bundle_zip():
    """The Agent Skill (examples/agent-skill/, CORE-42) as a zip, or None if absent."""
    folder = os.path.join(SKILL_DIR, "app-aftercare")
    if not os.path.isdir(folder):
        return None
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(os.listdir(folder)):
            archive.write(os.path.join(folder, name), f"app-aftercare/{name}")
        for name in ("LICENSE", "NOTICE"):
            path = os.path.join(SKILL_DIR, name)
            if os.path.isfile(path):
                archive.write(path, f"app-aftercare/{name}")
    return buffer.getvalue()


def _client_snippets(token):
    claude_code = (
        f'claude mcp add --transport http app-aftercare {MCP_URL} '
        f'--header "Authorization: Bearer {token}"'
    )
    generic = json.dumps({
        "mcpServers": {
            "app-aftercare": {
                "type": "http",
                "url": MCP_URL,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    }, indent=2)
    return claude_code, generic


st.title("🔌 Connect an AI assistant")
st.write(
    "Let an AI assistant such as Claude work with your App Aftercare content: catch you up, help "
    "with your surveys, plan a campaign and draft posts. It works as you, with the access "
    "you give it. **Nothing is ever posted for you**, by the app or by an assistant."
)
if MCP_OAUTH_ENABLED:
    st.info(
        f"If your assistant connects by signing in (for example a claude.ai connector), "
        f"just add **{MCP_URL}** there and approve it when App Aftercare asks. You don't need a "
        f"token for that."
    )

st.subheader("Create a token")
with st.form("create_assistant_token", clear_on_submit=True):
    name = st.text_input("Name", placeholder="Claude on my laptop", max_chars=80)
    chosen = [scope for scope, label in SCOPE_LABELS.items()
              if st.checkbox(label, value=True, key=f"token_scope_{scope}")]
    expiry_label = st.selectbox("Expires after", list(EXPIRY_OPTIONS), index=1)
    submitted = st.form_submit_button("Create token", type="primary")

if submitted:
    try:
        response = api_post(
            f"{AFTERCARE_API_URL}/api/v2/assistant-tokens",
            json={"name": name, "scopes": chosen, "expires_days": EXPIRY_OPTIONS[expiry_label]},
            headers=get_api_headers(),
            timeout=10,
        )
    except requests.exceptions.RequestException:
        st.error("Couldn't create the token. Check your connection and try again.")
    else:
        if response.status_code == 200:
            token = response.json()["token"]  # local only: never kept in session state
            st.success("Token created.")
            st.warning("This is the only time you'll see this token. Treat it like a password.")
            st.code(token, language=None)
            st.markdown(f"**MCP URL:** `{MCP_URL}`")
            claude_code, generic = _client_snippets(token)
            st.markdown("**Claude Code:**")
            st.code(claude_code, language="bash")
            st.markdown("**Other assistants that accept an HTTP server with a header:**")
            st.code(generic, language="json")
        elif response.status_code == 429:
            st.error("You've created a lot of tokens in the last hour. Try again later.")
        else:
            st.error(_error_detail(response, "Couldn't create the token. Check the form and try again."))

st.subheader("Teach your assistant the steps")
st.write(
    "Download the App Aftercare skill and add it to your assistant. It explains the "
    "order of the steps, when to stop and ask you, and that nothing is ever posted. It "
    "works only with the connection above."
)
_skill_zip = _skill_bundle_zip()
if _skill_zip is not None:
    st.download_button("⬇️ Download the skill (.zip)", data=_skill_zip,
                       file_name="app-aftercare-skill.zip", mime="application/zip")
else:
    st.caption("The skill isn't included in this installation.")

st.subheader("Your assistant tokens")
tokens = _fetch_tokens()
if not tokens:
    st.caption("No assistant tokens yet.")
for token in tokens:
    status = token.get("status", "active")
    scopes = ", ".join(token.get("scopes", []))
    label = escape_markdown(token.get("name", ""))
    if token.get("source") == "oauth":
        label = f"{label} (signed in)"
    info_col, action_col = st.columns([4, 1])
    with info_col:
        st.markdown(f"**{label}** · {status.capitalize()}")
        st.caption(
            f"Access: {scopes} · Created {_when(token.get('created_at'))} · "
            f"Last used {_when(token.get('last_used_at'))} · Expires {_when(token.get('expires_at'))}"
        )
    with action_col:
        if status == "active" and st.button("Revoke", key=f"revoke_{token['id']}", use_container_width=True):
            try:
                response = api_delete(
                    f"{AFTERCARE_API_URL}/api/v2/assistant-tokens/{token['id']}",
                    headers=get_api_headers(), timeout=10,
                )
            except requests.exceptions.RequestException:
                st.error("Couldn't revoke the token. Check your connection and try again.")
            else:
                if response.status_code == 200:
                    st.rerun()
                else:
                    st.error("Couldn't revoke the token. Reload the page and try again.")
