#!/usr/bin/env bash
# Install the collections ansible-lint resolves modules against, from Galaxy
# or, when Galaxy cannot be downloaded from, out of the published ansible image.
#
#   install-lint-collections.sh <dest> <list>
#
# galaxy.ansible.com was down from 2026-12-26 with no ETA, and Lint has no path
# filter, so every pull request was blocked. The image carries the same
# collections, installed from artifacts checked against the same sha256 pins.
# Its digest is the one the ansible template opens, which Renovate keeps.
#
# Only a failed download falls back. install-collections.sh ends with curl's
# own status then, and with 1 or 2 for a wrong checksum, a malformed list or a
# failed install: those must stay red. The image is refused when it does not
# carry the exact versions listed, as when a pin is newer than the last release.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALLER="${REPO_ROOT}/devcontainers/ansible/install-collections.sh"
TEMPLATE="${REPO_ROOT}/devcontainers/ansible/devcontainer.json"

pinned_image() {
  python3 - "${TEMPLATE}" <<'PY'
import json
import re
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    image = json.load(handle)["image"]
if not re.fullmatch(r"[\w./:-]+@sha256:[0-9a-f]{64}", image):
    sys.exit(f"{sys.argv[1]}: image is not pinned by digest: {image}")
print(image)
PY
}

check_versions() {
  python3 - "$1" "$2" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1]) / "ansible_collections"
wrong = []
for line in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines():
    if not line.strip() or line.startswith("#"):
        continue
    name, version = line.split()[:2]
    manifest = root.joinpath(*name.split("."), "MANIFEST.json")
    found = "missing"
    if manifest.is_file():
        info = json.loads(manifest.read_text(encoding="utf-8"))["collection_info"]
        found = info["version"]
    if found != version:
        wrong.append(f"{name} {version} is pinned, the image has: {found}")
if wrong:
    sys.exit("\n".join(wrong))
PY
}

install_from_image() {
  local dest="$1" list="$2" image
  image="$(pinned_image)"
  echo "::warning::Galaxy download failed; taking the lint collections from ${image}"

  WORK="$(mktemp -d)"
  trap 'rm -rf "${WORK}"' EXIT
  # shellcheck disable=SC2016 # expanded by the container's shell
  docker run --rm --network none --entrypoint bash "${image}" -c '
    set -euo pipefail
    site="$(python3 -c "import sysconfig; print(sysconfig.get_path(\"purelib\"))")"
    tar -C "${site}" -cf - ansible_collections' \
    | tar -C "${WORK}" -xf -
  check_versions "${WORK}" "${list}"
  mv "${WORK}/ansible_collections" "${dest}/"
}

main() {
  if [[ "$#" -ne 2 || ! -d "$1" ]]; then
    printf 'usage: %s <existing-dest-dir> <list>\n' "${0##*/}" >&2
    exit 2
  fi

  local status=0
  bash "${INSTALLER}" "$1" "$2" || status=$?
  case "${status}" in
    0) return 0 ;;
    1 | 2) exit "${status}" ;;
    *) ;;
  esac

  if ! command -v docker >/dev/null; then
    echo "Galaxy download failed, and there is no docker to take the collections from the published image" >&2
    exit "${status}"
  fi
  install_from_image "$1" "$2"
}

main "$@"
