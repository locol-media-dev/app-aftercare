import streamlit as st
import sys
import os
import requests
from urllib.parse import quote
import json

# Add the current directory and aftercare-lib to Python path so we can import survey modules
current_dir = os.path.dirname(os.path.abspath(__file__))
aftercare_lib_dir = os.path.join(current_dir, "aftercare-lib")
for path in (current_dir, aftercare_lib_dir):
    if path not in sys.path:
        sys.path.append(path)

# Logo path
LOGO_PATH = os.path.join(current_dir, "locol-logo.png")

from apiClient import api_get, api_post
from apiClient import AFTERCARE_API_URL, AFTERCARE_WWW_URL, MCP_ENABLED, MCP_OAUTH_ENABLED, PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, get_api_headers
from plainText import escape_markdown, bullet_list
from helpLinks import help_button, title_with_help
from pluginActions import action_buttons
from session import NOTICE_KEY, clear_user_context, sign_out
# Shared library modules only - never import a page module (projectSurvey.py,
# survey.py, ...) from here: that re-runs the page's top-level Streamlit code on
# every page and makes any error in it break the whole app's sidebar.
from projectState import select_project
from ideaStars import EDIT_IN_PROGRESS, idea_edit_in_progress, open_idea
from surveyPages import get_business_survey_pages
from myAppsClient import app_badge, invalidate_sidebar_apps, open_app, sidebar_apps

# Set page config at the module level (before any other streamlit commands)
st.set_page_config(
    page_title="App Aftercare",
    page_icon=LOGO_PATH,
    layout="wide",
    initial_sidebar_state="expanded"
)

# Hide the entire native nav (Home / Business Survey / Campaign Projects / Settings links).
# The pages must stay registered in st.navigation() for the custom sidebar sections below
# (render_home_nav / render_business_survey_nav / render_campaign_projects_nav / etc.) to
# keep using st.switch_page(), so this only visually hides them - no navigation logic changes.
st.markdown("""
<style>
    [data-testid="stSidebarNavItems"] { display: none; }
    [data-testid="stSidebarNavSeparator"] { display: none; }
    /* The sidebar's group headings (render_section_separator): larger than the bold
       section labels under them, so the groups stand out. */
    [class*="st-key-nav_section_"] p { font-size: 1.2rem; font-weight: 700; }
</style>
""", unsafe_allow_html=True)

# Initialize session state for authentication
def init_auth_session():
    if 'authenticated' not in st.session_state:
        st.session_state.authenticated = False
    if 'user_id' not in st.session_state:
        st.session_state.user_id = None
    if 'username' not in st.session_state:
        st.session_state.username = None
    if 'jwt_token' not in st.session_state:
        st.session_state.jwt_token = None

GENERIC_TRY_LATER = "Please try again later."
TOO_MANY_ATTEMPTS = "Too many attempts. Please wait a while and try again."


def _hold_lines(holds):
    """The non-empty messages from a list of holds, in order."""
    return [h.get("message", "") for h in holds or [] if str(h.get("message", "")).strip()]


def register_user(username, email, password):
    """Register a new user.

    Returns a dict the form can display without parsing strings:
    {success, message, user_id, reasons: [str], holds: [{name, message}], ref}.
    `reasons` and hold messages can come from plugins, so they are untrusted text and
    are only ever shown through plainText.escape_markdown (show_registration_result).
    """
    try:
        payload = {
            "username": username,
            "email": email,
            "password": password,
        }

        response = requests.post(f"{AFTERCARE_API_URL}/api/register-user",
                                json=payload,
                                timeout=10)

        if response.status_code == 200:
            result = response.json()
            return {
                "success": bool(result.get("success")),
                "message": result.get("message") or "Registration failed",
                "user_id": result.get("user_id"),
                "reasons": result.get("reasons") or [],
                "holds": result.get("holds") or [],
            }
        if response.status_code == 429:
            return {"success": False, "message": TOO_MANY_ATTEMPTS}
        # A refusal is a problem+json (F-17): 422 or 409 with the reasons to show, 503
        # when registration is unavailable, 500 with a log reference. Only those fields
        # are shown, never the body itself: a proxy error page isn't for a person
        # signing up.
        detail = {}
        try:
            body = response.json()
            if isinstance(body, dict) and isinstance(body.get("detail"), dict):
                detail = body["detail"]
        except ValueError:
            pass
        if response.status_code in (409, 422, 503) and (detail.get("reasons") or detail.get("message")):
            return {"success": False,
                    "message": detail.get("message") or "Registration was not completed",
                    "reasons": [r for r in detail.get("reasons") or [] if isinstance(r, str)]}
        return {"success": False, "message": f"Registration failed. {GENERIC_TRY_LATER}",
                "ref": detail.get("reference")}
    except requests.exceptions.ConnectionError:
        return {"success": False, "message": f"Could not connect to server at {AFTERCARE_API_URL}"}
    except Exception as e:
        print(f"[ERROR] Registration request failed: {e!r}")
        return {"success": False, "message": f"Registration failed. {GENERIC_TRY_LATER}"}

def login_user(username, password):
    """Login user.

    Returns {success, message, user_id, jwt_token, holds}. `holds` is non-empty only
    when the password was right but the account is held. No token is minted then.
    """
    try:
        from jwt_utils import create_jwt_token

        payload = {
            "username": username,
            "password": password
        }

        response = requests.post(f"{AFTERCARE_API_URL}/api/login-user",
                                json=payload,
                                timeout=10)

        if response.status_code == 200:
            result = response.json()
            if result.get("authenticated"):
                user_id = result.get("user_id")
                jwt_token = create_jwt_token(user_id)
                return {
                    "success": True,
                    "message": "Login successful!",
                    "user_id": user_id,
                    "jwt_token": jwt_token
                }
            if result.get("holds"):
                return {
                    "success": False,
                    "message": result.get("message") or "Your account isn't ready yet",
                    "holds": result["holds"],
                    # Proof of the correct password for "Send the link again". Kept in
                    # session state only, never rendered (CORE-14).
                    "hold_session": result.get("hold_session"),
                }
            if result.get("success") is False:
                ref = result.get("error")
                suffix = f" (ref: {ref})" if ref else ""
                return {"success": False, "message": f"Login failed. {GENERIC_TRY_LATER}{suffix}"}
            return {"success": False, "message": "Invalid username or password"}
        if response.status_code == 429:
            return {"success": False, "message": TOO_MANY_ATTEMPTS}
        return {"success": False, "message": f"Login failed. {GENERIC_TRY_LATER}"}
    except requests.exceptions.ConnectionError:
        return {"success": False, "message": f"Could not connect to server at {AFTERCARE_API_URL}"}
    except Exception as e:
        print(f"[ERROR] Login request failed: {e!r}")
        return {"success": False, "message": f"Login failed. {GENERIC_TRY_LATER}"}

