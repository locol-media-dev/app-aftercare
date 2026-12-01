"""Which plugin URLs core is willing to call. Checked once, when plugins.yaml is loaded.

Plugin URLs are set by the operator, not by users, so this guards against a
misconfiguration or a typo, not a hostile tenant. The rules:

1. Plain http is allowed to a Service in core's own Kubernetes namespace, with no
   flag. That traffic stays on the pod network, the trust zone Web->BackEnd and
   BackEnd->Bifrost already use over http, and deliveries are HMAC-signed. It is not
   confidential against anything that can watch pod traffic, which matters for
   opted-in passwords. security-management.md §11 records that.
2. Anything else must be https, unless its host is in AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS
   (another namespace, local dev).
3. Some targets are refused whatever the scheme or allow-list, because they are
   unauthenticated internal services or core itself:
   - Bifrost's host, from AFTERCARE_BIFROST_URL (its admin API needs no token by default);
   - core's own Service, AFTERCARE_SELF_SERVICE_NAME (a plugin call into core's API would
     loop or act with core's network position);
   - loopback, link-local (169.254.169.254 is cloud metadata) and unspecified
     addresses, whether written literally or resolved from a name. sqlite-web
     listens unauthenticated on :8080 inside core's own pod, which is reachable only
     through loopback or core's own Service, both refused.

"Same namespace" is a purely syntactic match on the URL's host against
AFTERCARE_POD_NAMESPACE (downward API). Core never calls the Kubernetes API. With the
namespace unset (Compose, local dev) no host counts as same-namespace.

Names are resolved once, here, and not again per delivery. A name that later
resolves somewhere else (DNS rebinding) is a residual risk, acceptable for
operator-configured URLs and recorded in security-management.md §11. A name that
does not resolve at load time is allowed with a warning: plugin manifests are often
applied after core's, and refusing would make startup order matter.
"""

import ipaddress
import os
import socket
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import urlsplit


class EgressError(ValueError):
    """A plugin URL that breaks one of the rules above. The message names the rule."""


@dataclass(frozen=True)
class EgressSettings:
    namespace: Optional[str]
    cluster_domain: str = "cluster.local"
    self_service: str = "aftercare-service"
    bifrost_host: Optional[str] = None
    allow_http_hosts: frozenset = field(default_factory=frozenset)

    @classmethod
    def from_env(cls) -> "EgressSettings":
        bifrost_url = os.environ.get("AFTERCARE_BIFROST_URL", "").strip()
        allow = os.environ.get("AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS", "")
        return cls(
            namespace=os.environ.get("AFTERCARE_POD_NAMESPACE", "").strip().lower() or None,
            cluster_domain=os.environ.get("AFTERCARE_CLUSTER_DOMAIN", "").strip().lower() or "cluster.local",
            self_service=os.environ.get("AFTERCARE_SELF_SERVICE_NAME", "").strip().lower() or "aftercare-service",
            bifrost_host=(urlsplit(bifrost_url).hostname or None) if bifrost_url else None,
            allow_http_hosts=frozenset(h.strip().lower() for h in allow.split(",") if h.strip()),
        )


Resolver = Callable[[str], list]


def _default_resolver(host: str) -> list:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def same_namespace_service(host: str, settings: EgressSettings) -> Optional[str]:
    """The Service name if `host` addresses a Service in core's namespace, else None."""
    if not settings.namespace:
        return None
    labels = host.split(".")
    ns, cd = settings.namespace, settings.cluster_domain.split(".")
    if len(labels) == 1:
        return labels[0]
    if labels[1:] == [ns] or labels[1:] == [ns, "svc"] or labels[1:] == [ns, "svc", *cd]:
        return labels[0]
    return None


def _is_internal_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


def _denied_names(settings: EgressSettings) -> set:
    """Service names refused outright: core's own, and Bifrost's."""
    denied = {settings.self_service}
    if settings.bifrost_host:
        bifrost = settings.bifrost_host.lower()
        denied.add(bifrost)
        # "bifrost.aftercare.svc" in AFTERCARE_BIFROST_URL also denies plain "bifrost".
        service = same_namespace_service(bifrost, settings) or _looks_like_service(bifrost)
        if service:
            denied.add(service)
    return {d for d in denied if d}


def _looks_like_service(host: str) -> Optional[str]:
    """The Service name of any in-cluster Service host, whatever its namespace.

    Used only for the denylist, so that with AFTERCARE_POD_NAMESPACE unset (or wrong)
    "aftercare-service.aftercare.svc" is still recognised as core's own Service.
    Matches <svc>, <svc>.<ns>, and <svc>.<ns>.svc[.<cluster-domain>].
    """
    labels = host.split(".")
    if len(labels) <= 2 or labels[2] == "svc":
        return labels[0]
    return None


def check_url(url: str, settings: EgressSettings, resolver: Optional[Resolver] = None) -> list[str]:
    """Raise EgressError if core must not call `url`. Returns warnings (may be empty)."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        parts.port  # raises ValueError on a malformed port
    except ValueError as e:
        raise EgressError(f"not a valid URL ({e})") from None

    if parts.scheme not in ("http", "https"):
        raise EgressError("URL must use http or https")
    if not host:
        raise EgressError("URL has no host")
    if parts.username or parts.password:
        raise EgressError("URL must not carry credentials; plugins authenticate core by signature")

    service = same_namespace_service(host, settings)
    denied = _denied_names(settings)
    if host in denied or _looks_like_service(host) in denied:
        raise EgressError(f"host {host!r} is a reserved internal service (Bifrost or core itself)")
    if host == "localhost" or host.endswith(".localhost") or _is_internal_address(host):
        raise EgressError(f"host {host!r} is a loopback, link-local or unspecified address")

    if parts.scheme == "http" and service is None and host not in settings.allow_http_hosts:
        raise EgressError(
            f"plain http to {host!r} is only allowed for a Service in core's own namespace "
            f"({settings.namespace or 'AFTERCARE_POD_NAMESPACE unset'}); use https or add the host "
            f"to AFTERCARE_PLUGINS_ALLOW_HTTP_HOSTS"
        )

    try:
        addresses = (resolver or _default_resolver)(host)
    except OSError:
        return [f"host {host!r} did not resolve at startup; it was not checked against internal addresses"]
    internal = [a for a in addresses if _is_internal_address(a)]
    if internal:
        raise EgressError(f"host {host!r} resolves to an internal address ({internal[0]})")
    return []
