#!/usr/bin/env bash
# Install the pinned AWS CLI v2 into /usr/local/aws-cli, with aws and
# aws_completer linked into /usr/local/bin.
#
#   install-aws-cli.sh
#
# The only copy of the AWS CLI pin: the terraform-aws and ansible-aws stages
# (devcontainers/terraform/Dockerfile, devcontainers/ansible/Dockerfile) both
# bind-mount and run this script, so the two images cannot drift apart. AWS
# publishes no sha256 manifest, only GPG signatures, so the hash of each
# architecture's zip is pinned below. Renovate bumps the version (the aws-cli
# regex manager in renovate.json) and Renovate Post-Process rewrites both
# hashes with scripts/refresh-tool-pins.py; a version moved without its
# hashes fails the build here.
#
# Runs as root on the target platform, with curl and unzip installed: AWS's
# installer runs the bundled aws to read its version.
set -euo pipefail

# renovate: datasource=github-tags depName=aws/aws-cli
AWS_CLI_VERSION=2.43.7
AWS_CLI_SHA256_X86_64=392c068dbe744158b8d78b799d45ce2cab314718a59c52ca87f1a023351260c7
AWS_CLI_SHA256_AARCH64=823285d1dfb9ed0f1df8a5ac28591a58d574fbf4680df53d74452e9a44937557

main() {
  local dpkg_arch aws_arch aws_sha256
  dpkg_arch="$(dpkg --print-architecture)"
  case "${dpkg_arch}" in
    amd64)
      aws_arch="x86_64"
      aws_sha256="${AWS_CLI_SHA256_X86_64}"
      ;;
    arm64)
      aws_arch="aarch64"
      aws_sha256="${AWS_CLI_SHA256_AARCH64}"
      ;;
    *)
      printf 'Unsupported architecture: %s\n' "${dpkg_arch}" >&2
      exit 1
      ;;
  esac

  WORK="$(mktemp -d)"
  trap 'rm -rf "${WORK}"' EXIT

  curl --proto '=https' --tlsv1.2 -fsSL --retry 5 --retry-delay 2 --retry-max-time 120 \
    "https://awscli.amazonaws.com/awscli-exe-linux-${aws_arch}-${AWS_CLI_VERSION}.zip" \
    -o "${WORK}/awscliv2.zip"
  echo "${aws_sha256}  ${WORK}/awscliv2.zip" | sha256sum --check --strict -
  unzip -q "${WORK}/awscliv2.zip" -d "${WORK}"
  "${WORK}/aws/install" --bin-dir /usr/local/bin --install-dir /usr/local/aws-cli
}

main "$@"
