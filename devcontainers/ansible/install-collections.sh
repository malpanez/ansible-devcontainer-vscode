#!/usr/bin/env bash
# Install pinned Ansible collections, checksum-verified.
#
#   install-collections.sh <site-packages> <list> [<list>...]
#   install-collections.sh --download <dir> <list> [<list>...]
#
# Each list line is "<namespace.name> <version> <sha256>" (see
# collections.txt). Every artifact is downloaded and checked against its
# pinned sha256 before anything is installed, then all of them go in with
# one offline ansible-galaxy run, so a dependency missing from the lists
# fails the build instead of being fetched unpinned. They land in
# <site-packages>/ansible_collections, where the ansible package used to put
# its bundle: ansible-core finds them there whatever collections_path a
# project's ansible.cfg sets, and anything the user installs into
# ~/.ansible/collections takes precedence.
#
# --download leaves the verified tarballs in <dir> and installs nothing.
#
# When Galaxy cannot be downloaded from, the tarball comes from alai.sh, which
# serves the same files by their sha256. Galaxy went offline on 2026-12-26 over
# a security incident. alai.sh is trusted to have the file, not to vouch for
# it: the pinned sha256 decides, and a file from Galaxy that does not match it
# fails instead of being fetched from elsewhere.
set -euo pipefail

GALAXY_ARTIFACTS="https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/collections/artifacts"
ALAI_ARTIFACTS="https://dl.alai.sh/sha256"
GALAXY_DOWN=false

usage() {
  printf 'usage: %s <site-packages>|--download <dir> <list> [<list>...]\n' "${0##*/}" >&2
  exit 2
}

# --retry-all-errors: Galaxy resets connections mid-handshake now and then
# (curl exit 35), which plain --retry does not count as transient; it killed
# a build on 2026-10-29. The sha256 check in download_verified still guards the
# result.
fetch() {
  curl --proto '=https' --tlsv1.2 -fsSL --connect-timeout 20 --retry 5 --retry-delay 2 --retry-max-time 120 --retry-all-errors \
    "$1" -o "$2"
}

download_verified() {
  local name="$1" version="$2" sha256="$3" dest_dir="$4"
  local artifact="${name/./-}-${version}.tar.gz"
  if [[ "${GALAXY_DOWN}" == false ]] && ! fetch "${GALAXY_ARTIFACTS}/${artifact}" "${dest_dir}/${artifact}"; then
    echo "Galaxy download failed; fetching the pinned sha256 of each collection from alai.sh" >&2
    GALAXY_DOWN=true
  fi
  if [[ "${GALAXY_DOWN}" == true ]]; then
    fetch "${ALAI_ARTIFACTS}/${sha256:0:2}/${sha256}.tar.gz" "${dest_dir}/${artifact}"
  fi
  echo "${sha256}  ${dest_dir}/${artifact}" | sha256sum --check --strict -
}

read_list() {
  local list="$1" dest_dir="$2"
  local name version sha256 extra
  while read -r name version sha256 extra || [[ -n "${name}" ]]; do
    case "${name}" in
      '' | '#'*) continue ;;
      *) ;;
    esac
    if [[ ! "${name}" =~ ^[a-z0-9_]+\.[a-z0-9_]+$ ]] \
      || [[ ! "${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$ ]] \
      || [[ ! "${sha256}" =~ ^[a-f0-9]{64}$ ]] \
      || [[ -n "${extra}" ]]; then
      printf '%s: malformed line: %s %s %s %s\n' "${list}" "${name}" "${version}" "${sha256}" "${extra}" >&2
      exit 1
    fi
    download_verified "${name}" "${version}" "${sha256}" "${dest_dir}"
  done < "${list}"
}

main() {
  local download=false
  if [[ "${1:-}" == --download ]]; then
    download=true
    shift
  fi
  [[ "$#" -ge 2 ]] || usage
  local site="$1"
  shift
  [[ "${download}" == false ]] || mkdir -p "${site}"
  [[ -d "${site}" ]] || { printf '%s is not a directory\n' "${site}" >&2; exit 1; }

  WORK="$(mktemp -d)"
  trap 'rm -rf "${WORK}"' EXIT

  local list
  for list in "$@"; do
    read_list "${list}" "${WORK}"
  done

  local artifacts=("${WORK}"/*.tar.gz)
  [[ -e "${artifacts[0]}" ]] || { echo "no collections listed in: $*" >&2; exit 1; }

  if [[ "${download}" == true ]]; then
    mv "${artifacts[@]}" "${site}/"
    return
  fi

  ANSIBLE_COLLECTIONS_PATH="${site}" ansible-galaxy collection install \
    --offline --collections-path "${site}" "${artifacts[@]}"
}

main "$@"
