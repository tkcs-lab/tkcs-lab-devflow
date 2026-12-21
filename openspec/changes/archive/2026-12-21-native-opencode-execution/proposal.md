## Why

The local controller runs workers only through an administrator sandbox runner and the legacy one-shot OpenCode
1.19.6 contract, neither of which the accepted R3 deployment has. An approved plan therefore cannot yet run on the
persistent OpenCode server with the local coding model. This change adds a thin native runtime behind the one
existing controller (issue 143, the first work package of issue 134).

## What Changes

- `tld` implement gains an explicit native runtime: linked worktrees created by the controller, `opencode run`
  against the persistent server with an explicit model, agent and working directory, session identity recorded
  and confirmed, bounded execution, scope and invariant checks, verification in a scratch copy, and recovery of an
  interrupted run.
- A new `tld-implementer` agent asset with generated permissions.
- The existing gates (roles, final review, publication after terminal confirmation) run unchanged with the local model.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `local-worker-execution`: native worker execution, proposal extraction, bounded lifecycle and verification.
- `local-implementation`: runtime selection, preflight, recovery and evidence.
- `opencode-asset-install`: the implementer agent.

## Impact

New modules under the workers package, the controller and the implement entry point, the asset builder, one new
asset source and the operator guide. The legacy runtime and the Claude route are unchanged.
