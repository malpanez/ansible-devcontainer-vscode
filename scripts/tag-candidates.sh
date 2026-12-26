#!/usr/bin/env bash
# Tag every digest a candidate run tested candidate-<first 12 of the tree>.
#
# ci.yml's candidate mode pushes each image untagged, by digest, and tests that
# digest on every platform. Only once every leg passed does this give it a tag:
# the name of the tree it was built from, which 2d's publish looks up, and
# which keeps cleanup-ghcr.yml (untagged only) from deleting it.
#
# The planned-digest check is build-containers.yml's "Tag the gated digest":
# one source and no --annotation, so buildx pushes the tested index bytes
# unchanged under the tag; anything else would write a new index that nothing
# tested. The dry run (it prints the index plus a newline) proves that for
# every image before the first tag is written, and the read-back after proves
# each tag serves the digest the legs judged. A re-run of the same tree writes
# the same tag again, on that run's digest.
#
# Usage: tag-candidates.sh RECORD
#   RECORD                   tested-digests.json (scripts/tested-digests.py write)
#   GITHUB_REPOSITORY_OWNER  the GHCR namespace
# Exits 1 when a tag would not be the tested digest or does not resolve to it.
# Usage errors, a record without a tree among them, exit 2.
set -euo pipefail
# A docker error inside $(...) must stop the script, not hash an empty answer.
shopt -s inherit_errexit

usage() {
  echo "Usage: GITHUB_REPOSITORY_OWNER=owner $(basename "$0") RECORD" >&2
  exit 2
}

planned_digest() {
  local image="$1" digest="$2" tag="$3" sum
  sum="$(docker buildx imagetools create --dry-run --tag "${image}:${tag}" "${image}@${digest}" \
    | head -c -1 | sha256sum)"
  echo "sha256:${sum%% *}"
}

resolved_digest() {
  local image="$1" tag="$2" sum
  sum="$(docker buildx imagetools inspect --raw "${image}:${tag}" | sha256sum)"
  echo "sha256:${sum%% *}"
}

main() {
  local record="$1" tree tag rows_tsv name digest image planned resolved row
  local -a rows=()

  tree="$(jq -r '.tree // ""' "${record}")"
  if [[ ! "${tree}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "tag-candidates: ${record} names no tree ('${tree}')" >&2
    usage
  fi
  tag="candidate-${tree:0:12}"
  rows_tsv="$(jq -r '.images | to_entries[] | [.key, .value] | @tsv' "${record}")"
  if [[ -z "${rows_tsv}" ]]; then
    echo "No image was built in this run, so none is tagged ${tag}."
    return 0
  fi
  mapfile -t rows <<<"${rows_tsv}"

  for row in "${rows[@]}"; do
    IFS=$'\t' read -r name digest <<<"${row}"
    image="ghcr.io/${GITHUB_REPOSITORY_OWNER}/devcontainer-${name}"
    planned="$(planned_digest "${image}" "${digest}" "${tag}")"
    if [[ "${planned}" != "${digest}" ]]; then
      echo "::error::imagetools would tag a new index ${planned} as ${image}:${tag}, not the tested" \
        "${digest}; no tag was written."
      exit 1
    fi
  done
  for row in "${rows[@]}"; do
    IFS=$'\t' read -r name digest <<<"${row}"
    image="ghcr.io/${GITHUB_REPOSITORY_OWNER}/devcontainer-${name}"
    docker buildx imagetools create --tag "${image}:${tag}" "${image}@${digest}"
  done
  for row in "${rows[@]}"; do
    IFS=$'\t' read -r name digest <<<"${row}"
    image="ghcr.io/${GITHUB_REPOSITORY_OWNER}/devcontainer-${name}"
    resolved="$(resolved_digest "${image}" "${tag}")"
    if [[ "${resolved}" != "${digest}" ]]; then
      echo "::error::${image}:${tag} resolves to ${resolved}, not the tested ${digest}."
      exit 1
    fi
    echo "${image}:${tag} -> ${digest}"
  done
}

if (($# != 1)) || [[ ! -f "${1:-}" || -z "${GITHUB_REPOSITORY_OWNER:-}" ]]; then
  usage
fi
main "$1"
