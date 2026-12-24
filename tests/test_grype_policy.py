from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]


def _rules(vulnerability: str) -> list[dict[str, Any]]:
    policy = yaml.safe_load((REPO_ROOT / ".grype.yaml").read_text(encoding="utf-8"))
    return [
        rule for rule in policy["ignore"] if rule.get("vulnerability") == vulnerability
    ]


def test_the_compress_exception_covers_only_the_terragrunt_that_embeds_it() -> None:
    # grype ANDs a rule's conditions, compares the version for equality and,
    # without include-aliases, compares the ID with the one it reports
    # (grype/match/ignore.go at v0.118.0). It reports the GHSA ID, so a rule
    # that names GO-2026-6865 does not match it. The rule lapses when Renovate
    # moves terragrunt: the gate asks again. The version is the one grype
    # printed for #717's candidate.
    assert _rules("GO-2026-6865") == []
    assert _rules("GHSA-fpmh-frq8-7rj8") == [
        {
            "vulnerability": "GHSA-fpmh-frq8-7rj8",
            "package": {
                "name": "github.com/klauspost/compress",
                "version": "v1.20.1",
                "location": "/usr/local/bin/terragrunt",
            },
        }
    ]


def test_the_cpython_fips_exception_covers_only_3_14_10() -> None:
    # CVE-2026-119170 affects only CPython 3.14.10, and grype compares the
    # rule's version for equality, so these rules lapse on the first bump.
    # The locations are the ones the scans of 2026-11-16 reported.
    rules = _rules("CVE-2026-119170")

    assert {rule["package"]["location"] for rule in rules} == {
        "/usr/local/bin/python3.14",
        "/opt/devcontainer-tools/python/cpython-3.14.10-*/bin/python3.14",
    }
    for rule in rules:
        assert set(rule) == {"vulnerability", "package"}
        assert rule["package"] == {
            "name": "python",
            "version": "3.14.10",
            "location": rule["package"]["location"],
        }
