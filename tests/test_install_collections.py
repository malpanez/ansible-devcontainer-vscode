"""install-collections.sh: Galaxy first, alai.sh when Galaxy cannot serve.

galaxy.ansible.com went offline on 2026-12-26 over a security incident and
every ansible image build failed. alai.sh serves the same tarballs by sha256.
It is trusted to have the file, never to vouch for it: the pin decides.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = (
    Path(__file__).resolve().parent.parent / "devcontainers/ansible"
) / "install-collections.sh"
SHA256 = hashlib.sha256(b"artifact").hexdigest()
ALAI = f"https://dl.alai.sh/sha256/{SHA256[:2]}/{SHA256}.tar.gz"
GOOD = 'printf artifact > "${@: -1}"'
BAD = 'printf tampered > "${@: -1}"'


def _run(
    tmp_path: Path, galaxy: str, alai: str, *args: str
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    urls = tmp_path / "urls"
    urls.touch()
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/usr/bin/env bash\n"
        'for arg in "$@"; do [[ "$arg" == https://* ]] && url="$arg"; done\n'
        f'echo "$url" >> "{urls}"\n'
        f'case "$url" in https://galaxy.ansible.com/*) {galaxy} ;; *) {alai} ;; esac\n'
    )
    galaxy_cli = bin_dir / "ansible-galaxy"
    galaxy_cli.write_text(f'#!/usr/bin/env bash\necho "$*" > "{tmp_path}/installed"\n')
    curl.chmod(0o755)
    galaxy_cli.chmod(0o755)
    pins = tmp_path / "collections.txt"
    pins.write_text(f"# pins\nansible.posix 2.2.2 {SHA256}\nns.other 1.0.0 {SHA256}\n")
    dest = tmp_path / "dest"
    dest.mkdir()
    result = subprocess.run(
        ["bash", str(SCRIPT), *args, str(dest), str(pins)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    return result, urls.read_text().splitlines(), dest


def test_galaxy_up_never_asks_alai(tmp_path: Path) -> None:
    result, urls, _ = _run(tmp_path, GOOD, "exit 99")

    assert result.returncode == 0, result.stderr
    assert len(urls) == 2
    assert all(url.startswith("https://galaxy.ansible.com/") for url in urls)
    assert "--offline" in (tmp_path / "installed").read_text()


def test_galaxy_down_asks_alai_by_hash_and_stops_asking_galaxy(tmp_path: Path) -> None:
    result, urls, _ = _run(tmp_path, "exit 22", GOOD)

    assert result.returncode == 0, result.stderr
    assert urls[0].startswith("https://galaxy.ansible.com/")
    assert urls[1:] == [ALAI, ALAI]
    assert "alai.sh" in result.stderr


def test_wrong_file_from_alai_is_refused(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, "exit 22", BAD)

    assert result.returncode == 1
    assert not (tmp_path / "installed").exists()


def test_wrong_file_from_galaxy_is_refused_and_not_papered_over(tmp_path: Path) -> None:
    result, urls, _ = _run(tmp_path, BAD, GOOD)

    assert result.returncode == 1
    assert ALAI not in urls
    assert not (tmp_path / "installed").exists()


def test_both_down_ends_with_curls_status(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, "exit 22", "exit 28")

    assert result.returncode == 28


def test_download_keeps_the_verified_tarballs_and_installs_nothing(
    tmp_path: Path,
) -> None:
    result, _, dest = _run(tmp_path, GOOD, "exit 99", "--download")

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in dest.iterdir()) == [
        "ansible-posix-2.2.2.tar.gz",
        "ns-other-1.0.0.tar.gz",
    ]
    assert not (tmp_path / "installed").exists()


def test_download_leaves_no_unverified_tarball(tmp_path: Path) -> None:
    result, _, dest = _run(tmp_path, BAD, GOOD, "--download")

    assert result.returncode == 1
    assert list(dest.iterdir()) == []
