#!/usr/bin/env bash
# What ci.yml builds and checks for one image: its Dockerfile and stage, its
# structure tests, and which Dev Containers checks apply to it.
#
# Every image is devcontainers/<image>/Dockerfile tested with <image>.yaml,
# except the variants, which are a stack plus one layer: ansible-podman, built
# from Dockerfile.podman, and the -aws images, built from the stack's
# Dockerfile with --target <image>. The stack's file holds for them unchanged
# (user, workdir, tools, the bytecode check), so they run it and
# <variant>.yaml for the layer, instead of a copy. terraform and ansible, built
# without a target (their Dockerfile's last stage), also run no-aws.yaml: it
# fails if that last stage ever became an -aws image. ansible and ansible-aws
# also run ansible-legacy.yaml, for the ansible-core 2.16 env that only
# devcontainers/ansible/Dockerfile installs: ansible-podman runs ansible.yaml
# too, so those checks cannot go there.
#
# base_from_run marks the images whose Dockerfile consumes BASE_IMAGE: only
# devcontainers/ansible/Dockerfile does. Dockerfile.podman starts from
# python:3.14-slim-trixie, and the others do not reference it at all, so they
# must not be handed an unconsumed build-arg. template marks the images whose
# stack's devcontainer.json is brought up on them; cli, the images with a Dev
# Containers CLI check at all.
#
# One script for the image job, which checks every image, and the candidate
# build, which builds them as build-containers.yml publishes them: the two
# must agree on the Dockerfile and the stage.
#
# Usage: resolve-image-files.sh IMAGE
# Prints key=value lines, in the form $GITHUB_OUTPUT expects. No image, or more
# than one, exits 2.
set -euo pipefail

usage() {
  echo "Usage: $(basename "$0") IMAGE" >&2
  exit 2
}

main() {
  local image="$1"
  local dockerfile configs target="" base_from_run template cli

  case "${image}" in
    ansible-podman)
      dockerfile=devcontainers/ansible/Dockerfile.podman
      configs="ansible ansible-podman"
      ;;
    ansible-aws)
      dockerfile=devcontainers/ansible/Dockerfile
      target="${image}"
      configs="ansible ansible-legacy ansible-aws"
      ;;
    terraform-aws)
      dockerfile="devcontainers/${image%-aws}/Dockerfile"
      target="${image}"
      configs="${image%-aws} ${image}"
      ;;
    ansible)
      dockerfile=devcontainers/ansible/Dockerfile
      configs="ansible ansible-legacy no-aws"
      ;;
    terraform)
      dockerfile="devcontainers/${image}/Dockerfile"
      configs="${image} no-aws"
      ;;
    *)
      dockerfile="devcontainers/${image}/Dockerfile"
      configs="${image}"
      ;;
  esac
  case "${image}" in
    ansible|ansible-aws)
      base_from_run=true
      ;;
    *)
      base_from_run=false
      ;;
  esac
  case "${image}" in
    ansible|terraform|golang|latex)
      template=true
      cli=true
      ;;
    ansible-podman)
      template=false
      cli=true
      ;;
    *)
      template=false
      cli=false
      ;;
  esac
  printf '%s\n' \
    "dockerfile=${dockerfile}" \
    "target=${target}" \
    "configs=${configs}" \
    "base_from_run=${base_from_run}" \
    "template=${template}" \
    "cli=${cli}"
}

if (($# != 1)) || [[ -z "$1" ]]; then
  usage
fi
main "$1"