def show_login_form():
    """Display login form"""
    st.subheader("🔐 Login")

    with st.form("login_form"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submit_login = st.form_submit_button("Login", type="primary", use_container_width=True)

        if submit_login:
            if username and password:
                result = login_user(username, password)
                st.session_state.pop("_held_login", None)
                if result["success"]:
                    # Clear context if different user is signing in
                    previous_user_id = st.session_state.get('user_id')
                    new_user_id = result["user_id"]
                    if previous_user_id and previous_user_id != new_user_id:
                        clear_user_context()

                    st.session_state.authenticated = True
                    st.session_state.user_id = new_user_id
                    st.session_state.jwt_token = result["jwt_token"]
                    st.session_state.username = username
                    # Read with the new session's token; home_page() acts on it once
                    # (apply_start_page, CORE-47).
                    st.session_state["_start_page_pending"] = fetch_start_page()
                    st.success(result["message"])
                    st.rerun()
                elif result.get("holds"):
                    # Right password, account held: say what is outstanding rather
                    # than "invalid password", which would send them to reset it.
                    # Rendered after the form (show_held_login), because the resend
                    # buttons can't live inside a form and must survive a rerun.
                    st.session_state["_held_login"] = {
                        "message": result["message"],
                        "holds": result["holds"],
                        "hold_session": result.get("hold_session"),
                    }
                else:
                    st.error(result["message"])
            else:
                st.error("Please enter both username and password")

    show_held_login()


def resend_hold_link(hold_session, hold):
    """Ask BackEnd to mint a fresh link for `hold` and have its plugin email it."""
    try:
        response = requests.post(f"{AFTERCARE_API_URL}/api/holds/resend-link",
                                 json={"hold_session": hold_session, "hold": hold}, timeout=10)
        if response.status_code == 200:
            result = response.json()
            return {"success": bool(result.get("success")), "message": result.get("message") or ""}
        if response.status_code == 429:
            return {"success": False, "message": TOO_MANY_ATTEMPTS}
    except requests.exceptions.ConnectionError:
        return {"success": False, "message": f"Could not connect to server at {AFTERCARE_API_URL}"}
    except Exception as e:
        print(f"[ERROR] Resend request failed: {e!r}")
    return {"success": False, "message": f"Something went wrong. {GENERIC_TRY_LATER}"}


def show_held_login():
    """A held account's login result: what's outstanding, and resend buttons where offered."""
    held = st.session_state.get("_held_login")
    if not held:
        return
    lines = _hold_lines(held["holds"])
    body = escape_markdown(held["message"])
    if lines:
        body += "\n\n" + bullet_list(lines)
    st.info(body)

    if not held.get("hold_session"):
        return
    for hold in held["holds"]:
        if not hold.get("resendable"):
            continue
        # Hold names are ^[a-z0-9_]+$ (plugins.yaml), so safe as a widget key.
        if st.button("Send the link again", key=f"resend_{hold['name']}"):
            result = resend_hold_link(held["hold_session"], hold["name"])
            if result["success"]:
                st.success(escape_markdown(result["message"]))
            else:
                st.warning(escape_markdown(result["message"]))

def show_registration_result(result):
    """Render what register_user() returned. All plugin-sourced text is escaped."""
    if result["success"]:
        lines = _hold_lines(result.get("holds"))
        if result.get("holds"):
            # Logging in will not work until the holds are cleared, so this must not
            # say "please login".
            st.success("Account created")
            if lines:
                st.info(bullet_list(lines))
            else:
                st.info("Your account isn't ready to use yet.")
        else:
            st.success(escape_markdown(result["message"]))
            st.info("Please login with your new credentials")
        return

    if result.get("reasons"):
        st.error(escape_markdown(result["message"]) + "\n\n" + bullet_list(result["reasons"]))
    elif result.get("ref"):
        st.error(f"Registration failed. {GENERIC_TRY_LATER} (ref: {escape_markdown(result['ref'])})")
    else:
        st.error(escape_markdown(result["message"]))

def show_registration_form():
    """Display registration form.

    The backend's answer is shown after a rerun rather than inline, because the
    password fields have to be emptied once a registration has been submitted, and a
    widget's value can only be changed before it is drawn. Everything else the person
    typed stays, so a rejected sign-up only needs the passwords re-entered.
    """
    st.subheader("📝 Register")

    if st.session_state.pop("_registration_clear_passwords", False):
        st.session_state["registration_password"] = ""
        st.session_state["registration_confirm_password"] = ""

    with st.form("registration_form"):
        username = st.text_input("Username", key="registration_username")
        email = st.text_input("Email", key="registration_email")
        password = st.text_input("Password", type="password", key="registration_password")
        st.caption(
            f"Use {PASSWORD_MIN_LENGTH}–{PASSWORD_MAX_LENGTH} characters. "
            "A longer passphrase you don't use anywhere else is best."
        )
        confirm_password = st.text_input("Confirm Password", type="password",
                                         key="registration_confirm_password")
        submit_register = st.form_submit_button("Register", type="secondary", use_container_width=True)

        if submit_register:
            if username and email and password and confirm_password:
                if password == confirm_password:
                    st.session_state["_registration_result"] = register_user(username, email, password)
                    st.session_state["_registration_clear_passwords"] = True
                    st.rerun()
                else:
                    st.error("Passwords do not match")
            else:
                st.error("Please fill in all fields")

    result = st.session_state.pop("_registration_result", None)
    if result:
        show_registration_result(result)

REDEEM_INVALID = "This link is invalid or has expired."


def redeem_hold_link(token):
    """Ask BackEnd to redeem a hold link. Returns {success, message, remaining: [str]}."""
    try:
        response = requests.post(f"{AFTERCARE_API_URL}/api/holds/redeem",
                                 json={"token": token}, timeout=10)
        if response.status_code == 200:
            result = response.json()
            return {
                "success": bool(result.get("success")),
                "message": result.get("message") or REDEEM_INVALID,
                "remaining": _hold_lines(result.get("remaining_holds")),
                # BackEnd answered, and said no: unknown, used or expired. Worth the
                # "already used?" hint, unlike a connection or server problem.
                "link_refused": not result.get("success"),
            }
        if response.status_code == 429:
            return {"success": False, "message": TOO_MANY_ATTEMPTS, "remaining": []}
    except requests.exceptions.ConnectionError:
        return {"success": False, "message": f"Could not connect to server at {AFTERCARE_API_URL}", "remaining": []}
    except Exception as e:
        print(f"[ERROR] Redeem request failed: {e!r}")
    return {"success": False, "message": f"Something went wrong. {GENERIC_TRY_LATER}", "remaining": []}


def consume_redeem_link():
    """Pick up /?redeem=<token> (an emailed verification link, say), without using it.

    The token is removed from the address bar straight away, so a refresh, a bookmark
    or a screenshot cannot reuse it, and kept server-side in session state until the
    person presses Continue (show_auth_notices). It is not redeemed on page load: some
    mail security products open links in a sandboxed browser that runs JavaScript, and
    would otherwise use up a single-use link before the person ever clicks it.
    Scanners don't press buttons. Redeeming never logs anyone in.
    """
    token = st.query_params.get("redeem")
    if token is None:
        return
    del st.query_params["redeem"]
    if token:
        st.session_state["_redeem_token"] = token
        st.session_state.pop("_redeem_result", None)


ASSISTANT_SCOPE_WORDS = {
    "read": "see your surveys, campaigns, ideas, drafts and voices",
    "write": "save survey answers, ideas, drafts and voices",
    "generate": "generate story ideas, post ideas, drafts and voice analysis (uses your AI credit)",
}


def _response_detail(response) -> str:
    """The BackEnd's own message from an error response, or "" if there isn't one."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        return ""
    return detail if isinstance(detail, str) else ""


def consume_authorize_link():
    """Pick up /?authorize=<request_id>: an AI assistant asking to connect (CORE-43).

    Like a redeem link, it is taken out of the address bar at once and kept in session
    state, and nothing happens until the person, logged in, presses Allow or Deny.
    """
    if not MCP_OAUTH_ENABLED:
        return
    request_id = st.query_params.get("authorize")
    if request_id is None:
        return
    del st.query_params["authorize"]
    if request_id:
        st.session_state["_authorize_request"] = request_id
        st.session_state.pop("_authorize_redirect", None)


def render_assistant_consent():
    """The consent screen for a pending assistant sign-in. True if it took the page.

    Shows who is asking and where it will return, so a request the person didn't start
    can be recognised and refused. Allow and Deny are server-side calls to BackEnd with
    this session's token; the browser is then sent back by a link, not automatically.
    """
    redirect = st.session_state.get("_authorize_redirect")
    if redirect:
        st.success(redirect["message"])
        st.link_button(f"Return to {redirect['client']}", redirect["url"], type="primary")
        if st.button("Done", key="authorize_done"):
            st.session_state.pop("_authorize_redirect", None)
            st.rerun()
        return True

    request_id = st.session_state.get("_authorize_request")
    if not request_id:
        return False
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/oauth/requests/{request_id}",
                           headers=get_api_headers(), timeout=10)
    except requests.exceptions.RequestException:
        st.error("Couldn't load the sign-in request. Reload the page to try again.")
        return True
    if response.status_code != 200:
        st.session_state.pop("_authorize_request", None)
        if response.status_code == 403:
            # A registered assistant that another App Aftercare account already connected (CORE-45).
            st.warning(_response_detail(response) or "This assistant can't connect to this account.")
        else:
            st.warning("This sign-in request has expired or was already used. Start again from your assistant.")
        return False

    info = response.json()
    client = info.get("client_name") or "An assistant"
    st.title("🔌 Connect an AI assistant")
    st.markdown(f"**{escape_markdown(client)}** wants to use your App Aftercare account.")
    st.caption(f"It will return to: {escape_markdown(info.get('redirect_host') or '')}")
    # Say which account is being handed over: the assistant gets this one and no other.
    st.info(f"Signed in as **{escape_markdown(st.session_state.get('username') or '')}**. "
            "The assistant will see and change only this account.")
    st.markdown("It will be able to:\n\n" + bullet_list(
        [ASSISTANT_SCOPE_WORDS[s] for s in info.get("scopes", []) if s in ASSISTANT_SCOPE_WORDS]))
    st.warning("Only allow this if you just started connecting an assistant. Nothing is ever posted for you.")
    allow_col, deny_col = st.columns(2)
    decision = None
    with allow_col:
        if st.button("Allow", key="authorize_allow", type="primary", use_container_width=True):
            decision = True
    with deny_col:
        if st.button("Deny", key="authorize_deny", use_container_width=True):
            decision = False
    if decision is not None:
        try:
            result = api_post(f"{AFTERCARE_API_URL}/api/v2/oauth/approve",
                              json={"request_id": request_id, "allow": decision},
                              headers=get_api_headers(), timeout=10)
        except requests.exceptions.RequestException:
            st.error("Couldn't reach the server. Try again.")
            return True
        st.session_state.pop("_authorize_request", None)
        if result.status_code == 200:
            st.session_state["_authorize_redirect"] = {
                "url": result.json()["redirect_url"],
                "client": client,
                "message": (f"{client} is connected. You can revoke it any time on Connect an AI assistant."
                            if decision else f"You refused {client}. Nothing was shared."),
            }
        elif result.status_code == 403:
            st.warning(_response_detail(result) or "This assistant can't connect to this account.")
            return True
        else:
            st.warning("This sign-in request has expired or was already used. Start again from your assistant.")
        st.rerun()
    return True


def show_auth_notices():
    """One-off messages above the login form: a redeemed link, or a forced sign-out."""
    notice = st.session_state.pop(NOTICE_KEY, None)
    if notice:
        st.warning(notice)

    if st.session_state.get("_authorize_request"):
        st.info("An AI assistant is asking to connect to your App Aftercare account. Log in to review the request.")

    if st.session_state.get("_redeem_token"):
        st.info("You opened a link from an email.")
        help_button("links-in-emails")
        if st.button("Continue", key="redeem_continue", type="primary"):
            token = st.session_state.pop("_redeem_token")
            st.session_state["_redeem_result"] = redeem_hold_link(token)
            st.rerun()
        return

    result = st.session_state.pop("_redeem_result", None)
    if not result:
        return
    help_button("links-in-emails")
    if not result["success"]:
        message = escape_markdown(result["message"])
        if result.get("link_refused"):
            message += "\n\nIf you've already used this link, try logging in."
        st.error(message)
    elif result["remaining"]:
        # Hold messages come from plugins: escaped like every other plugin text.
        st.info(escape_markdown(result["message"]) + "\n\n" + bullet_list(result["remaining"]))
    else:
        st.success(escape_markdown(result["message"]))


def fetch_start_page():
    """The screen this user chose to land on after logging in (CORE-47): "home" or
    "hot_list". Any failure means Home: login must never fail over this (§4.7)."""
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/account/start-page", headers=get_api_headers(), timeout=5)
        if response.status_code == 200:
            return response.json().get("start_page", "home")
        print(f"[WARN] Reading the start page answered {response.status_code}; opening Home")
    except requests.exceptions.RequestException as e:
        print(f"[WARN] Reading the start page failed ({e!r}); opening Home")
    return "home"


def apply_start_page():
    """Once per login: open the Hot List if that's the user's start page (CORE-47).

    The flag is set by the login form and popped here, so it acts once; afterwards
    🏠 Home opens Home. A screen that is waiting for the person - an assistant asking to
    connect, an emailed link - always wins, so the flag is dropped instead. The value
    is a fixed token mapped to a page registered here, never a path from the server.
    """
    pending = st.session_state.pop("_start_page_pending", None)
    if not pending or not st.session_state.get("authenticated"):
        return
    if any(st.session_state.get(k) for k in ("_authorize_request", "_authorize_redirect", "_redeem_token")):
        return
    if pending == "hot_list":
        st.switch_page("aftercare-lib/hotList.py")


# Define page functions
def home_page():
    """Home page with overview"""
    init_auth_session()
    consume_redeem_link()
    consume_authorize_link()
    # A pending assistant sign-in takes the page once the person is logged in (CORE-43).
    if st.session_state.get("authenticated") and render_assistant_consent():
        st.session_state.pop("_start_page_pending", None)
        return
    apply_start_page()

    col_logo, col_title, col_badge = st.columns([0.5, 3, 2])
    with col_logo:
        st.image(LOGO_PATH, width=60)
    with col_title:
        st.title("App Aftercare")
    with col_badge:
        st.markdown("""
        <style>
          .header-badge {
            display: inline-flex;
            align-items: center;
            gap: 8px;
            background: #1a1712;
            border: 1px solid rgba(245, 237, 224, 0.08);
            padding: 6px 14px;
            margin-top: 42px;
            float: right;
          }
          .header-badge .dot {
            width: 6px;
            height: 6px;
            background: #ff4500;
            border-radius: 50%;
          }
          .header-badge span {
            font-family: 'DM Mono', monospace;
            font-size: 0.7rem;
            color: #8a8070;
            letter-spacing: 0.1em;
            text-transform: uppercase;
          }
        </style>
        <div class="header-badge">
          <span class="dot"></span>
          <span>Aftercare for vibecoders</span>
        </div>
        """, unsafe_allow_html=True)
        if st.session_state.authenticated:
            _, logout_col = st.columns([3, 1])
            with logout_col:
                if st.button("🚪 Logout", type="secondary", use_container_width=True):
                    sign_out()
                    st.success("Logged out successfully!")
                    st.rerun()
    
    if not st.session_state.authenticated:
        hero_col, auth_col = st.columns([0.63, 0.37], gap="large")

        with hero_col:
            # Hero + benefits, wrapped in one self-contained dark panel so the
            # branded palette (cream/orange/muted) has guaranteed contrast
            # regardless of Streamlit's actual page background - same
            # technique render_stage_overview()'s .stage-chrome cards use.
            st.markdown("""
            <style>
              /* No Playfair here: the hero headline is DM Sans like everything else in
                 this panel. DM Sans is requested at 900 and in italic because the
                 headline uses both (the emphasised "voice." is an italic 900) - without
                 those faces the browser synthesises them, which looks smeared at 4rem. */
              @import url('https://fonts.googleapis.com/css2?family=DM+Mono:wght@300;400;500&family=DM+Sans:ital,wght@0,300;0,400;0,500;0,700;0,900;1,400;1,900&display=swap');

              :root {
                --bg: #0f0d0a;
                --surface: #1a1712;
                --orange: #ff4500;
                --cream: #fffdf8;  /* warm near-white - headlines and labels */
                /* Secondary text. The old #8a8070 sat at ~5:1 on --bg - technically AA,
                   but hard going at 0.7-0.9rem. This is ~8.6:1 and still reads as a step
                   below --text. */
                --muted: #b8ab98;
                --text: #e8ddd0;
                --border: rgba(245, 237, 224, 0.08);
              }

              .hero-panel {
                --hero-inset: 1.1rem;
                background: var(--bg);
                border: 1px solid var(--border);
                border-radius: 18px;
                padding: 40px 44px;
                display: flex;
                flex-direction: column;
                justify-content: center;
                /* Baseline for anything inside that inherits its colour: without this
                   it inherits Streamlit's dark page text, which is invisible here. */
                color: var(--text);
              }

              /* Everything in the panel is inset except the headline, which stays flush
                 left as the anchor the rest hangs off. One shared length, not 2ch: ch
                 resolves against each element's OWN font, so the 0.7rem DM Mono eyebrow
                 came out indented about half as far as the 1.05rem subhead above it and
                 the left edge read as ragged. 1.1rem is two characters at the subhead's
                 size, applied identically to every child. Kept as margin-left (a
                 longhand) so the per-element margin-bottom rules below still apply. */
              .hero-panel > *:not(.hero-title) {
                margin-left: var(--hero-inset);
              }

              /* Two-part selectors deliberately: Streamlit colours headings inside a
                 markdown container with "<emotion-class> h1" (specificity 0,1,1), which
                 outranks a bare .hero-title (0,1,0) and left the title rendering in the
                 dark page colour. Same reason .stage-chrome h3 below is scoped. */
              .hero-panel .hero-title {
                font-family: 'DM Sans', sans-serif;
                font-size: clamp(2.08rem, 3.2vw, 3.36rem);  /* 20% down from 2.6/4/4.2 */
                font-weight: 900;
                line-height: 1.05;
                color: var(--cream);
                letter-spacing: -0.03em;
                margin-bottom: 24px;
              }
              .hero-panel .hero-title em {
                font-style: italic;
                color: var(--orange);
              }

              .hero-sub {
                font-family: 'DM Sans', sans-serif;
                font-size: 1.05rem;
                line-height: 1.7;
                /* Body copy, not a label: --text, with --muted left to the small
                   uppercase eyebrows and descriptions below. */
                color: var(--text);
                max-width: 480px;
                margin-bottom: 30px;
              }

              .hero-benefits-eyebrow {
                font-family: 'DM Mono', monospace;
                font-size: 0.7rem;
                color: var(--muted);
                letter-spacing: 0.1em;
                text-transform: uppercase;
                margin-bottom: 14px;
              }

              .hero-benefits {
                display: flex;
                flex-direction: column;
                gap: 16px;
              }
              .benefit-row {
                display: flex;
                align-items: flex-start;
                gap: 12px;
              }
              .benefit-icon {
                font-size: 1.15rem;
                line-height: 1.5;
                flex-shrink: 0;
                width: 1.4em;
              }
              .benefit-copy {
                display: flex;
                flex-direction: column;
              }
              .benefit-title {
                font-family: 'DM Sans', sans-serif;
                font-weight: 700;
                font-size: 0.95rem;
                color: var(--cream);
                margin-bottom: 2px;
              }
              .benefit-desc {
                font-family: 'DM Sans', sans-serif;
                font-weight: 400;
                font-size: 0.88rem;
                line-height: 1.5;
                color: var(--muted);
                max-width: 460px;
              }
            </style>

            <div class="hero-panel">
              <h1 class="hero-title">Your app deserves a life after <em>launch.</em></h1>
              <p class="hero-sub">You vibecoded something real. App Aftercare looks after what comes next — keeping it secure and getting it in front of the people it was built for — so you can get back to building.</p>

              <div class="hero-benefits-eyebrow">What it looks after</div>
              <div class="hero-benefits">
                <div class="benefit-row">
                  <span class="benefit-icon">🛡️</span>
                  <div class="benefit-copy">
                    <span class="benefit-title">Lock it down before someone else finds the door</span>
                    <span class="benefit-desc">Run security checks on your app's code and its running site, on a schedule. Results come in plain English, ready to paste into your AI agent to fix.</span>
                  </div>
                </div>
                <div class="benefit-row">
                  <span class="benefit-icon">📣</span>
                  <div class="benefit-copy">
                    <span class="benefit-title">Get your app in front of its people</span>
                    <span class="benefit-desc">Tell App Aftercare about your app and your expertise, and get a series of post ideas for the channels you already use — without becoming a full-time marketer.</span>
                  </div>
                </div>
                <div class="benefit-row">
                  <span class="benefit-icon">🎙️</span>
                  <div class="benefit-copy">
                    <span class="benefit-title">Drafts that sound like you</span>
                    <span class="benefit-desc">Save how you write, and every draft carries it — not a generic AI tone.</span>
                  </div>
                </div>
                <div class="benefit-row">
                  <span class="benefit-icon">✋</span>
                  <div class="benefit-copy">
                    <span class="benefit-title">Nothing is posted for you</span>
                    <span class="benefit-desc">You're the final review at every step. App Aftercare stops at a finished draft.</span>
                  </div>
                </div>
              </div>

              <div class="hero-benefits-eyebrow" style="margin-top: 26px;">Coming next</div>
              <p class="benefit-desc">Slop control for AI-written code, and token cost tracking, so you can see where your AI spend goes.</p>
            </div>
            """, unsafe_allow_html=True)

        with auth_col:
            # Deliberately no custom HTML panel here: st.tabs/st.form can't be
            # wrapped by a single markdown-injected <div> spanning multiple
            # st.* calls (same DOM constraint as render_stage_overview()'s
            # button styling), and this column sits on Streamlit's real page
            # background, so no custom --muted/--cream colors are used here -
            # avoids the same contrast trap the hero panel exists to avoid.
            # st.caption uses Streamlit's own themed muted-text style instead.
            with title_with_help("getting-started"):
                st.markdown(
                    '<p style="font-family: \'DM Sans\', sans-serif; font-size: 1.15rem; '
                    'font-weight: 700; margin-bottom: 0.75rem;">Keep building. We\'ll look after '
                    'the rest — log in or create a free account below.</p>',
                    unsafe_allow_html=True,
                )

            show_auth_notices()

            tab1, tab2 = st.tabs(["🔐 Login", "📝 Register"])

            with tab1:
                show_login_form()

            with tab2:
                show_registration_form()
            
    else:
        # User is authenticated, show main content
        with title_with_help("home"):
            st.header(f"Welcome back, {st.session_state.username}!")

        render_stage_overview()




# Static "how this tool works" cards for the authenticated home page.
# Deliberately static: no dynamic progress/completion data and no extra API
# calls on page load - just guidance + a way to jump to each stage.
HOME_STAGES = [
    {
        "index": "STAGE 1",
        "icon": "🎤",
        "title": "Find Your Voice",
        "pill": "Optional",
        "pill_accent": False,
        "description": "Paste some of your own writing, or describe how you write, and save it as a reusable voice profile. Pick it on a project so drafts sound like you.",
        "cta": "🎤 Manage Voices",
        "target": "aftercare-lib/findYourVoice.py",
        "locked_note": None,
    },
    {
        "index": "STAGE 2",
        "icon": "📝",
        "title": "Business Survey",
        "pill": "Recommended start",
        "pill_accent": True,
        "description": "Tell App Aftercare about your business and expertise. You'll get back AI-generated story ideas to build on.",
        "cta": "📝 Start Business Survey",
        "target": "aftercare-lib/survey.py",
        "locked_note": None,
    },
    {
        "index": "STAGE 3",
        "icon": "🎯",
        "title": "Campaign Projects",
        "pill": None,
        "pill_accent": False,
        "description": "Turn a story idea into a project, sharpen your angle, and brainstorm specific post ideas for review.",
        "cta": "🎯 Open Campaign Projects",
        "target": "aftercare-lib/projectSurvey.py",
        "locked_note": None,
    },
    {
        "index": "STAGE 4",
        "icon": "✍️",
        "title": "Content Editor",
        "pill": "Unlocks later",
        "pill_accent": False,
        "description": "Draft with a prompt library and multiple LLMs side-by-side, then review and copy it to your channel.",
        "cta": None,
        "target": None,
        "locked_note": "🔒 Opens from inside a Campaign Project once you've generated content for an idea.",
    },
]


def render_stage_overview():
    """Static stage-by-stage guidance cards, shown on the authenticated home page.

    Reuses the dark hero's design language (see the unauthenticated branch of
    home_page() above), but redeclares the :root tokens and font @import
    here rather than relying on the hero's - that block and this one sit in
    mutually exclusive if/else branches, so only one of them ever renders per
    page load.
    """
    st.markdown("""
    <style>
      /* Matches the hero's import above, for the same reasons: no Playfair, and DM Sans
         at 900 plus italic because .stages-title uses an italic 900 for its emphasis. */
      @import url('https://fonts.googleapis.com/css2?family=DM+Mono:wght@300;400;500&family=DM+Sans:ital,wght@0,300;0,400;0,500;0,700;0,900;1,400;1,900&display=swap');

      :root {
        --bg: #0f0d0a;
        --surface: #1a1712;
        --orange: #ff4500;
        --cream: #fffdf8;  /* warm near-white - keep in step with the hero's :root above */
        --muted: #b8ab98;  /* as above: brightened for legibility at small sizes */
        --text: #e8ddd0;
        --border: rgba(245, 237, 224, 0.08);
      }

      .stages-eyebrow {
        font-family: 'DM Mono', monospace;
        font-size: 0.7rem;
        color: var(--muted);
        letter-spacing: 0.1em;
        text-transform: uppercase;
      }
      .stages-title {
        font-family: 'DM Sans', sans-serif;
        font-size: clamp(1.8rem, 3vw, 2.4rem);
        font-weight: 900;
        color: var(--cream);
        letter-spacing: -0.02em;
        margin: 6px 0 10px;
      }
      .stages-title em {
        font-style: italic;
        color: var(--orange);
      }
      .stages-sub {
        font-family: 'DM Sans', sans-serif;
        font-size: 1rem;
        line-height: 1.6;
        color: var(--text);  /* body copy, same call as .hero-sub */
        max-width: 640px;
        margin-bottom: 8px;
      }

      .stage-chrome {
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: 14px;
        padding: 20px 18px;
        min-height: 200px;
        display: flex;
        flex-direction: column;
        margin-bottom: 10px;
      }
      .stage-chrome-top {
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin-bottom: 10px;
      }
      .stage-chrome-icon { font-size: 1.6rem; }
      .stage-chrome-index {
        font-family: 'DM Sans', sans-serif;
        font-size: 0.7rem;
        color: var(--orange);
        letter-spacing: 0.1em;
      }
      .stage-chrome h3 {
        font-family: 'DM Sans', sans-serif;
        font-weight: 700;
        font-size: 1.15rem;
        color: var(--cream);
        margin: 0 0 8px;
      }
      .stage-pill {
        display: inline-block;
        align-self: flex-start;
        font-family: 'DM Sans', sans-serif;
        font-size: 0.62rem;
        letter-spacing: 0.08em;
        text-transform: uppercase;
        padding: 3px 9px;
        border-radius: 20px;
        border: 1px solid var(--border);
        color: var(--muted);
        margin-bottom: 10px;
      }
      .stage-pill.accent {
        color: var(--orange);
        border-color: rgba(255, 69, 0, 0.4);
      }
      .stage-chrome p {
        font-family: 'DM Sans', sans-serif;
        font-size: 0.85rem;
        line-height: 1.5;
        /* No opacity dimming here: at 0.85rem it only cost contrast. Use a colour
           token when something needs to recede. */
        color: var(--text);
        margin: 0;
      }
      .stage-locked-note {
        font-family: 'DM Sans', sans-serif;
        font-size: 0.78rem;
        line-height: 1.4;
        color: var(--muted);
        text-align: center;
        border: 1px dashed var(--border);
        border-radius: 10px;
        padding: 10px 12px;
      }

      /* Real st.button widgets (key="stage_cta_0".."stage_cta_2") styled to
         look like each card's CTA, via Streamlit's own st-key-<key> wrapper
         class. Not using [data-testid="stButton"]: verified against the
         installed Streamlit 1.49.1 frontend bundle that testid no longer
         exists in this version. */
      div[class*="st-key-stage_cta_"] button {
        width: 100%;
        border-radius: 10px;
        border: 1px solid var(--border);
        background: var(--bg);
        color: var(--cream);
        font-family: 'DM Sans', sans-serif;
      }
      div[class*="st-key-stage_cta_"] button:hover {
        border-color: var(--orange);
        color: var(--orange);
      }
    </style>

    <div class="stages-eyebrow">Your workflow</div>
    <div class="stages-title">Four stages to your next <em>post</em>.</div>
    <p class="stages-sub">
      The content tools turn what you know into posts that sound like you.
      Stage 1 is optional — most people start with the Business Survey.
    </p>
    """, unsafe_allow_html=True)

    cols = st.columns(4, gap="medium")
    for i, (col, stage) in enumerate(zip(cols, HOME_STAGES)):
        with col:
            pill_html = ""
            if stage["pill"]:
                variant = "stage-pill accent" if stage["pill_accent"] else "stage-pill"
                pill_html = f'<span class="{variant}">{stage["pill"]}</span>'

            st.markdown(f"""
            <div class="stage-chrome">
              <div class="stage-chrome-top">
                <span class="stage-chrome-icon">{stage['icon']}</span>
                <span class="stage-chrome-index">{stage['index']}</span>
              </div>
              <h3>{stage['title']}</h3>
              {pill_html}
              <p>{stage['description']}</p>
            </div>
            """, unsafe_allow_html=True)

            if stage["target"]:
                if st.button(stage["cta"], key=f"stage_cta_{i}", use_container_width=True):
                    st.switch_page(stage["target"])
            else:
                st.markdown(
                    f'<div class="stage-locked-note">{stage["locked_note"]}</div>',
                    unsafe_allow_html=True,
                )


def _fetch_sidebar_projects():
    """Fetch the project list for the sidebar nav."""
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/projects", headers=get_api_headers(), timeout=10)
        if response.status_code == 200:
            return response.json().get("items", [])
        st.error(f"Failed to fetch projects ({response.status_code}): {response.text}")
    except requests.exceptions.RequestException as e:
        st.error(f"Error fetching projects: {str(e)}")
    return []


def _fetch_sidebar_project_ideas(project_id):
    """Fetch a single project's ideas for the sidebar nav."""
    try:
        response = api_get(
            f"{AFTERCARE_API_URL}/api/v2/projects/{quote(project_id, safe='')}/ideas",
            headers=get_api_headers(),
            timeout=10
        )
        if response.status_code == 200:
            return response.json().get("items", [])
        st.error(f"Failed to fetch project ideas ({response.status_code}): {response.text}")
    except requests.exceptions.RequestException as e:
        st.error(f"Error fetching project ideas: {str(e)}")
    return []


