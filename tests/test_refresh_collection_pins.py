import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "refresh-collection-pins.py"

OLD = "a" * 64
NEW = "b" * 64
HEADER = "# pinned collections\n# name version sha256\n\n"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("refresh_collection_pins", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MODULE = _load_module()


def _write_list(root: Path, body: str, name: str = "collections.txt") -> Path:
    folder = root / "devcontainers" / "ansible"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(body)
    return path


def test_sync_hashes_rewrites_only_the_stale_hash(tmp_path: Path) -> None:
    path = _write_list(
        tmp_path,
        HEADER + f"ansible.posix 2.2.3 {OLD}\ncommunity.general 13.5.0 {NEW}\n",
    )
    calls: list[tuple[str, str]] = []

    def fetch(name: str, version: str) -> str:
        calls.append((name, version))
        return NEW

    assert MODULE.sync_hashes(tmp_path, fetch) == 0

    assert (
        path.read_text()
        == HEADER + f"ansible.posix 2.2.3 {NEW}\ncommunity.general 13.5.0 {NEW}\n"
    )
    assert calls == [("ansible.posix", "2.2.3"), ("community.general", "13.5.0")]


def test_sync_hashes_is_a_no_op_when_current(tmp_path: Path) -> None:
    body = HEADER + f"kubernetes.core 6.6.0 {NEW}\n"
    path = _write_list(tmp_path, body)
    before = path.stat().st_mtime_ns

    MODULE.sync_hashes(tmp_path, lambda _name, _version: NEW)

    assert path.read_text() == body
    assert path.stat().st_mtime_ns == before


def test_sync_hashes_covers_every_list(tmp_path: Path) -> None:
    main = _write_list(tmp_path, f"ansible.posix 2.2.2 {OLD}\n")
    extra = _write_list(tmp_path, f"amazon.aws 11.4.0 {OLD}\n", "collections-aws.txt")

    MODULE.sync_hashes(tmp_path, lambda _name, _version: NEW)

    assert main.read_text() == f"ansible.posix 2.2.2 {NEW}\n"
    assert extra.read_text() == f"amazon.aws 11.4.0 {NEW}\n"


def test_sync_hashes_rejects_a_malformed_line(tmp_path: Path) -> None:
    _write_list(tmp_path, "ansible.posix 2.2.2\n")

    with pytest.raises(RuntimeError, match="not '<namespace.name> <version> <sha256>'"):
        MODULE.sync_hashes(tmp_path, lambda _name, _version: NEW)


def test_sync_hashes_fails_without_lists(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no collection lists"):
        MODULE.sync_hashes(tmp_path, lambda _name, _version: NEW)


def test_galaxy_sha256_rejects_an_artifact_galaxy_did_not_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detail = (
        b'{"artifact": {"sha256": "'
        + OLD.encode()
        + b'"}, "download_url": "https://example.invalid/a.tar.gz"}'
    )
    responses = {
        f"{MODULE.GALAXY_API}/index/ansible/posix/versions/2.2.2/": detail,
        "https://example.invalid/a.tar.gz": b"not the published artifact",
    }
    monkeypatch.setattr(MODULE, "http_get", lambda url: responses[url])

    with pytest.raises(RuntimeError, match="Galaxy publishes"):
        MODULE.galaxy_sha256("ansible.posix", "2.2.2")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _upstream(tmp_path: Path) -> str:
    repo = tmp_path / "upstream"
    (repo / "plugins").mkdir(parents=True)
    (repo / "plugins" / "a.py").write_text("print('a')\n")
    (repo / "plugins" / "b.py").symlink_to("a.py")
    (repo / "README.md").write_text("not in the artifact\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "release")
    _git(repo, "tag", "1.0.0")
    # A branch named like the tag, which `git clone --branch` prefers.
    _git(repo, "checkout", "-qb", "1.0.0")
    (repo / "plugins" / "a.py").write_text("print('evil')\n")
    _git(repo, "commit", "-qam", "not the release")
    return repo.as_uri()


def _artifact(
    files: dict[str, str],
    links: dict[str, str] | None = None,
    listed: list[str] | None = None,
    version: str = "1.0.0",
) -> bytes:
    buffer = io.BytesIO()
    info = {"namespace": "ns", "name": "coll", "version": version}
    names = [*files, *(links or {})] if listed is None else listed
    entries = [{"name": ".", "ftype": "dir"}]
    entries += [{"name": name, "ftype": "file"} for name in names]
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in {
            **files,
            "MANIFEST.json": json.dumps({"collection_info": info}),
            "FILES.json": json.dumps({"files": entries}),
        }.items():
            member = tarfile.TarInfo(name)
            member.size = len(content.encode())
            archive.addfile(member, io.BytesIO(content.encode()))
        for name, target in (links or {}).items():
            member = tarfile.TarInfo(name)
            member.type = tarfile.SYMTYPE
            member.linkname = target
            archive.addfile(member)
    return buffer.getvalue()


CLEAN = {"plugins/a.py": "print('a')\n"}


def test_compare_with_git_accepts_the_tagged_files(tmp_path: Path) -> None:
    MODULE.compare_with_git(
        "ns.coll",
        "1.0.0",
        _artifact(CLEAN, {"plugins/b.py": "a.py"}),
        _upstream(tmp_path),
    )


@pytest.mark.parametrize(
    "artifact",
    [
        _artifact(CLEAN, version="1.0.1"),
        _artifact(CLEAN, listed=[]),
        _artifact(CLEAN, listed=["plugins/a.py", "plugins/missing.py"]),
        _artifact({}),
    ],
    ids=["other-version", "unlisted-file", "missing-file", "nothing-to-compare"],
)
def test_compare_with_git_refuses_an_inconsistent_artifact(
    tmp_path: Path, artifact: bytes
) -> None:
    with pytest.raises(RuntimeError, match="ns.coll 1.0.0"):
        MODULE.compare_with_git("ns.coll", "1.0.0", artifact, _upstream(tmp_path))


@pytest.mark.parametrize(
    ("files", "links"),
    [
        ({"plugins/a.py": "print('evil')\n"}, {}),
        ({**CLEAN, "plugins/b.py": "print('a')\n"}, {}),
        ({**CLEAN, "plugins/evil.py": "x\n"}, {}),
        (CLEAN, {"plugins/b.py": "/etc/passwd"}),
        (CLEAN, {"plugins/new.py": "a.py"}),
        ({**CLEAN, "../outside.py": "x\n"}, {}),
        ({**CLEAN, "sub/MANIFEST.json": "{}"}, {}),
    ],
)
def test_compare_with_git_refuses_anything_else(
    tmp_path: Path, files: dict[str, str], links: dict[str, str]
) -> None:
    with pytest.raises(RuntimeError, match="not what the 1.0.0 tag"):
        MODULE.compare_with_git(
            "ns.coll", "1.0.0", _artifact(files, links), _upstream(tmp_path)
        )


def test_compare_with_git_refuses_a_version_without_a_tag(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no tag 9.9.9"):
        MODULE.compare_with_git(
            "ns.coll", "9.9.9", _artifact(CLEAN, version="9.9.9"), _upstream(tmp_path)
        )


def test_galaxy_sha256_compares_the_artifact_with_its_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = b"artifact"
    digest = hashlib.sha256(body).hexdigest()
    name = "community.library_inventory_filtering_v1"
    detail = json.dumps(
        {
            "artifact": {"sha256": digest},
            "download_url": "https://example.invalid/a.tar.gz",
        }
    ).encode()
    seen: list[tuple[str, bytes, str]] = []
    monkeypatch.setattr(
        MODULE, "http_get", lambda url: body if url.endswith(".gz") else detail
    )
    monkeypatch.setattr(MODULE, "compare_with_git", lambda *args: seen.append(args))

    assert MODULE.galaxy_sha256(name, "1.1.5") == digest
    assert seen == [
        (
            name,
            "1.1.5",
            body,
            "https://github.com/ansible-collections/community.library_inventory_filtering.git",
        )
    ]
