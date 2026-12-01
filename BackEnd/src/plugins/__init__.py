"""Webhook plugin architecture: operator-configured, out-of-process HTTP plugins.

See docs/plugins.md. Everything under this package is inert unless
AFTERCARE_PLUGINS_ENABLED is true, which is how the Compose (personal) edition, which
ships without it, keeps behaving exactly as it did before plugins existed.
"""

import os


def enabled() -> bool:
    """True when the operator has switched plugins on.

    Read on every call rather than once at import, so tests can flip it with
    monkeypatch.setenv. It is one dict lookup.
    """
    return os.environ.get("AFTERCARE_PLUGINS_ENABLED", "").strip().lower() in ("true", "1", "yes")