def render_home_nav(pg, home_page):
    """Global sidebar: Home button, first in the sidebar, above 🔥 Hot List."""
    with st.sidebar:
        on_home_page = (pg.url_path == home_page.url_path)
        if st.button("🏠 Home", key="nav_home", use_container_width=True):
            if on_home_page:
                st.rerun()
            else:
                st.switch_page(home_page)


def render_business_survey_nav(pg, business_survey_page):
    """Global sidebar: expandable list of Business Survey pages.

    Works from any page - clicking a page jumps to that step of the
    Business Survey, switching pages unless already there.
    """
    with st.sidebar:
        header_col, toggle_col = st.columns([4, 1])
        with header_col:
            st.markdown("**📝 Business Survey**")
        with toggle_col:
            is_expanded = st.session_state.get("nav_business_survey_expanded", False)
            if st.button("▼" if is_expanded else "▶", key="nav_toggle_business_survey", help="Show pages", use_container_width=True):
                st.session_state.nav_business_survey_expanded = not is_expanded
                st.rerun()

        if st.session_state.get("nav_business_survey_expanded", False):
            on_survey_page = (pg.url_path == business_survey_page.url_path)
            for i, page in enumerate(get_business_survey_pages()):
                # Same [1, 5] column split as the project button's name_col, so the
                # width matches exactly.
                page_spacer_col, page_button_col = st.columns([1, 5])
                with page_button_col:
                    if st.button(page["title"], key=f"nav_business_page_{i}", use_container_width=True):
                        st.session_state.business_survey_current_page = i
                        if on_survey_page:
                            st.rerun()
                        else:
                            st.switch_page("aftercare-lib/survey.py")


