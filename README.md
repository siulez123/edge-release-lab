# Edge Release Lab

[![CI](https://github.com/siulez123/edge-release-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/siulez123/edge-release-lab/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**Signed application releases. Verified activation. Automatic rollback. Offline diagnostics.**

A working release-engineering portfolio POC by **José Ferreira**. It demonstrates how to turn
an application directory into a deterministic, signed package, deliver it to an intermittently
connected edge fleet, and contain a bad release before it reaches the rest of the devices.

Built around the deployment and reliability challenges described in the
[Zero Industries Senior Deployment Engineer role](https://www.zeroindustries.eu/careers/senior-deployment-engineer/).
Independent project; no affiliation, proprietary code, navigation software, or company branding.

## Try it in two minutes

Linux or macOS, Python 3.11–3.13. Windows users: use WSL2. Internet is required for dependency
installation; the demo and all release verification run without a network connection.

```bash
git clone https://github.com/siulez123/edge-release-lab.git
cd edge-release-lab
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements-dev.lock
pip install --no-build-isolation --no-deps -e .
edge-lab demo --workdir .lab/demo
```

Open `.lab/demo/report.html` in your browser. The command runs **13 checked scenarios** and
creates a self-contained HTML report, JSON evidence, signed bundles and device event logs.
Use a new directory for another run, such as `--workdir .lab/demo-2`; existing evidence is not erased.

Expected final CLI output includes `"status": "passed"` and `"scenarios": 13`.
See a [checked-in sample report](docs/demo-report.html) (download/open it to render the HTML)
and the [machine-readable scenario evidence](docs/demo-report.json). Each demo run generates
new disposable keys, so its bundle hash differs between runs; two builds with the same inputs
and key are byte-identical.

## What the demo actually proves

| Scenario | Observable result |
|---|---|
| Build the same source twice | Identical SHA-256 for the complete signed bundle |
| Deploy a valid release | Signature and each file verified before activation |
| Retry the same release | Existing content and readiness rechecked; no reinstall |
| Modify a payload byte | Rejected before activation |
| Canary fails readiness | Previous release restored; other devices untouched |
| A fleet device is offline | Explicit pending result, not a false success |
| Retry after reconnecting | Updated devices stay unchanged; pending device updates |
| Replay an older release | Rejected by committed sequence high-water mark |
| Process dies during activation/commit | Tested separately: next recovery restores previous commit |

The device's readiness contract is a signed `health.py` program with a timeout and exit-code
check. This runs a real subprocess that can import payload modules; those modules cannot shadow
the standard library, and the timeout kills the process group. It is an application preflight,
not proof that a long-lived service or GPU workload is healthy.

## Architecture

```mermaid
flowchart TD
    A[Application source] --> B[Deterministic bundle and Ed25519 signature]
    B --> C[Offline verification and compatibility gate]
    C --> D[Stage release and persist journal]
    D --> E[Atomic activation and readiness check]
    E -->|Healthy| F[Commit and promote next device]
    E -->|Failure or interrupted transaction| G[Restore previous committed release]
    G --> H[Halt campaign and collect diagnostics]
```

The deployment unit is an **application directory**, not a boot partition. Each device stores a
pinned public key, an explicit platform profile, content-addressed release directories, an
atomic `current` symlink, a durable transaction journal, and structured events. A per-device
POSIX lock prevents concurrent operations. Signature validation uses the established
`cryptography` Ed25519 implementation.

## Engineering coverage

| Area | Implemented evidence | Boundary |
|---|---|---|
| Python / Linux | CLI, POSIX locking, atomic writes, fsync, subprocess readiness | Requires a local POSIX filesystem |
| Signing / integrity | Ed25519 manifest, SHA-256 inventory, pinned public key | Demo keys; no HSM, key rotation or revocation protocol |
| Reproducibility | Sorted uncompressed archive, normalized metadata, hashed dependency locks | Not a hermetic OS image or bit-identical build across compilers |
| Release campaigns | Canary gate, fail-stop behavior, offline deferral, safe retry | Local inventory simulates connectivity; no network transport |
| Device compatibility | Architecture / OS / exact optional L4T match | Simulated profiles by default; no CUDA ABI verification |
| Recovery | Rollback, interrupted-update journal recovery, monotonic release sequence | Application-level only; no bootloader/rootfs A/B update |
| Diagnostics | Rotated event log, bounded export, version, profile, disk space, trust-key hash | Local JSON export; no central telemetry service |
| CI / packaging | Python test matrix, lint, wheel, demo artifacts, Docker smoke | See Actions for actual run status |
| Native ARM64 | C++ cross-build, binary reproducibility check, QEMU execution | CPU smoke test only; not Jetson hardware validation |
| Hardware validation | Manual trusted-runner workflow and test plan | Requires a real Jetson; not run as part of this POC |

Hardware identity attestation, license enforcement, secure boot and remote secret provisioning
are **not implemented**. The profile's device ID is an inventory label, not an attested identity.
The [threat model](docs/security.md) and [hardware plan](docs/jetson-validation.md) explain the gaps.

## Use the individual commands

```bash
edge-lab keygen --out .lab/keys
edge-lab build --source examples/payload --key .lab/keys/signing.key \
  --version 1.0.0 --sequence 1 --out .lab/telemetry.bundle
edge-lab verify --bundle .lab/telemetry.bundle --public-key .lab/keys/release.pub
edge-lab provision --device .lab/device --profile examples/device-profile.json \
  --public-key .lab/keys/release.pub
edge-lab install --device .lab/device --bundle .lab/telemetry.bundle
edge-lab status --device .lab/device
edge-lab diagnostics --device .lab/device --out .lab/support.json
```

Use `--arch aarch64 --l4t 36.4.0` when building to require that exact profile. `36.4.0` is a
fixture, not a recommendation for a current JetPack release. `--arch portable` describes
the included Python payload; it does not make arbitrary native binaries portable.

For a physical Linux host, `edge-lab probe --device-id lab-01 > profile.json` collects the
architecture and L4T marker. Provisioning and installation reject a non-simulated profile
that does not match the host. This does not attest hardware identity.

CLI exit codes: **0** successful operation, **2** failure/rejection/rollback/halted campaign,
**3** campaign has offline devices outstanding. All command output is JSON. Example inventory
paths are relative to the inventory file, so the same campaign can be moved between lab hosts.

## Verify locally

```bash
ruff check .
ruff format --check .
pytest --cov=edge_release_lab --cov-report=term-missing
python -m build --no-isolation
```

```bash
# Containerized demo; generated files stay inside this disposable container.
docker build -t edge-release-lab .
docker run --rm --network none edge-release-lab
```

For the optional native example, see [native/README.md](native/README.md).

## Reviewer's route

1. Run the demo and inspect the report (2 minutes).
2. Read [the transaction design](docs/design.md) and `src/edge_release_lab/device.py` (5 minutes).
3. Inspect the process-death, archive attack and fleet tests (5 minutes).
4. Discuss [production tradeoffs](docs/security.md), [field support](docs/runbook.md) and
   [real Jetson validation](docs/jetson-validation.md).

[Interview walkthrough](docs/interview-guide.md) · [Requirement mapping](docs/role-mapping.md)

## Authorship and scope

This portfolio project was developed with AI assistance. Its value is in the executable
failure cases, explicit engineering decisions, and honest validation boundaries. It does
not claim prior professional Jetson deployment experience or production certification.

MIT licensed. Copyright © 2026 José Ferreira.
