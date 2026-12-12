"""Which URL an LLM row may name (step 6, D7; fixes API-GAP-30, LLM-FR-003).

A user's LLM row is called from inside BackEnd with that user's key, so its APIurl is
an outbound request the user chooses. Two rules:

- **Always:** http or https with a host. Anything else (file:, ftp:, a bare path) is a
  422 `invalid_url`; such a URL never worked as an LLM endpoint and could only be used
  to point the client somewhere it shouldn't go.
- **With AFTERCARE_LLM_URL_DENY_PRIVATE=true** (the cloud sets it): the host must
  resolve to public addresses only, and may not be localhost or a dotless name such as
  an in-cluster service (http://bifrost:8080, sqlite-web). The personal edition leaves
  it off, because a local model server (Ollama on localhost or the LAN) is the point
  there. The check runs at save time; DNS could change later, so this narrows the gap
  in docs/security-management.md §11 rather than closing it (no NetworkPolicy).

A URL that equals the row's stored one is not re-checked, so the seeded default row
(which may name the in-cluster gateway) can still be renamed.
"""
import ipaddress
import os
import socket
from typing import Callable, List, Optional
from urllib.parse import urlsplit

from fastapi import HTTPException

Resolver = Callable[[str], List[str]]


def deny_private() -> bool:
    return (os.environ.get("AFTERCARE_LLM_URL_DENY_PRIVATE") or "").strip().lower() in ("1", "true", "yes")


def _resolve(host: str) -> List[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


def _refuse(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": "invalid_url", "message": message})


def check_llm_url(url: Optional[str], current: Optional[str] = None,
                  resolver: Optional[Resolver] = None) -> None:
    """Raise 422 invalid_url unless `url` is acceptable. Empty means "the provider's default"."""
    if url is None or not url.strip() or url == current:
        return
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise _refuse("An LLM URL must start with http:// or https:// and name a host.")
    if not deny_private():
        return
    host = parts.hostname
    if host == "localhost" or host.endswith(".localhost") or "." not in host.strip("[]"):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise _refuse("An LLM URL can't point at this server or its internal services.")
    try:
        addresses = [host] if _is_ip(host) else (resolver or _resolve)(host)
    except (OSError, UnicodeError):
        raise _refuse("That LLM URL's host can't be found.")
    if not addresses or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise _refuse("An LLM URL can't point at this server or its internal services.")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False
