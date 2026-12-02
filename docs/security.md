# Security boundaries

This is a portfolio POC, not a security-certified updater.

| Threat | Control in this project | Residual risk |
|---|---|---|
| Corrupt or malicious transport | Signature and exact per-file hash inventory checked locally | No authenticated transport or download resumption |
| Archive traversal / symlink attack | Strict regular-file allowlist; never extractall | Trusted local administrator must protect device directories |
| Old release replay | Monotonic committed sequence | Local state can be rewritten by a privileged attacker |
| Bad but correctly signed application | Readiness timeout, rollback, previous-tree re-hash and canary halt | Signed code can have external side effects; readiness is not a sandbox |
| Wrong platform release | OS, architecture, optional exact L4T gate | No GPU/driver ABI probing or model correctness checks |
| Concurrent updates | Per-device nonblocking flock | No fleet-wide lock or multi-controller consensus |
| Secret leakage in support report | Allowlisted fields and events; sanitized health environment | Device labels and version history remain operational metadata |
| Signing key exposure | Keys created with mode 0600, never stored in Git or CI artifacts | Raw unencrypted lab keys; production needs HSM/KMS and rotation |
| Dependency drift | Exact versions and hashed Python lockfiles | OS base images and apt packages are not hermetically pinned |

The updater, trust key, profile, state and application trees must be writable only by a
trusted deployment account. An application account should have read/execute access only.
The unprivileged local demo uses one account for convenience and does not enforce that
production privilege separation. Signed readiness code runs with the updater's user
permissions. The timeout kills that process group. A child that starts its own session can
still outlive the check. Do not run unknown signed payloads as root.

Excluded capabilities: secure boot provisioning, hardware attestation, hardware fingerprint
binding, license enforcement, firmware flashing, rootfs A/B, remote enrollment, key revocation,
signed metadata expiry, secure time, telemetry encryption, and penetration-test certification.

No secrets are required by the normal GitHub Actions workflow. Signing keys in CI are
ephemeral test keys. Uploaded artifacts are explicitly allowlisted; never upload `.lab/`
recursively. Fork pull requests run only on GitHub-hosted runners. The optional physical
hardware workflow is manual, default-branch only, and must use a protected environment and
isolated runner before it is enabled.

The demo produces keys under `.lab/`, which Git ignores. Avoid placing real credentials
inside a payload: signed files provide authenticity and integrity, not confidentiality.

References:

- [Cryptography Ed25519 documentation](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/)
- [NVIDIA application/system update mechanisms](https://docs.nvidia.com/jetson/archives/r36.4/DeveloperGuide/SD/SoftwarePackagesAndTheUpdateMechanism.html)
