# Design Decisions

### Why not Microsoft's devcontainer images?

Microsoft's universal images ship tools for every possible use case. That's convenient but you pay for it every time you pull.

| Stack            | These images | Microsoft devcontainers | Difference |
| ---------------- | ------------ | ----------------------- | ---------- |
| Ansible / Python | 436 MiB      | ~1.8 GB                 | **≈ –75 %** |
| Terraform        | 669 MiB      | ~1.5 GB                 | **≈ –53 %** |
| Golang           | 376 MiB      | ~1.4 GB                 | **≈ –72 %** |

The sizes here are the uncompressed `linux/amd64` figures CI measures (`.github/image-size-budgets.json` holds the limits it enforces). The Microsoft figures were not re-measured; the percentages convert MiB to MB first.

Each image here includes only what the stack actually needs — a pinned toolchain, `uv` for Python, and nothing else. Pre-built on GHCR so VS Code pulls them directly; no local build step.

A daily CI run (`build-containers.yml`) rebuilds every image from scratch, so OS-level security patches land automatically even when the repository is quiet.

### AI agents inside devcontainers

Giving an AI agent (Claude Code, Copilot, Cursor, etc.) broad file-system and shell permissions on your laptop is a real risk. Running it in a devcontainer reduces that risk. It does not remove it, and these images are not a sandbox for untrusted code.

What the default templates give you:

- **A separate file system.** The agent sees the container and the mounted workspace, not the rest of your home directory.
- **No root.** The user is `vscode`, and the images ship no `sudo`.
- **A disposable toolchain.** Rebuilding the container restores the tools. It does not restore the workspace or the named volumes.

What they do not protect:

- **Your Git and SSH access.** The Dev Containers extension [copies your `.gitconfig`, reuses your host's credential helper, and forwards your SSH agent](https://code.visualstudio.com/remote/advancedcontainers/sharing-git-credentials) if one is running, without any mount. An agent cannot read a key held by the forwarded SSH agent, but it can use it to push or to log in to servers. It can read the HTTPS token your credential helper returns. GPG keys are shared too where the image has `gnupg`, as the base and Ansible images do.
- **Anything else inside the container.** The templates do not restrict outbound traffic. Malicious code or a prompt injection can send out source code, `.secrets/`, cloud logins, and the agent's own credentials. Anthropic gives [the same warning](https://code.claude.com/docs/en/devcontainer) for Claude Code.
- **Your infrastructure.** `terraform apply`, a playbook run, or a `git push` acts on real systems. `git reset` does not undo it.
- **The host, through the workspace.** The workspace is mounted read-write. `initializeCommand` in `devcontainer.json` [runs on the host](https://containers.dev/implementors/json_reference/#lifecycle-scripts), and Git hooks and editor tasks run wherever you next use them. `.git/config` can also name commands for Git to run. Review changes to `.devcontainer/`, `.vscode/`, `.git/hooks/`, and `.git/config`; Git does not track the last two.
- **Untracked files.** `git reset --hard` restores tracked files only.
- **Other projects that use these templates.** Cache volumes such as `uv-cache` have fixed names, so every project that uses a template with that volume shares it. `uv-cache` is in the Ansible, Terraform, and LaTeX templates.

Some variants isolate less:

- `docker-socket` gives the container control of the host's Docker daemon, which is equivalent to root on the host.
- `dind` runs with `--privileged`.
- `podman-host` runs with `--privileged` and as `root`. Rootless Podman maps that to your own user, so treat the agent as having your own access to the host.
- `podman` turns off seccomp, AppArmor, and SELinux separation, unmasks system paths, and adds `/dev/fuse` and `/dev/net/tun`.

Do not run an agent without permission prompts in `docker-socket`, `dind`, or `podman-host`. In the others, do it only with a repository you trust, no production credentials, no SSH agent running on the host, and no host Git credentials. For the last one, the extension has the setting `dev.containers.gitCredentialHelperConfigLocation`, which accepts `none`; its effect has not been tested here.

### Why not distroless or Alpine?

Dev Containers are interactive workstations: developers expect `bash`, package managers, and diagnostics tooling to be available. Distroless or scratch images deliberately omit those layers, which makes them great for production workloads but painful for day-to-day debugging. Alpine’s `musl` libc often breaks prebuilt Python wheels and forces slow source builds—exactly what we are trying to avoid when bootstrapping Ansible or `pre-commit`—so the Python stacks stay on slim Debian (`python:*-slim-trixie`). The Go stack is the exception because it only needs the Go toolchain and busybox utilities, so `golang:1.27-alpine3.24` keeps it lightweight.

That exception has a cost. VS Code's [Linux requirements](https://code.visualstudio.com/docs/remote/linux) support Alpine only as "Alpine Linux 64-bit x86 containers or WSL hosts (3.16+)", for Dev Containers and WSL, and warn that "Extensions installed in the container may not work due to `glibc` dependencies in extension native code." They mark AArch64 as "preview". `devcontainer-golang` is nevertheless published for `linux/amd64` and `linux/arm64`, so on an arm64 host it runs outside what VS Code lists as supported for Alpine; if an extension fails there, use a Debian-based stack.
