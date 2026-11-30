import json
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]
GROUP_NAME = "terraform-stack tools"
DOCKERFILE_PATTERN = re.compile(r"^devcontainers/(.+/)?Dockerfile[^/]*$")
FROM_PATTERN = re.compile(r"^FROM\s+(?:--\S+\s+)?([^\s:@$]+)", re.MULTILINE)
SYNTAX_PATTERN = re.compile(r"^# syntax=([^\s:]+)", re.MULTILINE)


def _renovate() -> dict:
    return json.loads((REPO_ROOT / "renovate.json").read_text(encoding="utf-8"))


def _tracked_files() -> list[str]:
    listing = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    # .devcontainer/ is generated and Renovate must not edit it.
    return [
        path
        for path in listing.splitlines()
        if not path.startswith(".devcontainer/") and (REPO_ROOT / path).is_file()
    ]


def _group_rule(renovate: dict) -> tuple[int, dict]:
    matches = [
        (index, rule)
        for index, rule in enumerate(renovate["packageRules"])
        if rule.get("groupName") == GROUP_NAME
    ]
    assert len(matches) == 1
    return matches[0]


def _manager_files(pattern: str, files: list[str]) -> set[str]:
    # Renovate writes managerFilePatterns as "/regex/".
    regex = re.compile(pattern.strip("/"))
    return {path for path in files if regex.search(path)}


def _package_files(renovate: dict, files: list[str]) -> dict[str, set[str]]:
    packages: dict[str, set[str]] = {}
    for manager in renovate["customManagers"]:
        name = manager.get("packageNameTemplate") or manager.get("depNameTemplate")
        if not name:
            continue
        for pattern in manager["managerFilePatterns"]:
            packages.setdefault(name, set()).update(_manager_files(pattern, files))
    for path in files:
        if not DOCKERFILE_PATTERN.match(path):
            continue
        text = (REPO_ROOT / path).read_text(encoding="utf-8")
        images = set(FROM_PATTERN.findall(text)) | set(SYNTAX_PATTERN.findall(text))
        for image in images - {"scratch"}:
            packages.setdefault(image, set()).add(path)
    return packages


def _is_kept_out_of_group(renovate: dict, index: int, rule: dict, name: str) -> bool:
    if f"!{name}" in rule.get("matchPackageNames", []):
        return True
    # A later rule that names the package and sets another group wins.
    return any(
        name in later.get("matchPackageNames", []) and later.get("groupName")
        for later in renovate["packageRules"][index + 1 :]
    )


def test_terraform_stack_group_holds_only_dependencies_pinned_in_its_files() -> None:
    # A dependency pinned in the terraform Dockerfile and in another file is
    # matched by file name only, so Renovate would split it: its terraform
    # occurrence in the group's PR, the rest in another. Each PR then leaves
    # the repository pinning two versions, which the one-version-per-Dockerfile
    # tests reject (#695 and #696 for gh).
    renovate = _renovate()
    index, rule = _group_rule(renovate)
    group_files = set(rule["matchFileNames"])
    packages = _package_files(renovate, _tracked_files())

    shared = {
        name: sorted(paths - group_files)
        for name, paths in packages.items()
        if paths & group_files and paths - group_files
    }
    leaking = {
        name: others
        for name, others in shared.items()
        if not _is_kept_out_of_group(renovate, index, rule, name)
    }

    assert shared, "the check found no shared dependency; its parsing is broken"
    assert not leaking, leaking
