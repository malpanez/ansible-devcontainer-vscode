"""lint-deps must survive a Galaxy outage without hiding a bad download.

galaxy.ansible.com was down from 2026-12-26, and every pull request, docs-only
ones included, failed in Lint before a single hook ran.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "install-lint-collections.sh"
INSTALLER = ROOT / "devcontainers" / "ansible" / "install-collections.sh"
IMAGE = f"ghcr.io/example/devcontainer-ansible:v1.0.0@sha256:{'a' * 64}"
PAYLOAD = b"artifact"
SHA256 = hashlib.sha256(PAYLOAD).hexdigest()


def _stub(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{body}\n")
    path.chmod(0o755)


def _image_tar(path: Path, versions: dict[str, str]) -> None:
    with tarfile.open(path, "w") as archive:
        for name, version in versions.items():
            data = json.dumps({"collection_info": {"version": version}}).encode()
            member = tarfile.TarInfo(
                f"ansible_collections/{name.replace('.', '/')}/MANIFEST.json"
            )
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))


def _run(
    tmp_path: Path,
    curl: str,
    image: dict[str, str] | None,
    docker: bool = True,
    galaxy: str = 'mkdir -p "$ANSIBLE_COLLECTIONS_PATH/ansible_collections/from_galaxy"',
    template_image: str = IMAGE,
) -> tuple[subprocess.CompletedProcess[str], Path, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("bash", "python3", "tar", "gzip", "sha256sum", "mktemp", "rm"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    for tool in ("mv", "mkdir", "cat", "dirname"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    _stub(bin_dir / "curl", curl)
    _stub(bin_dir / "ansible-galaxy", galaxy)
    script = tmp_path / "repo" / "scripts" / SCRIPT.name
    ansible = tmp_path / "repo" / "devcontainers" / "ansible"
    script.parent.mkdir(parents=True)
    ansible.mkdir(parents=True)
    shutil.copy(SCRIPT, script)
    shutil.copy(INSTALLER, ansible / INSTALLER.name)
    (ansible / "devcontainer.json").write_text(json.dumps({"image": template_image}))
    calls = tmp_path / "docker-calls"
    if docker:
        archive = tmp_path / "image.tar"
        if image is not None:
            _image_tar(archive, image)
        _stub(
            bin_dir / "docker",
            f'printf "%s\\n" "$*" >> "{calls}"\n'
            + (f'cat "{archive}"' if image is not None else "exit 125"),
        )
    pins = tmp_path / "collections.txt"
    pins.write_text(f"# pins\nansible.posix 2.2.2 {SHA256}\n")
    dest = tmp_path / "collections"
    dest.mkdir()
    result = subprocess.run(
        ["bash", str(script), str(dest), str(pins)],
        env={"PATH": str(bin_dir), "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    return result, dest, calls.read_text() if calls.exists() else ""


DOWNLOAD_OK = 'printf artifact > "${@: -1}"'
DOWNLOAD_DOWN = 'echo "curl: (22) error: 502" >&2; exit 22'


def test_galaxy_up_installs_from_galaxy_and_never_runs_docker(tmp_path: Path) -> None:
    result, dest, calls = _run(tmp_path, DOWNLOAD_OK, {"ansible.posix": "2.2.2"})

    assert result.returncode == 0, result.stderr
    assert (dest / "ansible_collections" / "from_galaxy").is_dir()
    assert calls == ""


def test_galaxy_down_takes_the_collections_from_the_pinned_image(
    tmp_path: Path,
) -> None:
    result, dest, calls = _run(tmp_path, DOWNLOAD_DOWN, {"ansible.posix": "2.2.2"})

    assert result.returncode == 0, result.stderr
    assert (dest / "ansible_collections/ansible/posix/MANIFEST.json").is_file()
    assert f"--network none --entrypoint bash {IMAGE} -c" in calls
    assert 'tar -C "${site}" -cf - ansible_collections' in calls
    assert "Galaxy and alai.sh downloads failed" in result.stderr


@pytest.mark.parametrize("status", [1, 4, 5, 99, 127, 250])
def test_failing_ansible_galaxy_is_not_a_download_failure(
    tmp_path: Path, status: int
) -> None:
    result, _, calls = _run(
        tmp_path, DOWNLOAD_OK, {"ansible.posix": "2.2.2"}, galaxy=f"exit {status}"
    )

    assert result.returncode == status
    assert calls == ""


@pytest.mark.parametrize("status", [23, 60])
def test_curl_errors_that_are_not_an_outage_stay_red(
    tmp_path: Path, status: int
) -> None:
    result, _, calls = _run(tmp_path, f"exit {status}", {"ansible.posix": "2.2.2"})

    assert result.returncode == status
    assert calls == ""


def test_image_not_pinned_by_digest_is_never_run(tmp_path: Path) -> None:
    result, dest, calls = _run(
        tmp_path,
        DOWNLOAD_DOWN,
        {"ansible.posix": "2.2.2"},
        template_image="ghcr.io/example/devcontainer-ansible:v1.0.0",
    )

    assert result.returncode != 0
    assert calls == ""
    assert list(dest.iterdir()) == []


def test_ansible_template_is_pinned_by_digest() -> None:
    template = json.loads(INSTALLER.with_name("devcontainer.json").read_text())

    assert re.fullmatch(r"\S+@sha256:[0-9a-f]{64}", template["image"])


def test_bad_checksum_fails_and_never_falls_back(tmp_path: Path) -> None:
    result, dest, calls = _run(
        tmp_path, 'printf tampered > "${@: -1}"', {"ansible.posix": "2.2.2"}
    )

    assert result.returncode != 0
    assert calls == ""
    assert list(dest.iterdir()) == []


@pytest.mark.parametrize("image", [{"ansible.posix": "2.2.1"}, {"other.name": "1.0.0"}])
def test_image_without_the_pinned_version_is_refused(
    tmp_path: Path, image: dict[str, str]
) -> None:
    result, dest, _ = _run(tmp_path, DOWNLOAD_DOWN, image)

    assert result.returncode != 0
    assert "ansible.posix 2.2.2" in result.stderr
    assert list(dest.iterdir()) == []


def test_failing_docker_fails(tmp_path: Path) -> None:
    result, dest, _ = _run(tmp_path, DOWNLOAD_DOWN, None)

    assert result.returncode != 0
    assert list(dest.iterdir()) == []


def test_without_docker_the_download_error_stands(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, DOWNLOAD_DOWN, None, docker=False)

    assert result.returncode == 22
    assert "docker" in result.stderr


def test_make_lint_deps_uses_the_script() -> None:
    assert "scripts/install-lint-collections.sh" in (ROOT / "Makefile").read_text()
    assert os.access(SCRIPT, os.X_OK)
