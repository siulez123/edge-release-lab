# Interview walkthrough

## A concise introduction

> My background is QA automation and release verification. I built this POC to demonstrate
> how I approach deployment reliability: signed artifacts, explicit compatibility gates,
> canary acceptance, rollback and reproducible failure cases. The core runs locally and
> offline. The hardware-specific integration is documented separately and still needs
> validation on a real Jetson.

Use this wording only after running the project and understanding the code. The repository
openly records AI assistance; be ready to explain the decisions and modify a test yourself.

## Five-minute demo

1. Run `edge-lab demo --workdir .lab/interview`.
2. Open `.lab/interview/report.html` and point out the tampered-package rejection.
3. Open `failed-campaign.json`: canary rolled back; the other devices were not attempted.
4. Compare `campaign.json` with `resumed-campaign.json`: offline deferral then completion.
5. Run `pytest -q tests/test_device.py -k real_process_death` and explain the journal commit point.

## Questions worth preparing

**Why sign the manifest?** It binds product, version, sequence, target constraints and each
file's digest/size/mode. A signature over metadata alone without payload hashes would not
protect application content. The verifier trusts a provisioned public key, never a key
supplied by the untrusted bundle.

**What happens if power fails after activation?** The journal remains. Recovery restores the
previous commit. Process-death tests exercise this behavior; actual physical power-loss
testing is still required before claiming hardware durability.

**Does a signed application mean it is safe?** No. It authenticates the release authority.
A signed regression can still break things. Readiness, compatibility, staged rollout,
privilege separation and observation all matter.

**Why can automatic rollback lower the version but a replay cannot?** A failed candidate is
not committed. Recovery restores the previous committed state. After success, any different
manifest needs a higher sequence. A deliberate code rollback is repackaged as a new release.

**What if the failed release corrupts the previous files?** Rollback is not reported healthy
until the previous tree matches the manifest stored at stage time and its readiness check
passes. A hash or readiness failure is `rollback_unhealthy`, and the campaign stops. A crash
is a different event (`interrupted_update_recovered`); a readiness failure is not recorded
as a crash.

**What if the canary is offline?** The gate has not passed, so promotion halts. An offline
non-canary is deferred and the campaign remains incomplete.

**What would you implement next?** A real service-manager adapter, a Jetson/GPU compatibility
test matrix, hardware-backed signing and managed key rotation, then authenticated resumable
transport. Evaluate established device update frameworks for production use.

**Is the build fully hermetic?** The signed application package is reproducible for identical
inputs and key. Python dependencies have versions and hashes. Docker OS layers and apt
toolchains are not fully pinned; cross-compiler versions are not guaranteed identical across
time. Distinguish these claims rather than calling everything reproducible.

## Candidate note (not sent)

> I prepared Edge Release Lab as a practical example for this role. It includes signed
> application packages, staged deployment, rollback, offline diagnostics and automated
> failure testing. It reflects my QA automation approach to release reliability. The README
> includes a short demo and clearly separates tested behavior from the remaining Jetson
> hardware integration.

Repository: https://github.com/siulez123/edge-release-lab
