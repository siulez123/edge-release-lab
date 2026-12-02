# Design and transaction semantics

## Trust and data flow

The release operator holds the signing key. Devices only receive the public key during trusted
provisioning. A transport (USB, a support laptop, or a future authenticated download client)
delivers a bundle as untrusted bytes. The verifier reads at most 16 MiB once, checks archive
members without extracting them, verifies the signature over the exact manifest bytes, validates
the schema, requires the exact signed inventory, and checks every payload hash and size.
Installation consumes those verified bytes, preventing a bundle-file replacement between
verification and staging from changing the installed content.

The archive format is deliberately small: uncompressed USTAR with `manifest.json`,
`manifest.sig`, and regular files under `payload/`. No symlinks, hard links, device nodes,
absolute paths, parent traversal, duplicate members, or unlisted files. A 4 MiB per-file limit
and 128-file limit keep this POC bounded. Real models and large artifacts need a streamed,
quota-aware format and a mature update framework rather than simply removing these bounds.

## State transitions

1. Acquire the per-device lock and recover any incomplete prior transaction.
2. Verify signature, inventory, platform constraints and sequence policy.
3. Write and fsync the candidate tree, store the exact manifest bytes beside it, then rename the tree into `releases/<manifest-sha256>`.
4. Persist `journal.json` containing previous and candidate state.
5. Atomically replace the `current` symlink; fsync its parent directory.
6. Run signed `health.py` in the candidate directory with a bounded timeout. Isolated Python can import payload modules; the payload directory is appended to `sys.path` so it cannot shadow the standard library. The timeout kills the process group.
7. On success, persist the new state, remove the journal, and fsync the directory.
8. On readiness failure, restore the previous pointer and state. This path is not recorded as a crash. Re-hash the previous tree against the manifest stored at stage time, then run its readiness check.

**Commit point:** durable journal deletion. An interruption before it conservatively restores
the previous version, including an interruption after writing the new state. This avoids
guessing whether the candidate completed acceptance. Recovery is idempotent and runs before
every installation; `edge-lab recover` also invokes it explicitly. `status` is read-only and
reports `recovery_required` rather than concealing an interrupted transaction.

If the very first release fails, recovery restores an empty state with no current symlink.
If the previous release fails its hash check or its readiness check after rollback, the command
reports `rollback_unhealthy` and the campaign stops; restoring a pointer is not labelled healthy.
Incomplete `.stage-*` directories left by a killed process are removed on the next locked
install or recover. Committed and failed release directories are kept.
Recovery after a process crash restores files/state, but does not itself run readiness. Run
an idempotent install of the known-good bundle to verify it before resuming service.

## Crash durability is not universal

Tests terminate a child process without cleanup after activation and after the candidate state
write. They prove journal recovery for those process-death cases. They do not prove power-loss
safety for every filesystem, storage controller or disk cache. No root filesystem is updated,
no database migration is reversed, and no external side effect is rolled back. All transaction
paths must remain on the same local POSIX filesystem. NFS and shared writable device roots
are outside the supported model.

The POC does not restart a long-lived service when the symlink changes. `health.py` is a
preflight/readiness contract, not a service-manager adapter. The systemd unit is a separate
integration example. A production adapter needs stop/start, repeated liveness checks, an
observation window, and restart verification after rollback within this transaction.

## Sequence policy

Release version is a display label; the positive integer sequence is the ordering authority.
A new manifest must have a higher sequence than the committed release. Identical manifests
are permitted as retries, but their staged bytes and readiness are checked again. A failed
candidate does not advance the counter. Automatic transaction rollback is permitted only to
the previous committed state. To ship old application code intentionally, rebuild it with a
new sequence after review. No arbitrary `--force-downgrade` switch is provided.

This counter lives in administrator-controlled local state. It is not a TPM-backed rollback
ratchet and cannot resist an attacker who can rewrite the device root.

## Fleet and offline behavior

Inventory order selects canaries. The first N devices form the canary group; every one must
succeed before promotion. An offline canary halts the campaign. Offline non-canaries remain
deferred. Any failure halts further devices, including failures later in the fleet wave.
Already successful devices stay on the new release; there is no distributed fleet rollback.

The inventory `online` field is an explicit simulation input. Installation itself needs no
network connection. Re-running a campaign is the resume mechanism: device committed state,
not an optimistic central report, determines which installations are no-ops. The JSON report
is rewritten after every result. Concurrent controllers and campaign scheduling are not
implemented; per-device locks still reject overlapping updates.

## Why these choices?

- Ed25519: well-supported standard signature implementation; no custom cryptographic primitive.
- Uncompressed bounded tar: predictable demo format with no decompression bombs or extractall.
- Content-addressed application directories: inspectable history and simple pointer replacement.
- Filesystem journal: easy to reason about and test at explicit interruption boundaries.
- Fail-stop canary rollout: a readiness regression limits how many devices receive it.
- JSON CLI and support reports: usable by both automation and a field engineer with a USB drive.

For production, evaluate established frameworks such as RAUC, SWUpdate or Mender for device
update plumbing, and TUF/Uptane concepts for metadata expiry, delegation and key rotation.
The purpose here is to demonstrate and test the reasoning, not replace those projects.
