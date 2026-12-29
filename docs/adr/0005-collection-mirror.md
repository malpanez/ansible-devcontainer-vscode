# ADR-0005: Curated Mirror of the Pinned Ansible Collections

**Status**: Proposed
**Date**: 2026-12-29
**Deciders**: @malpanez
**Tags**: architecture, security

---

## Context

- galaxy.ansible.com has been offline since 2026-12-26 over a [security incident][incident]. Every build that needed a collection failed.
- Since PR #756, the installer fetches each pinned tarball by sha256 from alai.sh when Galaxy fails, and a new version is compared with its Git tag before it is pinned. Builds work again, but they depend on a third party with no commitment to us.
- What a mirror adds is availability: builds keep working when Galaxy and alai.sh are both down. It adds no integrity, because the sha256 pins already give that.
- A sha256 proves that a file has not changed since it was pinned. It does not prove that the file was good that day.

Constraints: CI runs on GitHub-hosted runners, so the mirror must be reachable from the internet. Users build these images without an account. There is one maintainer, and six collection versions are pinned today.

---

## Decision

Keep a copy of every pinned collection in GHCR, as one public package: `ghcr.io/malpanez/ansible-collections`. It is a **curated feed, not a proxy**: only files that passed our checks get in, and nothing is synchronised automatically from Galaxy.

```text
 Galaxy (or alai.sh) --> verify job --> publish job --> GHCR
                         sha256 pin      sha256 again      |
                         Git tag                           v
                         manifests                    builds, by sha256
```

### How files are stored and fetched

- Each collection version is one OCI manifest with the original tarball as its only layer, unmodified. An annotation records the Git commit it was compared with.
- An OCI registry serves a blob by the digest of its content ([specification][oci]), so the pin in `collections*.txt` is also the address:
  `https://ghcr.io/v2/malpanez/ansible-collections/blobs/sha256:<pin>`
- Public GHCR packages can be read [without an account][ghcr-access]. `curl` is enough: one request for an anonymous token and one for the file, which redirects to `pkg-containers.githubusercontent.com`. Measured on 2026-12-29 with a layer of a published image.
- The tag, such as `community.general-13.5.2`, keeps the version from being untagged, which is what cleanups delete. Builds never resolve it, because GHCR tags can be moved. OCI tags do not allow `+`, so a `+` in a version becomes `_`.

### Order of sources

GHCR, then Galaxy, then alai.sh. The installer checks the pinned sha256 whatever the source. A file with the wrong hash stops the build; the next source is not tried.

A pin that is not in the mirror yet is normal, so the installer must move to the next source at once instead of retrying. GHCR answers 403 to the token request when the package does not exist, and 404 when the file does not (measured on 2026-12-29). Other failures keep the current retries.

alai.sh stays as the last source. Without it, no new pin could be built while Galaxy is down.

### Publication workflow

A new workflow with two jobs. It runs when `collections*.txt` changes on `develop`, so the promotion to `main` and the builds from `main` find the file in the mirror.

| Job | Does | Permissions |
| --- | --- | --- |
| `verify` | Downloads each pin that is missing from the mirror, checks its sha256, compares it with the Git tag and checks its manifests | `contents: read` |
| `publish` | Checks the sha256 of each file against the pins again and uploads it | `contents: read`, `packages: write` |

- `publish` does not unpack a tarball or run anything from one.
- Both jobs run on GitHub-hosted runners.
- If a tag already exists with another digest, the job fails instead of overwriting it.
- The upload tool is pinned by version and sha256, and actions by commit.
- `verify` needs a new mode in `scripts/refresh-collection-pins.py`: check the tarball of a pin, from any source, against its sha256, Git tag and manifests. Today the script only accepts a file that Galaxy serves.
- There is no attestation. Nothing would check it: builds trust the sha256 in Git.

### Retention

No job deletes versions from this package: `cleanup-ghcr.yml` works from an explicit list of images, and this package stays out of it. The one exception is a version found to be malicious (see the runbook). GitHub can [restore a deleted version for 30 days][ghcr-delete].

Released images do not need the mirror. Rebuilding a commit from before this change does not use it either.

---

## Security

| Threat | Control | What remains |
| --- | --- | --- |
| Galaxy or alai.sh serves another file | sha256 pin | None for versions already pinned |
| Galaxy is compromised when a version is pinned | Comparison with the Git tag, 14-day wait, review of the PR | The upstream Git repository is compromised too, and nobody notices in 14 days. A tag can also be moved later, so the mirror records the commit that was compared |
| Someone replaces or deletes a file in GHCR | Fetched by digest and checked again | None for integrity. A deleted file, or a tag taken by another file, is an outage of the mirror, and the next source covers it |
| A pull request from a fork publishes to the mirror | GitHub gives its token [read access only][fork-token] | None known |
| Another workflow or branch of this repository writes to the mirror | Push access to the repository, which only the maintainer has | Any job here with `packages: write` could do it. The digest check makes that an outage, not a compromise |
| A malicious tarball attacks the workflow | Only `verify` reads its contents, without extracting it or holding a write token | A bug in Python's `tarfile` or in Git, in a job with read access only |
| A pinned version turns out to be malicious | Remove the pin. The pin files list the only versions allowed | Images already released with it: they need an advisory and a new release |

### Pins taken after the attack

The attack on Galaxy exposed GitHub tokens of its users. According to the third-party [report][lava], Galaxy asked GitHub only for permission to read email addresses and organisation membership, so those tokens should not be able to change a repository or a tag. Two pins were taken from Galaxy after the attack of 2026-12-07 and rely on that: `community.docker` 5.4.1 and `community.general` 13.5.2, pinned on 2026-12-14. So does `amazon.aws` 12.2.0, tagged on 2026-12-09 and pinned on 2026-12-24. All three match their Git tags.