_idea_edit_in_progress = idea_edit_in_progress


def _fetch_sidebar_working_items():
    """Fetch the starred ideas for the sidebar's Hot List section (CORE-44, CORE-46)."""
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/working-list", headers=get_api_headers(), timeout=10)
        if response.status_code == 200:
            return response.json().get("starred", [])
    except requests.exceptions.RequestException:
        pass
    # A side panel: if it can't load, leave it out rather than put an error in the sidebar.
    return []


def render_hot_list_nav(pg, hot_list_page, project_survey_page):
    """Global sidebar: 🔥 Hot List, with every starred idea under it (CORE-44, CORE-46).

    The heading is a button that opens the Hot List screen, and is always there. The
    starred ideas below it, as "idea · project", jump straight to that idea; with
    nothing starred there are none. Cached like the project list and dropped whenever a
    star changes (ideaStars.invalidate_sidebar_ideas).
    """
    if "sidebar_nav_working_items" not in st.session_state:
        st.session_state.sidebar_nav_working_items = _fetch_sidebar_working_items()
    starred = st.session_state.sidebar_nav_working_items

    with st.sidebar:
        on_hot_list = (pg.url_path == hot_list_page.url_path)
        if st.button("🔥 Hot List", key="nav_hot_list", help="Your starred and recent ideas",
                     use_container_width=True):
            if _idea_edit_in_progress():
                st.warning(EDIT_IN_PROGRESS)
            elif on_hot_list:
                st.rerun()
            else:
                st.switch_page(hot_list_page)

        on_project_page = (pg.url_path == project_survey_page.url_path)
        for item in starred:
            pid = item.get("project_id")
            idea_id = item.get("idea_id")
            label = f"⭐ {item.get('title', 'Untitled idea')} · {item.get('project_name', '')}"
            # Same [1, 5] indent as the Business Survey pages under their heading.
            _, button_col = st.columns([1, 5])
            with button_col:
                if st.button(escape_markdown(label), key=f"nav_working_{pid}_{idea_id}",
                             use_container_width=True):
                    open_idea(pid, item.get("project_name", pid), idea_id,
                              already_on_project_page=on_project_page)


