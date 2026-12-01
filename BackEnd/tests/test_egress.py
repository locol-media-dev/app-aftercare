"""Which plugin URLs core will call (CORE-03). Pure classification, no network."""

import pytest

from plugins.egress import EgressError, EgressSettings, check_url

NS = EgressSettings(namespace="aftercare", bifrost_host="bifrost")


def pod_network(host):
    return ["10.0.0.5"]


def allowed(url, settings=NS, resolver=pod_network):
    check_url(url, settings, resolver)
    return True


# The table from the story, verbatim.
@pytest.mark.parametrize("url, expected", [
    ("http://echo:8080", True),
    ("http://echo.aftercare", True),
    ("http://echo.aftercare.svc", True),
    ("http://echo.aftercare.svc.cluster.local", True),
    ("http://echo.other-ns.svc", False),
    ("http://example.com", False),
    ("https://example.com", True),
    ("http://bifrost:8080", False),
    ("http://bifrost.aftercare.svc:8080", False),
    ("http://aftercare-service:8000", False),
])
def test_story_table(url, expected):
    if expected:
        assert allowed(url)
    else:
        with pytest.raises(EgressError):
            allowed(url)


def test_namespace_unset_rejects_short_names_unless_allow_listed():
    unset = EgressSettings(namespace=None)
    with pytest.raises(EgressError):
        allowed("http://echo:8080", unset)
    assert allowed("http://echo:8080", EgressSettings(namespace=None, allow_http_hosts=frozenset({"echo"})))


def test_custom_cluster_domain():
    settings = EgressSettings(namespace="aftercare", cluster_domain="corp.internal")
    assert allowed("http://echo.aftercare.svc.corp.internal", settings)
    with pytest.raises(EgressError):
        allowed("http://echo.aftercare.svc.cluster.local", settings)


@pytest.mark.parametrize("url", [
    "https://bifrost.aftercare.svc.cluster.local",          # https does not lift the denylist
    "https://aftercare-service.aftercare.svc",
])
def test_denylist_applies_to_https_too(url):
    with pytest.raises(EgressError):
        allowed(url)


def test_denylist_beats_the_allow_list():
    settings = EgressSettings(namespace=None, bifrost_host="bifrost",
                              allow_http_hosts=frozenset({"bifrost", "aftercare-service"}))
    for url in ("http://bifrost:8080", "http://aftercare-service:8000",
                "http://aftercare-service.aftercare.svc:8000"):
        with pytest.raises(EgressError):
            allowed(url, settings)


def test_fully_qualified_bifrost_url_denies_the_short_name():
    settings = EgressSettings(namespace="aftercare", bifrost_host="bifrost.aftercare.svc.cluster.local")
    with pytest.raises(EgressError):
        allowed("http://bifrost:8080", settings)


@pytest.mark.parametrize("url", [
    "https://localhost/hook", "https://127.0.0.1/hook", "https://[::1]/hook",
    "https://169.254.169.254/latest", "https://0.0.0.0/hook", "https://app.localhost/x",
])
def test_internal_addresses_are_rejected(url):
    with pytest.raises(EgressError):
        allowed(url)


def test_names_resolving_to_internal_addresses_are_rejected():
    with pytest.raises(EgressError, match="resolves to an internal address"):
        allowed("https://sneaky.example.com", resolver=lambda host: ["127.0.0.1"])
    with pytest.raises(EgressError):
        allowed("https://meta.example.com", resolver=lambda host: ["10.0.0.9", "169.254.169.254"])


def test_unresolvable_names_are_allowed_with_a_warning():
    def nxdomain(host):
        raise OSError("no such host")

    assert check_url("http://echo:8080", NS, nxdomain) != []


@pytest.mark.parametrize("url", [
    "ftp://example.com/hook", "https://", "https://user:pass@example.com/hook",
    "https://example.com:notaport/", "not a url",
])
def test_malformed_or_unsupported_urls(url):
    with pytest.raises(EgressError):
        allowed(url)
