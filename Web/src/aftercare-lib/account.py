"""👤 Account: change the password or email, download everything, delete the account
(step 8, G1; BackEnd's /api/v2/account).

Every change asks for the current password: BackEnd checks it again (403
password_incorrect) and limits these changes to 5 an hour. Passwords are only ever in
the form's own widgets for the run that submits them; nothing here keeps them in
st.session_state. The export is fetched on demand and handed to a download button, also
only for that run.
"""

import requests
import streamlit as st

from apiClient import (AFTERCARE_API_URL, PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, api_get,
                       api_patch, api_post, api_request, get_api_headers)
from plainText import escape_markdown
from session import sign_out

ACCOUNT_URL = f"{AFTERCARE_API_URL}/api/v2/account"
TRY_AGAIN = "Something went wrong. Please try again in a moment."
TOO_MANY = "You've made several account changes recently. Please try again later."
DELETED_NOTICE = "Your account has been deleted."


def _message(response, fallback=TRY_AGAIN):
    """BackEnd's message for the problem, written for users; otherwise the fallback."""
    if response.status_code == 429:
        return TOO_MANY
    try:
        body = response.json()
    except ValueError:
        return fallback
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict) and detail.get("message"):
        return detail["message"]
    return fallback


def _load_account():
    try:
        response = api_get(ACCOUNT_URL, headers=get_api_headers(), timeout=10)
    except requests.exceptions.RequestException:
        return None
    return response.json() if response.status_code == 200 else None


st.title("👤 Account")

account = _load_account()
if account is None:
    st.error("Couldn't load your account. Reload the page to try again.")
    st.stop()

st.markdown(f"**Username:** {escape_markdown(account.get('username') or '')}  \n"
            f"**Email:** {escape_markdown(account.get('email') or '')}")

# ---- password ----------------------------------------------------------------------------
st.subheader("Change your password")
with st.form("account_password", clear_on_submit=True):
    current = st.text_input("Current password", type="password")
    new = st.text_input("New password", type="password",
                        help=f"{PASSWORD_MIN_LENGTH}–{PASSWORD_MAX_LENGTH} characters.")
    confirm = st.text_input("Confirm the new password", type="password")
    if st.form_submit_button("Change password"):
        if not (current and new):
            st.error("Enter your current password and a new one.")
        elif new != confirm:
            st.error("The new passwords don't match.")
        else:
            try:
                r = api_patch(f"{ACCOUNT_URL}/password", json={"current_password": current, "new_password": new},
                              headers=get_api_headers(), timeout=15)
                if r.status_code == 204:
                    st.success("Your password has been changed. Other devices stay signed in until "
                               "their session ends.")
                else:
                    st.error(_message(r))
            except requests.exceptions.RequestException:
                st.error(TRY_AGAIN)

# ---- email -------------------------------------------------------------------------------
st.subheader("Change your email")
with st.form("account_email", clear_on_submit=True):
    email = st.text_input("New email address", value="")
    password = st.text_input("Password", type="password", key="account_email_password")
    if st.form_submit_button("Change email"):
        try:
            r = api_patch(f"{ACCOUNT_URL}/email", json={"password": password, "email": email},
                          headers=get_api_headers(), timeout=15)
            if r.status_code == 200:
                st.success("Your email has been changed.")
                st.rerun()
            else:
                st.error(_message(r))
        except requests.exceptions.RequestException:
            st.error(TRY_AGAIN)

# ---- export ------------------------------------------------------------------------------
st.subheader("Download your data")
st.caption("Everything stored for your account, as one JSON file: your surveys, stories, "
           "projects, ideas, drafts, voices, channels, templates and LLM settings (keys hidden).")
with st.form("account_export", clear_on_submit=True):
    password = st.text_input("Password", type="password", key="account_export_password")
    prepare = st.form_submit_button("Prepare download")
if prepare:
    try:
        r = api_post(f"{ACCOUNT_URL}:export", json={"password": password},
                     headers=get_api_headers(), timeout=60)
        if r.status_code == 200:
            st.download_button("⬇️ Download app-aftercare-export.json", data=r.content,
                               file_name="app-aftercare-export.json", mime="application/json")
        else:
            st.error(_message(r))
    except requests.exceptions.RequestException:
        st.error(TRY_AGAIN)

# ---- delete ------------------------------------------------------------------------------
st.subheader("Delete your account")
st.warning("This deletes your account and everything in it, and can't be undone. "
           "Download your data first if you want to keep it. Your username stays reserved.")
with st.form("account_delete", clear_on_submit=True):
    password = st.text_input("Password", type="password", key="account_delete_password")
    sure = st.checkbox("I understand that everything will be deleted")
    if st.form_submit_button("Delete my account", type="primary"):
        if not sure:
            st.error("Tick the box to confirm.")
        else:
            try:
                r = api_request("DELETE", ACCOUNT_URL, json={"password": password},
                                headers=get_api_headers(), timeout=30)
                if r.status_code == 204:
                    sign_out(DELETED_NOTICE)
                    st.rerun()
                else:
                    st.error(_message(r))
            except requests.exceptions.RequestException:
                st.error(TRY_AGAIN)
