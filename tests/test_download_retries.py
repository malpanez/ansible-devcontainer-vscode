"""GitHub release downloads must survive an HTTP 618 "jwt:expired".

GitHub's 2026-11-30 incident made the releases/download redirect carry an
already-expired token now and then. curl's plain --retry does not count that
as transient; --retry-all-errors does, and each retry starts again at the
github.com URL, which hands out a fresh token.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent
TASKS = ROOT / "roles" / "ansible_environment" / "tasks" / "main.yml"
RELEASE_URL = re.compile(r"https://github\.com/[^\s\"']+/releases/download/")
ASSIGNMENT = re.compile(
    r"""\b(\w+)=["']?https://github\.com/[^\s"']+/releases/download/"""
)


def _files() -> list[Path]:
    patterns = (
        (".github/workflows", "*.yml"),
        ("devcontainers", "**/Dockerfile*"),
        ("devcontainers", "**/*.sh"),
        (".devcontainer", "Dockerfile*"),
        (".devcontainer", "*.sh"),
        ("scripts", "*.sh"),
    )
    found: set[Path] = set()
    for directory, pattern in patterns:
        found |= {p for p in (ROOT / directory).glob(pattern) if p.is_file()}
    return sorted(found)


def _github_release_curls() -> list[tuple[str, str]]:
    curls: list[tuple[str, str]] = []
    for path in _files():
        lines = [
            line
            for line in path.read_text().splitlines()
            if not line.lstrip().startswith("#")
        ]
        text = "\n".join(lines).replace("\\\n", " ")
        variables = {m.group(1) for m in ASSIGNMENT.finditer(text)}
        for match in re.finditer(r"\bcurl\s[^\n;&|]*", text):
            command = match.group(0)
            uses_variable = any(
                re.search(r"\$\{?" + name + r"\b", command) for name in variables
            )
            if RELEASE_URL.search(command) or uses_variable:
                curls.append((str(path.relative_to(ROOT)), command))
    return curls


def _get_url_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for task in tasks:
        if "ansible.builtin.get_url" in task:
            found.append(task)
        for key in ("block", "rescue", "always"):
            found += _get_url_tasks(task.get(key, []))
    return found


def test_github_release_curls_retry_all_errors() -> None:
    curls = _github_release_curls()
    assert len(curls) >= 15, len(curls)
    missing = [
        f"{path}: {RELEASE_URL.search(command).group(0) if RELEASE_URL.search(command) else command.split()[-1]}"
        for path, command in curls
        if "--retry-all-errors" not in command
    ]
    assert not missing, "\n".join(missing)


def test_uv_get_url_tasks_retry() -> None:
    tasks = _get_url_tasks(yaml.safe_load(TASKS.read_text()))
    assert len(tasks) == 2, len(tasks)
    for task in tasks:
        register = task.get("register")
        assert register, task["name"]
        assert task.get("until") == f"{register} is succeeded", task["name"]
        assert task.get("retries") == 5, task["name"]
        assert task.get("delay") == 2, task["name"]
