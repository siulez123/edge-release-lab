# Field support runbook

## Before a campaign

Record the target inventory, exact release sequence and expected platform compatibility.
Verify the bundle against the public key already trusted by the device. Do not accept a new
trust key that arrives in the same untrusted delivery as the update.

```bash
edge-lab verify --bundle release.bundle --public-key device/release.pub
edge-lab status --device device
```

Prepare an inventory relative to its file location:

```json
{"devices":[{"root":"device-01","online":true},{"root":"device-02","online":false}]}
```

```bash
edge-lab campaign --inventory inventory.json --bundle release.bundle \
  --canaries 1 --out campaign-report.json
```

Exit 3 means deferred offline work, not completion. Exit 2 means promotion stopped or an
update failed. Inspect each device outcome; already updated devices are not automatically
rolled back when another device fails. Re-run the same command after resolving connectivity
to resume. Do not change `online` merely to suppress a failed canary.

## Interrupted update

1. Capture `edge-lab status --device device` and preserve evidence.
2. Run `edge-lab recover --device device`; it restores the previous committed state.
3. Verify the known-good bundle by installing it again (idempotent path checks readiness).
4. Collect diagnostics before retrying the candidate.

```bash
edge-lab diagnostics --device device --out support-device-01.json
```

The report contains the last 100 bounded events, committed/active release, pending recovery,
profile, free disk space and trust-key fingerprint. It deliberately excludes environment
variables, private keys, payload contents and subprocess output. Review device labels before
sharing outside your team. The on-device event log is capped at 256 KiB and trimmed to the
newest 128 KiB. It is not tamper-evident; production still needs quotas and authenticated export.

## Triage guide

| Outcome | Action |
|---|---|
| Signature / hash failure | Quarantine artifact and obtain a clean bundle through a trusted channel |
| Incompatible L4T / architecture | Confirm target matrix; rebuild for the actual approved platform |
| Insufficient disk space | Preserve current and previous known-good releases; plan audited garbage collection |
| Busy device | Find the active updater; do not delete its lock file |
| Rolled back | Reproduce failing readiness on the same profile; inspect regression before republishing |
| Rollback unhealthy | Stop deployment. The previous tree failed its stored-manifest hash check or its readiness check. Restore service with an operator and capture diagnostics |
| Recovery required | Restore journal state, then verify known-good readiness |
| Offline canary | Wait or explicitly select a reviewed alternate canary inventory |
| Sequence replay | Verify release selection; ship an authorized new sequence if reverting code |

Successful and failed release directories are retained for inspection. Incomplete `.stage-*`
directories left by a killed updater are removed on the next locked install or recover.
An operator must still manage retained releases and available storage.

## Feedback to developers

Attach release version/sequence, platform profile, exact reproduction steps, expected versus
observed readiness, sanitized diagnostics and the campaign halt point. Keep a minimal failing
bundle in an appropriate private incident store if it contains proprietary material. A fix
must first pass the local regression test and then the canary before broader deployment.
