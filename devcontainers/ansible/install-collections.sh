#!/usr/bin/env bash
# Install pinned Ansible collections from Galaxy, checksum-verified.
#
#   install-collections.sh <site-packages> <list> [<list>...]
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
set -euo pipefail

GALAXY_ARTIFACTS="https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/collections/artifacts"

usage() {
  printf 'usage: %s <site-packages> <list> [<list>...]\n' "${0##*/}" >&2
  exit 2
}

# --retry-all-errors: Galaxy resets connections mid-handshake now and then
# (curl exit 35), which plain --retry does not count as transient; it killed
# a build on 2026-10-29. The sha256 check below still guards the result.
download_verified() {
  local name="$1" version="$2" sha256="$3" dest_dir="$4"
  local artifact="${name/./-}-${version}.tar.gz"
  curl --proto '=https' --tlsv1.2 -fsSL --retry 5 --retry-delay 2 --retry-max-time 120 --retry-all-errors \
    "${GALAXY_ARTIFACTS}/${artifact}" -o "${dest_dir}/${artifact}"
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
  [[ "$#" -ge 2 ]] || usage
  local site="$1"
  shift
  [[ -d "${site}" ]] || { printf '%s is not a directory\n' "${site}" >&2; exit 1; }

  WORK="$(mktemp -d)"
  trap 'rm -rf "${WORK}"' EXIT

  local list
  for list in "$@"; do
    read_list "${list}" "${WORK}"
  done

  local artifacts=("${WORK}"/*.tar.gz)
  [[ -e "${artifacts[0]}" ]] || { echo "no collections listed in: $*" >&2; exit 1; }

  ANSIBLE_COLLECTIONS_PATH="${site}" ansible-galaxy collection install \
    --offline --collections-path "${site}" "${artifacts[@]}"
}

main "$@"