def render_campaign_projects_nav(pg, project_survey_page):
    """Global sidebar: expandable list of Campaign Projects and their ideas.

    Works from any page - clicking a project/idea switches to the Campaign
    Projects page with that project's data loaded, unless already there.
    """
    with st.sidebar:
        on_project_page = (pg.url_path == project_survey_page.url_path)

        header_col, add_col, refresh_col = st.columns([3, 1, 1])
        with header_col:
            st.markdown("**📁 Campaign Projects**")
        with add_col:
            if st.button("➕", key="nav_add_project", help="Add a new project", use_container_width=True):
                st.session_state.show_create_project = True
                if on_project_page:
                    st.rerun()
                else:
                    st.switch_page("aftercare-lib/projectSurvey.py")
        with refresh_col:
            if st.button("🔄", key="nav_refresh_projects", help="Refresh project list", use_container_width=True):
                st.session_state.pop("sidebar_nav_projects", None)
                st.rerun()

        if "sidebar_nav_projects" not in st.session_state:
            st.session_state.sidebar_nav_projects = _fetch_sidebar_projects()

        expanded_id = st.session_state.get("nav_expanded_project")

        for project in st.session_state.sidebar_nav_projects:
            pid = project.get("id")
            pname = project.get("name", pid)
            is_expanded = (expanded_id == pid)
            already_here = on_project_page and st.session_state.get("selected_project") == pid

            toggle_col, name_col = st.columns([1, 5])
            with toggle_col:
                if st.button("▼" if is_expanded else "▶", key=f"nav_toggle_{pid}", help="Show ideas"):
                    if is_expanded:
                        st.session_state.nav_expanded_project = None
                    else:
                        st.session_state.nav_expanded_project = pid
                        # Force a fresh fetch next render (e.g. picks up manually-added ideas)
                        st.session_state.setdefault("sidebar_nav_ideas_cache", {}).pop(pid, None)
                    st.rerun()
            with name_col:
                if st.button(pname, key=f"nav_project_{pid}", use_container_width=True):
                    if _idea_edit_in_progress():
                        st.warning("⚠️ Please save or cancel your idea edits before navigating.")
                    else:
                        if st.session_state.get("selected_project") != pid:
                            select_project(pid, pname)
                        st.session_state.current_page = "campaign_insights"
                        st.session_state.pop("scroll_to_modal", None)
                        st.session_state["scroll_to_top"] = True
                        if st.session_state.get("nav_expanded_project") != pid:
                            st.session_state.nav_expanded_project = pid
                            # Force a fresh fetch next render (e.g. picks up manually-added ideas)
                            st.session_state.setdefault("sidebar_nav_ideas_cache", {}).pop(pid, None)
                        if already_here:
                            st.rerun()
                        else:
                            st.switch_page("aftercare-lib/projectSurvey.py")

            if is_expanded:
                ideas_cache = st.session_state.setdefault("sidebar_nav_ideas_cache", {})
                if pid not in ideas_cache:
                    ideas_cache[pid] = _fetch_sidebar_project_ideas(pid)
                ideas = ideas_cache[pid]

                if not ideas:
                    st.caption("No ideas yet")
                for idea in ideas:
                    idea_id = idea.get("id")
                    idea_title = idea.get("title", "Untitled idea")
                    # Idea button = 90% of the project button's width (name_col is 5/6 of the
                    # row), right-aligned: spacer:button ratio of 1:3 gives 4.5/6 = 0.9 * 5/6.
                    idea_spacer_col, idea_button_col = st.columns([1, 3])
                    with idea_button_col:
                        # ⭐ marks the ideas the user starred as "working on" (CORE-44).
                        idea_icon = "⭐" if idea.get("starred") else "💡"
                        if st.button(f"　{idea_icon} {idea_title}", key=f"nav_idea_{idea_id}", use_container_width=True):
                            if _idea_edit_in_progress():
                                st.warning("⚠️ Please save or cancel your idea edits before navigating.")
                            else:
                                if st.session_state.get("selected_project") != pid:
                                    select_project(pid, pname)
                                st.session_state.navigate_to_idea = idea_id
                                st.session_state.current_page = "campaign_insights"
                                if already_here:
                                    st.rerun()
                                else:
                                    st.switch_page("aftercare-lib/projectSurvey.py")


