"""The current user's channels, as the idea forms and project survey need them (CORE-27).

configManager.py also fetches channels, but it is a Streamlit page module whose
top-level code renders the page, so it can't be imported from here.

Channel lists are cached in session state for a short time: the idea list renders an
edit form per idea, and without a cache each rerun would make one API call per form.
"""
import time

import streamlit as st

from apiClient import api_get, AFTERCARE_API_URL, get_api_headers

_CACHE_KEY = "_channels_cache"
_CACHE_SECONDS = 30

#: Shown in a Platform select for an idea whose channel no longer exists or is disabled.
NOT_A_CHANNEL_SUFFIX = " (not a channel)"


def fetch_channels(force: bool = False) -> list:
    """All channels for the logged-in user (the items GET /api/v2/channels returns)."""
    cached = st.session_state.get(_CACHE_KEY)
    if cached and not force and time.time() - cached[0] < _CACHE_SECONDS:
        return cached[1]
    try:
        response = api_get(f"{AFTERCARE_API_URL}/api/v2/channels", headers=get_api_headers(), timeout=10)
        channels = response.json().get("items", []) if response.status_code == 200 else []
    except Exception:
        channels = []
    st.session_state[_CACHE_KEY] = (time.time(), channels)
    return channels


def enabled_channels() -> list:
    return [c for c in fetch_channels() if c.get("enabled", True)]


def enabled_channel_names() -> list:
    return [c["name"] for c in enabled_channels()]


def platform_options(current: str = "") -> list:
    """Platform choices for an idea: enabled channel names, plus the idea's own value
    marked "(not a channel)" when it isn't one of them, so editing never silently
    changes it."""
    names = enabled_channel_names()
    if current and current not in names:
        return names + [current + NOT_A_CHANNEL_SUFFIX]
    return names


def strip_not_a_channel(value: str) -> str:
    if value and value.endswith(NOT_A_CHANNEL_SUFFIX):
        return value[: -len(NOT_A_CHANNEL_SUFFIX)]
    return value


def content_type_options(current: str = "") -> list:
    """Every enabled channel's content types, in channel order, without repeats.

    A Streamlit form can't change one select's options when another changes before
    it is submitted, so the list covers all channels rather than the chosen one. The
    idea's existing value is kept as an option so editing never discards it.
    """
    seen, options = set(), []
    for channel in enabled_channels():
        for content_type in channel.get("content_types") or []:
            if content_type.lower() not in seen:
                seen.add(content_type.lower())
                options.append(content_type)
    if current and current.lower() not in seen:
        options.insert(0, current)
    return options or ([current] if current else ["post"])
