"""The plugin contract's version, and the check that a plugin's declared range accepts it.

One version covers everything a plugin can depend on: the event catalogue, the
envelope and signing, the decision response, redeem-link fields and the plugin
service API (CORE-12). A minor bump only adds (events, optional fields, routes). A
major bump changes or removes something. Every outbound delivery and every service
API response carries it as X-Aftercare-Contract-Version.

Plugins live in separate repositories and are released on their own schedule, so each
plugins.yaml entry declares the range it was built against (`contract: "^2.0"`), and
a plugin whose range this core does not satisfy is treated as misconfigured.

Ranges use the npm/Cargo semver subset that plugin authors are likely to write, with
no dependency: `^1.2`, `~1.2.3`, `1.2.3` (exact), and comparator lists such as
`>=2.0, <3.0` (comma- or space-separated, all must hold).
"""

import re

PLUGIN_CONTRACT_VERSION = "2.1.0"

# The signing secret published with the conformance fixtures in plugin-contract/.
# It is public by design, so a deployment configured with it is not secured at all;
# registry.py refuses to load a plugin whose secret file contains it.
TEST_ONLY_SIGNING_SECRET = "aftercare-plugin-contract-test-only-secret-never-deploy"

_VERSION = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")
_COMPARATOR = re.compile(r"^(>=|<=|>|<|=)?\s*(\S+)$")


def _parse(text: str) -> tuple[tuple[int, int, int], int]:
    """Parse "1", "1.2" or "1.2.3". Returns (padded version, how many parts were given)."""
    match = _VERSION.match(text.strip())
    if not match:
        raise ValueError(f"not a version: {text!r}")
    parts = [int(p) for p in match.groups() if p is not None]
    return tuple(parts + [0] * (3 - len(parts))), len(parts)


def _caret_upper(version: tuple[int, int, int], given: int) -> tuple[int, int, int]:
    major, minor, patch = version
    if major > 0 or given == 1:
        return (major + 1, 0, 0)
    if minor > 0 or given == 2:
        return (0, minor + 1, 0)
    return (0, 0, patch + 1)


def _tilde_upper(version: tuple[int, int, int], given: int) -> tuple[int, int, int]:
    major, minor, _ = version
    return (major + 1, 0, 0) if given == 1 else (major, minor + 1, 0)


def satisfies(version: str, spec: str) -> bool:
    """Whether `version` (a full x.y.z) falls inside range `spec`.

    Raises ValueError if `spec` cannot be parsed, so a typo in plugins.yaml is reported
    as a config error rather than read as "incompatible".
    """
    current, _ = _parse(version)
    spec = (spec or "").strip()
    if not spec:
        raise ValueError("empty contract range")

    if spec[0] in "^~":
        base, given = _parse(spec[1:])
        upper = _caret_upper(base, given) if spec[0] == "^" else _tilde_upper(base, given)
        return base <= current < upper

    # ">= 1.0" -> ">=1.0", so the split below only separates whole comparators.
    spec = re.sub(r"(>=|<=|>|<|=)\s+", r"\1", spec)
    comparators = [c for c in re.split(r"[,\s]+", spec) if c]
    for comparator in comparators:
        match = _COMPARATOR.match(comparator.strip())
        if not match:
            raise ValueError(f"not a range: {spec!r}")
        op, target_text = match.group(1) or "=", match.group(2)
        target, _ = _parse(target_text)
        ok = {
            ">=": current >= target,
            "<=": current <= target,
            ">": current > target,
            "<": current < target,
            "=": current == target,
        }[op]
        if not ok:
            return False
    return True
