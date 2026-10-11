"""Plugin contract versioning (CORE-12): the range check plugins.yaml entries rely on."""

import pytest

from plugins import contract


@pytest.mark.parametrize("version, spec, expected", [
    ("1.0.0", "^1.0", True),
    ("1.4.2", "^1.0", True),
    ("2.0.0", "^1.0", False),
    ("1.0.0", "^1.1", False),
    ("1.0.0", "^1", True),
    ("0.3.1", "^0.3", True),
    ("0.4.0", "^0.3", False),
    ("1.2.9", "~1.2", True),
    ("1.3.0", "~1.2", False),
    ("1.0.0", "1.0.0", True),
    ("1.0.1", "1.0.0", False),
    ("1.5.0", ">=1.0, <2.0", True),
    ("1.5.0", ">= 1.0 < 2.0", True),
    ("2.0.0", ">=1.0, <2.0", False),
    ("1.0.0", ">1.0.0", False),
])
def test_satisfies(version, spec, expected):
    assert contract.satisfies(version, spec) is expected


@pytest.mark.parametrize("spec", ["", "banana", "^x.1", ">=1.0, ~", "1.0.0.0"])
def test_unparseable_ranges_raise(spec):
    with pytest.raises(ValueError):
        contract.satisfies("1.0.0", spec)


def test_core_declares_a_full_semver():
    contract._parse(contract.PLUGIN_CONTRACT_VERSION)
    assert contract.PLUGIN_CONTRACT_VERSION.count(".") == 2