### Against OpenSSF S2C2F

The [Secure Supply Chain Consumption Framework][s2c2f] covers this case:

| Practice | Level | State with this design |
| --- | --- | --- |
| ING-2, keep a local copy of artifacts | L1 | Met by the mirror |
| INV-1, automated inventory | L1 | Partial: the pin files list the collections; whether the SBOMs do is not verified |
| SCA-1, scan for known vulnerabilities | L1 | Not met for collections: no scanner here is known to cover them |
| AUD-3, validate integrity | L2 | Met by the sha256 pins |
| ENF-1, configure package sources securely | L2 | Met by exact pins and offline installation |
| INV-2, incident response plan | L2 | Partial: see the runbook below |
| AUD-1, trace a package to its repository | L3 | Met by the comparison with the Git tag |
| ENF-2, enforce a curated feed | L3 | Partial: Galaxy remains as a fallback |
| ING-4, mirror the source code | L3 | Partial: the tarball is source, without its Git history |

This does not claim an S2C2F level.

---

## Runbook: a pinned collection is reported as compromised

1. Find the pins: `git grep '<namespace.name>' -- 'devcontainers/ansible/collections*.txt'`.
2. Find the affected releases: `git log --format=%h -S<sha256> -- 'devcontainers/ansible/collections*.txt'` gives the commit that added the pin and, if it was replaced, the one that removed it. The affected releases are those in `git tag --contains <added>` that are not in `git tag --contains <removed>`.
3. Compare the file with its Git tag again, with the new mode of `refresh-collection-pins.py`.
4. If it is bad, go back to the last good pin in the Git history and release. That needs no download from Galaxy. Mark the affected releases in their notes.
5. Keep the bad file as evidence outside the public package, then delete it from the mirror. GitHub [does not allow this][ghcr-delete] for a public version with more than 5,000 downloads: ask its support.
6. Do not refresh any pin from Galaxy until its team declares it safe.

---

## Consequences

### Positive

- ✅ Builds of pins already on `develop` do not depend on Galaxy or alai.sh being up
- ✅ The consumer's check does not change: it is the same sha256
- ✅ No server to run

### Negative

- ⚠️ One more workflow with permission to publish
- ⚠️ A new pin is not in the mirror until its pull request is merged, so that pull request still needs Galaxy or alai.sh
- ⚠️ We redistribute third-party code. The tarballs go unmodified, with their licence files

---

## Alternatives Considered

| Alternative | Verdict |
| --- | --- |
| Do nothing: keep Galaxy with alai.sh as fallback | Works today, with nothing to maintain. It fails only when both are down. The mirror is worth its cost only if that risk matters |
| Build each collection from its Git tag, pinned by commit | Depends only on GitHub, which every build needs already, and has no copy to maintain. But the pin would stop being the sha256 of the published file, and the build would run `ansible-galaxy collection build` on each source. Not tested. The first option to study if the mirror proves too much work |
| Pull-through proxy or scheduled sync | Rejected. It copies whatever upstream serves, bad files included |
| Nexus | Rejected here. No official Galaxy format was found, only a [community plugin][nexus]; it also needs a server |
| [Pulp][pulp] or self-hosted Galaxy NG | Rejected. A service to run for a handful of files. Both use `galaxy-importer`, the component that was attacked according to a third-party [report][lava] |
| Tarballs in this Git repository | Works with no service, but binaries grow the history for good |
| GitHub release assets | Works, with the same sha256 check. They would mix with this project's releases, and the download address could not be derived from the pin alone |

---

## Implementation Notes

1. Add the new mode to `refresh-collection-pins.py`, with tests.
2. Check the licence of each collection.
3. Add the workflow. Its first run on `develop` publishes the six current pins, taken from alai.sh if Galaxy is still down.
4. Set the package to public by hand and check an anonymous download.
5. Put GHCR first in `install-collections.sh`, with the 403 and 404 handling above.

### Acceptance criteria

| Control | Must work | Must be refused |
| --- | --- | --- |
| Download | Each pin, with no credentials | A file that does not match its pin |
| Independence | An ansible image build with Galaxy and alai.sh blocked, and `pkg-containers.githubusercontent.com` allowed | - |
| Fallback | A pin missing from the mirror comes from the next source, without retries against GHCR | A file with the wrong hash: no other source is tried |
| Verification | The six current pins | A changed file, an extra file, a missing tag |
| Publication | A new pin merged to `develop` | An existing tag with another digest |

### Not verified

- That GHCR accepts and serves this artifact as described. Only the download of an existing image layer was measured.
- Whether Syft lists Ansible collections in the SBOMs.
- GHCR's rate limits for anonymous downloads, and whether they count towards the 5,000 of a version.
- The licence of each collection. Check them before the first publication.

---

## References

[incident]: https://forum.ansible.com/t/galaxy-ansible-com-currently-down/47041
[lava]: https://lava.security/blog/ansible-galaxy-zero-day-breach
[oci]: https://github.com/opencontainers/distribution-spec/blob/main/spec.md#pulling-blobs
[ghcr-access]: https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility
[ghcr-delete]: https://docs.github.com/en/packages/learn-github-packages/deleting-and-restoring-a-package
[fork-token]: https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#permissions
[s2c2f]: https://github.com/ossf/s2c2f/blob/main/specification/framework.md
[nexus]: https://github.com/l3ender/nexus-repository-ansiblegalaxy
[pulp]: https://pulpproject.org/pulp_ansible/docs/user/guides/collections/

- [Galaxy incident notice][incident] and a [third-party report][lava]
- [OCI distribution specification][oci]
- [OpenSSF S2C2F][s2c2f]
