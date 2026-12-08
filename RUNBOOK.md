# Operator runbook

Use a local, trusted directory. The fixture demo saves the final synthetic state and its checkpoint:

```bash
python3 demo_release.py --output-dir ./release-demo
python3 release_controller.py --state ./release-demo/release-state.json status
python3 verify_audit.py ./release-demo/release-state.json \
  --expected-head "$(cat ./release-demo/checkpoint.txt)"
```

The demo checkpoint is co-located for convenience only. For a real integrity check, retain the accepted head outside the writable control directory and compare the same-generation snapshot with that independent value. Do not take the expected head from the suspect snapshot you're checking.

## Walk one release manually

The saved `release-demo/good` directory is a synthetic bundle. This example uses a fresh state file at the repository root:

```bash
python3 release_controller.py --state ./manual-state.json init --version v1.0.0
python3 release_controller.py --state ./manual-state.json plan --bundle ./release-demo/good
```

Take `base_generation` and `release.manifest_sha256` from the reviewed plan. Substitute the digest in this command:

```bash
python3 release_controller.py --state ./manual-state.json start \
  --bundle ./release-demo/good --expected-generation 0 \
  --expected-manifest-sha256 <DIGEST>
```

Write an observation in `health.json` using the latest state. For a fresh healthy canary:

```json
{"version":"v2.0.0","generation":1,"ring":10,"requests":200,"errors":2,"p95_ms":120}
```

```bash
python3 release_controller.py --state ./manual-state.json advance \
  --expected-generation 1 --health ./health.json
```

Repeat from the returned current generation and ring. The final healthy observation promotes the candidate. To restore the prior stable version after a completed rollout:

```bash
python3 release_controller.py --state ./manual-state.json rollback \
  --expected-generation <CURRENT_GENERATION> --reason "synthetic recovery drill"
```

## If something fails

| Signal | Action |
| --- | --- |
| Stale generation | Read current status and replan. Never resubmit an old observation for a new ring. |
| Digest or evidence mismatch | Stop. Compare the reviewed manifest pin and obtain the exact approved files again. Don't update the pin to make unknown content pass. |
| Insufficient health samples | Keep the current canary ring; use a fresh observation tied to it once enough requests are recorded. |
| Health rollback | Verify stable release status, checkpoint the new audit head, investigate the failed synthetic observation, and use a new version for a new candidate. |
| Audit verification fails | Preserve the suspect snapshot and independent checkpoint. Do not overwrite history or repin it to bypass the mismatch. |
| Write error after replace or lost CLI result | Read current generation and audit first. Replacement might already be visible even though the caller did not get success. |

Never remove the `.lock` file while two processes could be active. No command reaches a live cluster.
