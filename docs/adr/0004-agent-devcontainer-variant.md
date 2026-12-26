# ADR-0004: Dev Container Variant for AI Agents

**Status**: Proposed
**Date**: 2026-12-26
**Deciders**: @malpanez
**Tags**: architecture, security

---

## Context

The templates are used to run AI agents, but nothing in them is designed for that:

- outbound traffic is unrestricted;
- the Dev Containers extension forwards the host's Git credentials and SSH agent ([VS Code docs][vscode-git]);
- the workspace is mounted read-write, including files that later run on the host, such as `initializeCommand` ([spec][spec]) and Git hooks;
- cache volumes have fixed names and are shared between projects;
- no agent is installed, so users install their own, usually unpinned.

The threat is an agent that follows malicious instructions from a repository, a dependency or a web page while permission prompts are off.

Constraints:

- the images have no `sudo`, on purpose;
- everything is pinned and verified, and pinned third-party releases wait 14 days, with documented exceptions such as urgent security fixes;
- maintenance is already the project's main cost, and each published variant adds a build, a scan, a size budget, tests and a release;
- VS Code and Zed are both targets of this variant. Zed is not tested or documented in this repository today.

---

## Decision

Proposed: a **template-only pilot for Terraform**. It uses Docker Compose with two services and publishes no new image. Ansible follows only if the pilot meets the acceptance criteria.

```text
            internal network (no route out)        normal network
  agent  ------------------------------->  proxy  ----------------> allowed hosts
  terraform image + Claude Code            hostname allowlist
```

| Part | Design |
| --- | --- |
| Image | A short Dockerfile in the template, `FROM` the published Terraform image by version and digest, built on the user's machine |
| Claude Code | Native binary at a fixed version, with a SHA-256 per architecture in the Dockerfile. Whoever bumps the pin first checks the manifest's GPG signature. `DISABLE_UPDATES` blocks background and manual updates |
| Egress | The agent is only on an `internal: true` network whose IPv4 and IPv6 gateway modes are `isolated`. Without `isolated`, the agent can reach services listening on the host ([Docker docs][gateway]). A proxy container is the only way out and allows `CONNECT` to listed hostnames on port 443 only |
| Proxy image | Pinned by version and digest, at least 14 days old. The software is chosen in the pilot |
| Privileges | User `vscode`, `cap_drop: ALL`, `no-new-privileges`, no Docker socket, no added capabilities |
| Allowlist | The proxy reads its own read-only mount. The agent can see the source under `.devcontainer/` but cannot change it or reach the proxy's copy |
| Control files | The Compose file, Dockerfile and allowlist source are in `.devcontainer/`. It is mounted read-only in the agent container, because an edit there would take effect on the next rebuild |
| Credentials | None from the host. Claude Code logs in inside the container |
| State | `~/.claude` and caches in volumes named with `${devcontainerId}`, so projects do not share them. The variable works in `mounts` in `devcontainer.json`, not in the Compose file, so the strict mode starts the container with the Dev Container CLI |
| Workspace | A dedicated clone, not the developer's main checkout |
| Permission prompts | On by default. Skipping them is the user's explicit choice |

### Initial allowlist

- **Claude Code:** `api.anthropic.com`, `claude.ai`, `platform.claude.com`. The docs list more hosts for optional features and extra telemetry ([network configuration][network]); they stay blocked.
- **Terraform:** `registry.terraform.io`, `releases.hashicorp.com`.
- **Git, modules and pre-commit:** `github.com` and the hosts its release downloads redirect to, `pypi.org`, `files.pythonhosted.org`.

The exact list has to be measured from the proxy's log during the pilot. Cloud provider APIs are not on it.

### What the agent can and cannot do

- **Can:** edit, `terraform init`, `validate`, `fmt`, `test` with mocks, `tflint`, `pre-commit`, commit.
- **Cannot:** `plan` or `apply` against real infrastructure, push with your credentials, SSH anywhere, build containers. A person or CI does that after review.
- **For Ansible later:** lint and syntax checks work. Playbooks against hosts and Molecule with Docker do not.

---

## Rationale

