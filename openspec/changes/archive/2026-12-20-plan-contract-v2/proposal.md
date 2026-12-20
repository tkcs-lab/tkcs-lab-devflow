## Why

A plan written by Claude cannot yet be executed mechanically by a local runtime: the operator writes the literal scope file by hand, `Read first:` is prose, verification commands exist only after the merge of a whole plan, and only plans written inside the local planning session can be approved. Issue 132 (R4.1) makes one runtime-independent contract that both the Claude route and the local OpenCode route consume.

## What Changes

- Manifest version 2: optional `manifest_version`, and per phase `edit`, `read` and `verify` entries, with validation messages for malformed or ambiguous plans. Version 1 plans are accepted unchanged.
- `tld plan scopes PLAN` derives the literal edit and read scopes of every phase, so no operator file is written by hand.
- `tld plan check-commands` also sorts the phases' `verify` commands into trusted and unknown.
- The local controller accepts an approval of a Claude plan (record version 2, source `plan-file`) bound to the exact plan commit, its manifest and the base, and starts from that commit.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `plan-manifest`: version 2 keys, scope derivation and mechanical acceptance.
- `plan-run-tracking`: phase verify commands in the trust check.
- `local-implementation`: plan-file approval, derived scopes and start from the approved plan commit.

## Impact

`src/tld/plan/manifest.py`, `src/tld/plan/phases.py`, `src/tld/plan/local.py`, `src/tld/implementation/controller.py`, `src/tld/workers/local.py`, `adapters/opencode/plan.py`, `adapters/opencode/implement.py`, the make-plan and implement playbooks and their guides. The runtime-independent scheduler, ledger and publication path are reused.
