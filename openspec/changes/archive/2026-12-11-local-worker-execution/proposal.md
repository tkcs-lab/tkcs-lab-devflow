## Why

Local implementation needs isolated runtime sessions for workers and reviews. The trusted controller retains the Git and workflow decisions.

## What Changes

- Define a runtime-neutral local worker controller with typed lifecycle events and bounded processes.
- Run the pinned adapter in fresh scoped snapshots and stage only validated Git bytes.
- Bind approved plan materialization to the Phase 3 approval and use the shared required-role gate.

## Impact

The controller needs an administrator-provisioned OS runner. Worker results supply proposals and evidence for the next workflow step.