- **Enforcement sits outside the agent's container**, so the agent container needs neither `sudo` nor `NET_ADMIN`.
- **The proxy decides by hostname on each connection**, so it does not depend on IP addresses resolved once at start.
- **No published image** means no extra CI matrix entry, and the fast Claude Code release cycle does not cause releases here. It also avoids redistributing Anthropic's binary, whose terms have not been checked.

### Limits of this design

It reduces exfiltration. It does not prevent it:

- an allowed host that accepts uploads is a way out. `github.com` and `api.anthropic.com` both accept them with an attacker's own credentials;
- the proxy does not decrypt TLS, so it cannot see what is sent to an allowed host, or which site is requested on a host that serves many;
- the agent's own login is readable by anything that runs as `vscode`;
- the clone's `.git/config`, `.git/hooks/` and `.vscode/` stay writable. Do not run Git or open tasks in that clone on the host. Fetch from it into another checkout and review there;
- containers share the host's kernel. Untrusted code belongs in a VM;
- **attaching VS Code can bring the Git credentials and SSH agent back.** The documentation page describes no switch. The extension (0.491.0) does have the user settings `dev.containers.copyGitConfig`, `dev.containers.gitCredentialHelperConfigLocation` (accepts `none`), `dev.containers.dockerCredentialHelper`, `dev.containers.mountWaylandSocket` and `dev.containers.forwardWSLServices`. A template cannot set them for the user: their scope is the machine or the application. No setting specific to the SSH agent was found. Until they are tested, the strict mode is to run the agent from a terminal with no SSH agent and no editor attached.

Zed may allow a strict mode with the editor attached. In Zed 1.33.0, its container code (`crates/dev_container` and `crates/remote/src/transport/docker.rs`) has no reference to `SSH_AUTH_SOCK` or to copying `.gitconfig`. If the container cannot download Zed's server, Zed downloads it on the host and uploads it. This was read in the source, not tested.

---

## Consequences

### Positive

- ✅ A concrete, testable claim to replace "safe by design"
- ✅ No new published image
- ✅ The base images and existing templates do not change

### Negative

- ⚠️ The first start builds an image and downloads a binary of about 305 MB on amd64 or 328 MB on arm64
- ⚠️ Compose and a proxy are harder to debug than a single container
- ⚠️ Tools that ignore proxy variables fail
- ⚠️ The allowlist needs upkeep

---

## Alternatives Considered

| Alternative | For | Against | Verdict |
| --- | --- | --- | --- |
| Documentation only | No upkeep | Leaves egress and credentials open | Done now; the fallback if the pilot fails |
| Anthropic's [Dev Container Feature][feature] | One line, official | Installs the latest release and leaves auto-update on; does not restrict egress. Zed has an open report of Features being ignored ([#56608][zed-features], not re-tested on 1.33.0) | Rejected: breaks the pinning rule |
| Anthropic's [reference firewall][firewall] | Known example | Needs `sudo`, `NET_ADMIN` and `NET_RAW`. Allows SSH and DNS to any address and all traffic to the gateway's /24, and resolves domains once | Rejected |
| Claude Code's [own sandbox][sandbox] | No extra container | Covers shell commands, not the whole process. Can need a weaker mode in unprivileged containers. The docs say it "isn't a security boundary" | Possible second layer |
| [Docker Sandboxes][sbx] | A microVM with its own kernel, so stronger isolation | Another tool to install; not a `devcontainer.json` workflow. Not tested with these images | Recommended for untrusted code |
| Published `-agent` images | Fast start | A build, scan and release per stack, plus redistribution terms | Reconsider if people use the pilot |

---

## Implementation Notes

### Decisions taken for the pilot (2026-12-26)

1. **Credentials.** No SSH agent and no cloud credentials. Allowing them makes the agent able to change real infrastructure.
2. **Workspace.** A dedicated clone, reviewed before merging. Mounting the main checkout is more convenient but exposes its Git hooks and configuration.
3. **Claude Code version.** The pilot starts on 2.1.346, the newest release at least 14 days old on 2026-12-26. The `stable` channel was at 2.1.352, 9 days old.

### Acceptance criteria

Run on a temporary VM or in CI, on amd64 and arm64. Each control has a case that must fail:

