import os
import streamlit as st

# Local runs put BackEnd on localhost, so its port is all that's needed to reach it -
# following LOCOL_BACKEND_PORT here means moving the BackEnd off 8000 doesn't silently
# leave the Web app talking to nothing. Deployments set both URLs below explicitly
# (see k8s/01-configmap.yaml), where this default never comes into play.
_LOCAL_BACKEND = f"http://localhost:{os.environ.get('LOCOL_BACKEND_PORT', '8000')}"

LOCOL_API_URL = os.environ.get('LOCOL_API_URL', _LOCAL_BACKEND)
LOCOL_WWW_URL = os.environ.get('LOCOL_WWW_URL', _LOCAL_BACKEND)

# Seconds to wait on any request that triggers an LLM call. Model latency is
# measured in minutes, not seconds - plain CRUD calls keep their own short
# timeouts so an unreachable backend still fails fast on ordinary page loads.
# Keep the ingress proxy-read-timeout (k8s/05-ingress.yaml) above this, or
# nginx 504s first and the app's own timeout message never gets shown.
LLM_REQUEST_TIMEOUT = int(os.environ.get('LOCOL_LLM_REQUEST_TIMEOUT', '180'))

# Human-readable form of the above, for "timed out after ..." messages - so
# they can't drift out of sync with the value the way hardcoded prose did.
def _describe_timeout(seconds):
    if seconds >= 60 and seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


LLM_TIMEOUT_DESCRIPTION = _describe_timeout(LLM_REQUEST_TIMEOUT)

# Whether the Reddit writing-style analyser on the Find Your Voice page is offered.
# Off by default: Reddit blocks the automated access it depends on (see
# BackEnd/src/find_your_voice.py). BackEnd reads the same variable and refuses the
# request on its own, so the two must be set to the same value or the form is offered
# and then answered with "unavailable".
FIND_YOUR_VOICE_ENABLED = os.environ.get('LOCOL_FIND_YOUR_VOICE_ENABLED', '').lower() in ('true', '1', 'yes')


def _password_limits():
    """The password lengths BackEnd enforces, for the registration form's hint.

    Same variables and the same fallback as BackEnd/src/password_policy.py: whole
    numbers with 1 <= min <= max <= 1024, otherwise both defaults. BackEnd and Web
    share a container, so they always read the same values. If they're invalid,
    BackEnd logs the error; Web just shows the defaults it falls back to as well.
    """
    try:
        low = int(os.environ.get('LOCOL_PASSWORD_MIN_LENGTH', '').strip() or 8)
        high = int(os.environ.get('LOCOL_PASSWORD_MAX_LENGTH', '').strip() or 64)
        if 1 <= low <= high <= 1024:
            return low, high
    except ValueError:
        pass
    return 8, 64


PASSWORD_MIN_LENGTH, PASSWORD_MAX_LENGTH = _password_limits()


def get_api_headers():
    """Get headers with JWT token for API calls"""
    headers = {"Content-Type": "application/json"}
    if hasattr(st.session_state, 'jwt_token') and st.session_state.jwt_token:
        headers["Authorization"] = f"Bearer {st.session_state.jwt_token}"
    return headers


# ---- authenticated API calls -------------------------------------------------
#
# Every call to BackEnd made with the user's token goes through these, so one place
# handles a token BackEnd no longer accepts for this account. Register and login,
# which carry no token, still call requests directly.
#
# The case handled today is HTTP 403 {"detail": "account_on_hold"}: an account gained
# a hold (an operator or plugin placed one) after this session's token was minted.
# The session is signed out and the app reruns to the login form, where logging in
# again shows the hold's messages. st.rerun() raises a BaseException subclass, so the
# `except Exception` blocks around many call sites cannot swallow it.

ACCOUNT_ON_HOLD_NOTICE = (
    "Your account needs attention before you can continue. "
    "Please log in again to see what's needed."
)


def _account_on_hold(response):
    if response.status_code != 403:
        return False
    try:
        return response.json().get("detail") == "account_on_hold"
    except ValueError:
        return False


def api_request(method, url, **kwargs):
    """requests.request with the session's auth headers unless the caller passes its own."""
    import requests
    from session import sign_out

    if "headers" not in kwargs:
        kwargs["headers"] = get_api_headers()
    response = requests.request(method, url, **kwargs)
    if _account_on_hold(response):
        sign_out(ACCOUNT_ON_HOLD_NOTICE)
        st.rerun()
    return response


def api_get(url, **kwargs):
    return api_request("GET", url, **kwargs)


def api_post(url, **kwargs):
    return api_request("POST", url, **kwargs)


def api_put(url, **kwargs):
    return api_request("PUT", url, **kwargs)


def api_delete(url, **kwargs):
    return api_request("DELETE", url, **kwargs)