def render_my_apps_nav(pg, my_apps_page):
    """Global sidebar: 🧩 My Apps, under the App Management heading (CORE-61).

    One button per app (A–Z, with its worst open severity), opening that app's page
    (CORE-64). Drawn only while an app-scanner plugin is declared.
    """
    with st.sidebar:
        on_page = (pg.url_path == my_apps_page.url_path)
        state = sidebar_apps()

        header_col, add_col, refresh_col = st.columns([3, 1, 1])
        with header_col:
            st.markdown("**🧩 My Apps**")
        with add_col:
            if st.button("➕", key="nav_add_app", help="Add an app", use_container_width=True):
                if _idea_edit_in_progress():
                    st.warning(EDIT_IN_PROGRESS)
                else:
                    st.session_state.my_apps_adding = True
                    st.session_state.pop("selected_app", None)
                    if on_page:
                        st.rerun()
                    else:
                        st.switch_page(my_apps_page)
        with refresh_col:
            if st.button("🔄", key="nav_refresh_apps", help="Refresh app list", use_container_width=True):
                invalidate_sidebar_apps()
                st.rerun()

        if state.get("failed"):
            return  # leave the list out rather than put an error in the sidebar
        apps = state.get("apps") or []
        if not apps:
            st.caption("No apps yet. Add one with ➕")
            return

        # One link per app: its page shows the summary and every check at once (CORE-64),
        # so there are no per-section links to expand any more.
        for app in apps[:25]:
            aid = app["id"]
            label = f"{app_badge(app)} {app['name']}".strip()
            if st.button(label, key=f"nav_app_{aid}", use_container_width=True):
                _go_to_app(aid, on_page, my_apps_page)