| Control | Must work | Must be refused |
| --- | --- | --- |
| Egress | `terraform init` through the proxy | `https://example.com` through the proxy; any direct connection with the proxy variables unset; `CONNECT` to an allowed host on port 22; `CONNECT` to an IP address; plain HTTP to an allowed host |
| DNS | Internal service names | Resolving an external name from the agent container |
| Host and LAN | - | Connecting to a listener bound to `0.0.0.0` on the host, through the subnet's first address, `host.docker.internal` and the host's LAN address |
| Control files | The proxy reads the allowlist | The agent writing anything under `.devcontainer/`, or changing the proxy's running copy |
| Privileges | Normal work as `vscode` | `CapBnd` other than zero or `NoNewPrivs` other than 1 in `/proc/self/status`; finding a Docker socket |
| Credentials | Claude Code login survives a rebuild | `ssh-add -l`, `git credential fill`, `~/.gitconfig` or `~/.docker/config.json` exposing anything from the host, from a terminal with no editor attached |
| Install | The pinned version runs | A build with a wrong SHA-256; a background update and `claude update`, both with `downloads.claude.ai` temporarily allowed, so that `DISABLE_UPDATES` is what refuses them |
| State | Volumes survive a rebuild | A second project in a folder with the same name seeing the first one's volumes |

For the credentials check, the host must have an SSH agent with a test key, a credential helper with a test token and a Docker login. Run it again with VS Code and with Zed attached and record the result: a leak there is documented as a limit, and the strict mode stays terminal-only. The Terraform image has no `gnupg`, so a GPG check belongs to a later Ansible variant. For the host check, it must have a listener running. Repeat the egress check with each editor attached, since an editor may offer its own way out, such as opening URLs on the host.

Before accepting the variant, run these checks against today's Terraform template too. It must fail the egress, DNS, host, control files, privileges, credentials and state checks, or the test proves nothing. For credentials, that means with VS Code attached.

### Pilot steps

1. Write the checks and see them fail on the current template.
2. Add the template and make them pass.
3. Open it in VS Code and in Zed, and record what works.
4. Use it on one real repository for two weeks, then accept, change or drop it.

### Not verified

- That the `isolated` gateway mode works on Docker Desktop, and which Docker Engine version to require. Before 23.0.11, 25.0.5 and 26.0.0, internal networks also forwarded DNS queries outside ([CVE-2024-29018][dns]).
- That the extension settings above stop the forwarding.
- That VS Code can install its server and extensions, and Zed its server, with egress restricted.
- That Zed opens this Compose setup. Its source has Compose support, but it was not run.
- That Zed on Windows opens a dev container for a repository inside WSL. Its dev container docs do not mention WSL.
- That Zed forwards no host credentials, and that its extensions, which also install on the local Zed, are acceptable.
- That the Dev Container CLI, VS Code and Zed apply `mounts` and `${devcontainerId}` to a Compose setup.
- That editors can attach to a container with `cap_drop: ALL`.
- Podman support.
- Claude Code's redistribution terms.
- Every host the tools need; the allowlist above is a starting point.

---

## References

- [VS Code: sharing Git credentials][vscode-git]
- [Dev Container specification: lifecycle scripts][spec]
- [Claude Code: dev containers][cc-devcontainer]
- [Claude Code: setup and binary verification][cc-setup]
- [Compose: networks][compose]

[vscode-git]: https://code.visualstudio.com/remote/advancedcontainers/sharing-git-credentials
[spec]: https://containers.dev/implementors/json_reference/#lifecycle-scripts
[cc-devcontainer]: https://code.claude.com/docs/en/devcontainer
[cc-setup]: https://code.claude.com/docs/en/setup
[compose]: https://docs.docker.com/reference/compose-file/networks/
[gateway]: https://docs.docker.com/engine/network/port-publishing/#gateway-modes
[dns]: https://github.com/advisories/GHSA-mq39-4gv4-mvpx
[network]: https://code.claude.com/docs/en/network-config
[feature]: https://github.com/anthropics/devcontainer-features/tree/main/src/claude-code
[firewall]: https://github.com/anthropics/claude-code/blob/main/.devcontainer/init-firewall.sh
[sandbox]: https://code.claude.com/docs/en/sandboxing
[sbx]: https://www.docker.com/blog/docker-sandboxes-vs-containers/
[zed-features]: https://github.com/zed-industries/zed/issues/56608

---

## Changelog

| Date | Author | Change |
|------|--------|--------|
| 2026-12-26 | @malpanez | Proposed |
