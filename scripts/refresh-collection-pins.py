#!/usr/bin/env python3
"""Recompute the sha256 of each Ansible collection pinned for the images.

devcontainers/ansible/collections*.txt pin every collection the ansible
images bake in as "<namespace.name> <version> <sha256>". Renovate bumps the
version with a galaxy-collection custom manager but cannot touch the hash,
so the renovate-postprocess workflow runs this after such a bump:

    scripts/refresh-collection-pins.py --sync-hashes

For every line it downloads the Galaxy artifact of the pinned version,
hashes it, and requires that hash to equal the sha256 Galaxy publishes for
the artifact before writing it. Idempotent; a no-op when nothing moved.

It then compares every file in the artifact with the version's tag in the
collection's Git repository, and refuses one that differs or is not there.
Galaxy's own sha256 only says what Galaxy serves: whoever controls Galaxy
controls both. In December 2026 it went offline over a security incident, with
two pins here taken from it after the reported attack date.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
LISTS_GLOB = "devcontainers/ansible/collections*.txt"
GALAXY_API = (
    "https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/collections"
)
# The version goes into a Galaxy URL path, so it is held to the shape
# install-collections.sh accepts instead of any non-blank run.
PIN_LINE = re.compile(
    r"^(?P<name>[a-z0-9_]+\.[a-z0-9_]+)"
    r" (?P<version>[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?)"
    r" (?P<sha256>[a-f0-9]{64})$",
    re.MULTILINE,
)
# Every pinned collection lives in this GitHub organisation under its own name,
# but for the ones listed here.
GIT_BASE = "https://github.com/ansible-collections"
GIT_REPOSITORIES = {
    "community.library_inventory_filtering_v1": "community.library_inventory_filtering",
}
# Written by `ansible-galaxy collection build`, so they are never in Git.
GENERATED = frozenset({"MANIFEST.json", "FILES.json"})
RETRIABLE = (403, 404, 408, 425, 429, 500, 502, 503, 504)


def http_get(url: str, attempts: int = 4) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": "refresh-collection-pins"}
    )
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body: bytes = response.read()
                return body
        except urllib.error.URLError as error:  # HTTPError included
            status = getattr(error, "code", None)
            if attempt == attempts or (status is not None and status not in RETRIABLE):
                raise
            print(f"  retry {attempt}/{attempts} ({status or error}) {url}")
            time.sleep(2 * attempt)
    raise RuntimeError("unreachable")


def check_manifests(name: str, version: str, archive: tarfile.TarFile) -> None:
    """ansible-galaxy installs what these two files say, and Git has neither."""

    def load(path: str) -> dict[str, Any]:
        stream = archive.extractfile(path)
        if stream is None:
            raise RuntimeError(f"{name} {version}: {path} is not a regular file")
        loaded: dict[str, Any] = json.load(stream)
        return loaded

    info = load("MANIFEST.json")["collection_info"]
    found = f"{info['namespace']}.{info['name']} {info['version']}"
    if found != f"{name} {version}":
        raise RuntimeError(f"{name} {version}: the artifact says it is {found}")

    members = {m.name: m for m in archive if not m.isdir() and m.name not in GENERATED}
    listed = {e["name"] for e in load("FILES.json")["files"] if e["ftype"] == "file"}
    # A link to a directory is listed as a directory.
    unlisted = {n for n in members.keys() - listed if not members[n].issym()}
    wrong = sorted(unlisted | (listed - members.keys()))
    if wrong or not listed:
        raise RuntimeError(
            f"{name} {version}: FILES.json does not list what the artifact holds: "
            + ", ".join(wrong[:10])
        )


def checkout_tag(version: str, repository: str, scratch: str) -> Path:
    tree = Path(scratch) / "tree"
    # No system or user configuration, so no hook, filter or line-ending
    # setting of the machine changes what is checked out.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": scratch,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    # The full ref: `git clone --branch X` takes a branch X over a tag X.
    ref = f"refs/tags/{version}"
    for command in (
        ["git", "init", "--quiet", str(tree)],
        ["git", "-C", str(tree), "fetch", "--quiet", "--depth", "1"]
        + [repository, f"{ref}:{ref}"],
        ["git", "-C", str(tree), "checkout", "--quiet", ref],
    ):
        done = subprocess.run(
            command, env=env, capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            raise RuntimeError(
                f"{repository}: no tag {version} to compare with: {done.stderr.strip()}"
            )
    return tree


def compare_with_git(name: str, version: str, artifact: bytes, repository: str) -> None:
    with (
        tempfile.TemporaryDirectory() as scratch,
        tarfile.open(fileobj=io.BytesIO(artifact), mode="r:gz") as archive,
    ):
        tree = checkout_tag(version, repository, scratch)
        listing = subprocess.run(
            ["git", "-C", str(tree), "ls-files", "-z"],
            capture_output=True,
            text=True,
            check=True,
        )
        tracked = set(listing.stdout.split("\0")) - {""}
        wrong = []
        for member in archive:
            if member.isdir() or member.name in GENERATED:
                continue
            path = tree / member.name
            if member.name not in tracked:
                wrong.append(member.name)
            elif member.issym():
                if not path.is_symlink() or os.readlink(path) != member.linkname:
                    wrong.append(member.name)
            elif not member.isfile() or path.is_symlink():
                wrong.append(member.name)
            else:
                content = archive.extractfile(member)
                if content is None or content.read() != path.read_bytes():
                    wrong.append(member.name)
        if wrong:
            raise RuntimeError(
                f"{repository}: the artifact is not what the {version} tag holds: "
                + ", ".join(sorted(wrong)[:10])
            )
        check_manifests(name, version, archive)


def galaxy_sha256(name: str, version: str) -> str:
    namespace, collection = name.split(".", 1)
    detail_url = f"{GALAXY_API}/index/{namespace}/{collection}/versions/{version}/"
    detail = json.loads(http_get(detail_url))
    published = detail["artifact"]["sha256"]
    artifact = http_get(detail["download_url"])
    computed = hashlib.sha256(artifact).hexdigest()
    if computed != published:
        raise RuntimeError(
            f"{name} {version}: artifact hashes to {computed}, Galaxy publishes {published}"
        )
    repository = f"{GIT_BASE}/{GIT_REPOSITORIES.get(name, name)}.git"
    compare_with_git(name, version, artifact, repository)
    return computed


def sync_file(path: Path, fetch: Callable[[str, str], str]) -> bool:
    text = path.read_text()
    for number, line in enumerate(text.splitlines(), start=1):
        if line and not line.startswith("#") and PIN_LINE.fullmatch(line) is None:
            raise RuntimeError(
                f"{path}:{number}: not '<namespace.name> <version> <sha256>': {line}"
            )

    def refreshed(match: re.Match[str]) -> str:
        name, version = match.group("name", "version")
        print(f"{name} {version}: hashing the Galaxy artifact")
        return f"{name} {version} {fetch(name, version)}"

    updated = PIN_LINE.sub(refreshed, text)
    if updated == text:
        return False
    path.write_text(updated)
    return True


def sync_hashes(
    root: Path = REPO_ROOT, fetch: Callable[[str, str], str] = galaxy_sha256
) -> int:
    lists = sorted(root.glob(LISTS_GLOB))
    if not lists:
        raise RuntimeError(f"no collection lists match {LISTS_GLOB}")
    for path in lists:
        if sync_file(path, fetch):
            print(f"{path.relative_to(root)}: hashes updated")
    return 0


if __name__ == "__main__":
    if "--sync-hashes" not in sys.argv[1:]:
        print("usage: refresh-collection-pins.py --sync-hashes", file=sys.stderr)
        sys.exit(2)
    sys.exit(sync_hashes())