def _go_to_app(app_id, on_page, my_apps_page):
    if _idea_edit_in_progress():
        st.warning(EDIT_IN_PROGRESS)
        return
    open_app(app_id)
    if on_page:
        st.rerun()
    else:
        st.switch_page(my_apps_page)


def render_section_separator(label):
    """A rule and a heading that groups the sections below it (CORE-61)."""
    with st.sidebar:
        st.divider()
        # Keyed so the CSS at the top of this file can size it (st-key-nav_section_*).
        key = "nav_section_" + "".join(c if c.isalnum() else "_" for c in label.lower())
        with st.container(key=key):
            st.markdown(f"**{escape_markdown(label)}**")


def render_settings_and_tools_nav(pg, config_manager_page, find_your_voice_page, connect_assistant_page=None,
                                  account_page=None):
    """Global sidebar: Settings and Tools (Config Manager, Find your voice, Connect an AI
    assistant when MCP is on, and Account). Its heading comes from render_section_separator."""
    with st.sidebar:
        on_config_page = (pg.url_path == config_manager_page.url_path)
        if st.button("⚙️ Config Manager", key="nav_config_manager", use_container_width=True):
            if on_config_page:
                st.rerun()
            else:
                st.switch_page("aftercare-lib/configManager.py")

        on_voice_page = (pg.url_path == find_your_voice_page.url_path)
        if st.button("🎤 Find your voice", key="nav_find_your_voice", use_container_width=True):
            if on_voice_page:
                st.rerun()
            else:
                st.switch_page("aftercare-lib/findYourVoice.py")

        if connect_assistant_page is not None:
            on_connect_page = (pg.url_path == connect_assistant_page.url_path)
            if st.button("🔌 Connect an AI assistant", key="nav_connect_assistant", use_container_width=True):
                if on_connect_page:
                    st.rerun()
                else:
                    st.switch_page("aftercare-lib/assistantTokens.py")

        if account_page is not None:
            on_account_page = (pg.url_path == account_page.url_path)
            if st.button("👤 Account", key="nav_account", use_container_width=True):
                if on_account_page:
                    st.rerun()
                else:
                    st.switch_page("aftercare-lib/account.py")

        # A link, not a page: the guide opens in its own window (helpLinks.py).
        help_button(align="left")
        # Buttons plugins declare (CORE-20); none without plugins.
        action_buttons("sidebar", align="left")


