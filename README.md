# GitOps Reconcile Lab — Release Controller Edition

An offline, versioned release-controller lab. Admit a content-pinned candidate, move it through a synthetic 10% → 50% → 100% canary, roll back on health failure, and verify evidence against a separately pinned audit head. Every CLI operation is a new process, so the demo exercises persistence rather than relying on in-memory state.

## Run it

Requires **Python 3.10+ on Linux, macOS, or WSL**, a local writable directory, and no third-party libraries, credentials, or cluster. On Windows, open a WSL Linux terminal and work in its Linux home filesystem; native Windows Python cannot use this POSIX file lock.

```bash
python3 demo_release.py
python3 -m unittest discover -v
```

The demo bootstraps `v1.0.0`, advances a healthy `v2.0.0` through all three rings, rolls back an unhealthy `v3.0.0` canary without changing the stable version, manually rolls back to `v1.0.0`, and verifies the audit head. Add `--output-dir ./release-demo` (a path that does not already exist) to retain the synthetic fixtures, state, and checkpoint for inspection.

## Architecture

```text
bundle (manifest + artifact + test evidence)
    → plan reads generation and computes manifest digest
    → start revalidates the exact digest and checks policy inside a CAS transaction
    → 10% canary → 50% canary → 100% validation → stable promotion
         any unhealthy sample → stop rollout and retain prior stable release
             every accepted transition → hash-linked event + atomic state write
```

- **Admission:** hashes are SHA-256, evidence must bind to the exact artifact hash, and the policy requires at least three tests marked as passing for the synthetic staging environment. The planned canonical manifest hash and base generation must still match at start.
- **Health:** each observation names the exact version, generation, and ring. At least 100 requests are required; at most 2% errors and 300 ms p95 pass. A short sample holds without mutating state. A failed gate records `health_rollback`, discards the active canary, and preserves stable metadata. Manual rollback restores the last stable release after promotion and records the operator’s reason.
- **Store:** the state is JSON, updated using a stable sibling POSIX file lock, generation compare-and-swap, same-directory temp write, fsync, atomic replace, and directory fsync. Generation is monotonic across restarts. Invalid/stale operations do not intentionally write state.
- **Audit:** records link to their previous hash and bind the current logical state. The standalone verifier checks a read-only state snapshot against a separately trusted expected head. A local hash chain alone does not establish author identity or prevent someone with full local write access from rewriting history.

See [the operator runbook](RUNBOOK.md) for command examples and recovery. Status is also JSON: **0** means a successful action, **2** means invalid input/rejected operation, and **3** means a health-triggered rollback was recorded (inspect the returned state).

## Original reconciliation CLI

The prior independent dependency-order, drift and memory-only rollback exercise remains available unchanged. Start with `python3 reconcile.py demo.json` and see the [original baseline README](RECONCILE-LAB.md) for its other inputs and flags.

## Limits

This is an **AI-assisted portfolio lab**, not a production controller. It does not deploy workloads, shift live traffic, collect metrics, authenticate build attestation, or enforce permissions. Evidence and metrics are synthetic fixtures, and hashes establish integrity relative to a trusted pin, not signatures or provenance. It assumes a trusted local workspace on a POSIX filesystem, stores only current logical state plus audit records (not all historical state bodies), and deliberately stops at a bounded state-file size. If directory fsync fails after atomic replace, the new state may already be visible despite the error, and its post-crash durability is uncertain. Inspect status, generation and audit before retrying; never assume the write failed.

Interview exercise: explain why both a pinned digest and a generation guard are needed, then modify a threshold with a test proving the new behavior.
