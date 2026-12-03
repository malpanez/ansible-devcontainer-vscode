# Docker Image Optimization

This document explains the techniques applied to keep devcontainer images as small as possible while remaining fully functional.

## Results

| Stack     | Before (historical) | Now (v2.x, MiB uncompressed, `linux/amd64`) |
| --------- | ------------------- | ------------------------------------------- |
| Ansible   | ~1,050 MB           | 545 MiB                                     |
| Terraform | ~480 MB             | 674 MiB                                     |
| LaTeX     | ~420 MB             | 340 MiB                                     |
| Go        | ~210 MB             | 387 MiB                                     |

The "Before" column is the historical figure this page was written with; the right column is what CI's size gate measured on 2026-11-30 and 2026-12-01 (`.github/image-size-budgets.json` holds the enforced limits). Terraform and Go grew past the old figures because every image now also carries `pre-commit`, `yamllint`, `gh`, a uv-managed Python for them and an upgrade layer; Ansible also carries the side-by-side ansible-core 2.16 env (about 107 MiB).
For context, Microsoft's equivalent devcontainer images range from 1.4–1.8 GB.

---

## Techniques Applied

### 1. Drop Build-Time Packages (Ansible: −400 MB)

The single largest saving. `uv` resolves [manylinux](https://peps.python.org/pep-0513/) binary wheels for all packages declared in `pyproject.toml` — including `ansible`, `cryptography`, `cffi`, `boto3`, and `paramiko`. This means **no C compiler is needed** inside the image.

Removed from the Ansible image:

```
build-essential   (~200 MB with deps)
libffi-dev
libssl-dev
libonig-dev
python3-dev
pkg-config
```

These are not in the final image. The one exception, arm64, is confined to the builder stage: `onigurumacffi` (via `ansible-navigator`) publishes no aarch64 wheel, so `devcontainers/ansible/Dockerfile` installs `gcc`, `libc6-dev`, `libffi-dev` and `libonig-dev` in its `python-builder` stage and copies only `/usr/local` out of it.

### 2. Pin `uv` with Native Installer (All images)

Installing `uv` via `pip install uv` drags in pip's overhead. The image downloads the standalone Rust binary from the GitHub release and verifies its published sha256 (see `devcontainers/base/Dockerfile`), never `curl | sh`:

```dockerfile
# renovate: datasource=github-releases depName=astral-sh/uv
# The pinned value is in devcontainers/base/Dockerfile.
ARG UV_VERSION=x.y.z
```

Benefits:

- Smaller layer (no pip wheel cache)
- Version pinned and tracked by Renovate
- Reproducible across rebuilds

### 3. Multi-Stage Build for Terraform

The `fetch` stage downloads all binaries (terraform, terragrunt, tflint, sops, age) on `$BUILDPLATFORM` and only copies the binaries into the final image. The downloaded archives, checksum files and the `fetch` stage's APT cache never reach the final image; the final stage installs only what the tools need at run time:

```dockerfile
FROM --platform=$BUILDPLATFORM debian:trixie-slim AS fetch
# ... download tools ...

FROM debian:trixie-slim
COPY --from=fetch --link --chmod=0755 /tmp/bin/terraform /usr/local/bin/terraform
```

The `--link` flag allows Docker to reuse the COPY layer independently of the layers before it, improving cache performance.

### 4. Remove Unused Packages

- Terraform fetch stage: removed `xz-utils` — none of the downloads use `.tar.xz` format (terraform=`.zip`, terragrunt=binary, tflint=`.zip`, sops=binary, age=`.tar.gz`)
- LaTeX: `perl` is kept only because Tectonic's font processing requires it

### 5. APT Cache Mounts + Cleanup

All `apt-get` calls use BuildKit cache mounts so the package index is never committed to a layer, and cleanup is always in the same `RUN` to prevent layer bloat:

```dockerfile
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    apt-get update \
    && apt-get install -y --no-install-recommends ... \
    && apt-get autoremove -y --purge \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*
```

### 6. Trim Build Context with `.dockerignore`

Large directories that are never referenced inside a `COPY` instruction are excluded from the build context to reduce transfer time:

```
.git
.github/
.claude/
collections/
docs/
playbooks/
roles/
scripts/
tests/
**/.molecule
**/.pytest_cache
**/__pycache__
```

### 7. No sudo

`NOPASSWD: ALL` became an allowlist of `uv` and `uvx`, and the allowlist went too (1a62ea6): `sudo uvx <package>` runs arbitrary PyPI code as root, so it granted full root anyway. The `sudo` package stayed installed with no rules, a setuid root binary that only answered `sudo: a password is required`, and it is now not installed either. This is a security improvement and about 2 MiB, not a size one, but it follows the principle of minimal surface area. A root shell is `docker exec -u 0` from the host.

### 8. Renovate Annotations for All Tool Versions

Every `ARG TOOL_VERSION=x.y.z` now has a `# renovate:` annotation so Renovate Bot automatically opens PRs when new versions are released:

```dockerfile
# renovate: datasource=github-releases depName=hashicorp/terraform
# The pinned value is in devcontainers/terraform/Dockerfile.
ARG TERRAFORM_VERSION=x.y.z
```

This eliminates version drift without manual tracking.

---

## What Was Not Applied

### Distroless / scratch Base

Distroless images remove the shell, package manager, and most system utilities. This would break:

- DevContainer lifecycle scripts that require `bash`
- `git`, `gh`, and SSH tools needed for daily development
- A package manager for occasional additions at runtime, from a root shell opened on the host (`docker exec -u 0`), since the images carry no `sudo`

The `debian:trixie-slim` base is already minimal (~30 MB). Switching to distroless would save ~25 MB at the cost of making the container non-functional as a dev environment.

### Checksum Manifest for Tectonic

The [tectonic](https://tectonic-typesetting.github.io) project does not publish SHA256 checksum files alongside its release assets, so `devcontainers/latex/Dockerfile` pins a sha256 per release and architecture itself and verifies the download against it. The binary is fetched over HTTPS from the official GitHub releases endpoint.

terraform, terragrunt, tflint, sops and uv are verified against their upstream checksum files. age publishes none either, so its sha256 is pinned in the Dockerfile and passed to `install_age.sh`.
