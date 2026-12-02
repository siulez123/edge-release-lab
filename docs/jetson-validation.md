# Moving from simulator to a real Jetson

**No physical Jetson/GPU validation has been performed for this repository's initial POC.**
The ARM64 CI job only cross-compiles and runs a CPU probe under QEMU. It cannot verify CUDA,
drivers, camera interfaces, thermals, boot configuration or power-loss behavior.

## First hardware validation session

1. Use an isolated non-production Jetson with a known-good recovery image and serial console.
2. Record board/module, carrier revision, boot medium, JetPack/L4T, kernel, CUDA and driver
   package versions. Compare with NVIDIA's compatibility documentation for that exact BSP.
3. Run `edge-lab probe --device-id jetson-lab-01` and confirm the reported architecture and
   `/etc/nv_tegra_release` value against the recorded inventory.
4. Install the POC with Python 3.11 or 3.12. Ubuntu 22.04 on JetPack 6 often exposes only
   Python 3.10 as `python3`, and this project will not install there. Run the tests and the
   local demo as an unprivileged user.
5. Build/run the native probe on real ARM64; then add a separate GPU readiness fixture that
   checks the intended CUDA runtime and an innocuous known workload.
6. Add a service-manager adapter and verify a running service across restart and rollback.
7. Measure update duration, free-space headroom, CPU/memory load and thermal behavior.
8. Exercise process kills, full disk, partial delivery, disconnected network and finally
   controlled power cuts at each transaction boundary using expendable media.

Record actual results, logs and limitations; do not mark a simulated profile as hardware
evidence. The optional `hardware-lab.yml` workflow runs only when manually dispatched on
`main`, using a self-hosted runner labelled `jetson-lab`. Before using it, configure the
`hardware-lab` GitHub environment with required reviewer approval and branch restrictions,
and isolate the runner from production networks and credentials. Do not connect it to a
public fork-triggered job.

## systemd integration example

`deploy/edge-demo.service` is a hardened **reference unit**, not installed by the demo.
Use a dedicated `edge-demo` service account. Place the verified device tree at
`/var/lib/edge-release-lab`, owned by a separate trusted deployment account, readable by the
service account and not writable by it. Review permissions before starting the unit.

The POC updater does not call systemctl. A future production service adapter should restart
inside the transaction, poll meaningful readiness with a deadline, commit only after an
observation window, and restart/verify the restored service on failure. Simply changing
`current` does not change a process already running the previous code.

## System updates are a separate problem

Do not treat this application-directory transaction as a Jetson firmware update. BSP,
bootloader, rootfs, CUDA and driver updates require a vendor-supported strategy and their
own recovery/compatibility matrix. Start with NVIDIA's documentation for the **installed**
L4T release:

- [Software packages and updates (r36.4 reference)](https://docs.nvidia.com/jetson/archives/r36.4/DeveloperGuide/SD/SoftwarePackagesAndTheUpdateMechanism.html)
- [Bootloader update and redundancy (r36.4 reference)](https://docs.nvidia.com/jetson/archives/r36.4/DeveloperGuide/SD/Bootloader/UpdateAndRedundancy.html)

## Production backlog

| Priority | Deliverable | Acceptance evidence |
|---|---|---|
| 1 | Service lifecycle adapter | Running-service rollback with readiness/liveness evidence |
| 1 | Actual GPU/platform matrix | Recorded results on approved Jetson/JetPack combinations |
| 1 | Privilege separation | Application cannot modify updater, trust, state or signed release trees |
| 1 | Managed trust lifecycle | Hardware-backed signer, rotation, revocation and recovery drill |
| 2 | Authenticated remote transport | mTLS enrollment, resumable download and partial-file rejection |
| 2 | Update policy | Metadata expiry, secure time, signed targeting and campaign authorization |
| 2 | Persistent storage controls | Quotas, logs rotation, retained-release garbage collection |
| 2 | Hardware identity / licensing | Attested identity and reviewed offline entitlement lifecycle |
