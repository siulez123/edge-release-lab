# Mapping to the deployment engineering role

This is a review guide, not a claim that every job requirement is fully implemented.

| Responsibility | Code / evidence |
|---|---|
| Python engineering on Linux | `src/edge_release_lab/`, typed interfaces, JSON CLI, POSIX primitives |
| Reproducible packaging | `bundle.py`, normalized USTAR metadata, reproducibility regression test |
| Dependency management | Hashed runtime/development lockfiles, explicit build backend version |
| Signing and integrity | Ed25519 verification before staging, exact signed inventory, malicious archive tests |
| Versioning / staged rollout / rollback | `device.py`, `fleet.py`, bad-canary scenario, offline resume |
| Provisioning | Idempotent state/trust initialization; refuses silent identity or key replacement |
| Platform compatibility | Simulated and probed profiles; exact optional L4T matching |
| Offline diagnostics | Structured bounded export, local event trail, field support runbook |
| CI and build automation | Python matrix, packaging, test artifacts, native ARM64 cross-compilation |
| Containers | Non-root Docker demo with no runtime network requirement |
| systemd and device lifecycle | Reference service and documented service-adapter gap |
| Hardware-in-the-loop | Manual isolated-runner workflow and explicit physical validation plan |
| Failure diagnosis and feedback | Reproducible regression tests and incident runbook |

The strongest bridge from QA automation to this role is the treatment of deployment as a
testable state machine: acceptance criteria, failure injection, durable evidence and a small
blast radius. Hardware, GPU and secure-boot experience must be discussed honestly as areas
to validate and develop, not inferred from passing simulator tests.