# Initialize authentication session
init_auth_session()

# Create pages using st.Page
home = st.Page(home_page, title="🏠 Home", icon="🏠", default=True)
hot_list = st.Page("aftercare-lib/hotList.py", title="🔥 Hot List", icon="🔥")

# Survey pages (only if authenticated)
business_survey = st.Page("aftercare-lib/survey.py", title="📝 Business Survey", icon="📝")
project_survey = st.Page("aftercare-lib/projectSurvey.py", title="🎯 Campaign Projects", icon="🎯")

# Configuration pages
config_manager = st.Page("aftercare-lib/configManager.py", title="⚙️ Config Manager", icon="⚙️")

# Voice tools pages
find_your_voice = st.Page("aftercare-lib/findYourVoice.py", title="Find your voice", icon="🎤")

# Account self-service (step 8, G1): password, email, download, delete.
account_page = st.Page("aftercare-lib/account.py", title="👤 Account", icon="👤")

# Assistant tokens for the MCP interface (CORE-34). Registered only when MCP is on, so
# without the flag the page doesn't exist at all.
connect_assistant = (
    st.Page("aftercare-lib/assistantTokens.py", title="🔌 Connect an AI assistant", icon="🔌")
    if MCP_ENABLED else None
)

# My Apps (CORE-56, CORE-61): only while an app-scanner plugin is declared, which
# BackEnd's /api/v2/features says (cached for the session by myAppsClient). Without one, the
# page isn't registered and the sidebar is exactly what it was.
my_apps = (
    st.Page("aftercare-lib/myApps.py", title="🧩 My Apps", icon="🧩")
    if st.session_state.authenticated and sidebar_apps().get("available") else None
)

# Create navigation based on authentication status
if st.session_state.authenticated:
    # Show full navigation for authenticated users
    pg = st.navigation({
        **({"🧩 My Apps": [my_apps]} if my_apps else {}),
        "🏠 Main": [home, hot_list],
        "📋 Survey Tools": [business_survey, project_survey],
        "Settings and Tools": [config_manager, find_your_voice]
                                 + ([connect_assistant] if connect_assistant else [])
                                 + [account_page]
    })
    # Sidebar order: Home and Hot List at the top, then App Management (only while an
    # app-scanner plugin is declared, so no empty heading without one), Content
    # Management, and Settings and Tools, each under a rule and heading (CORE-61).
    render_home_nav(pg, home)
    render_hot_list_nav(pg, hot_list, project_survey)
    if my_apps:
        render_section_separator("App Management")
        render_my_apps_nav(pg, my_apps)
    render_section_separator("Content Management")
    render_business_survey_nav(pg, business_survey)
    render_campaign_projects_nav(pg, project_survey)
    render_section_separator("Settings and Tools")
    render_settings_and_tools_nav(pg, config_manager, find_your_voice, connect_assistant, account_page)
else:
    # Show only home page for unauthenticated users
    pg = st.navigation({
        "🏠 Main": [home]
    })

# Run the selected page
pg.run()