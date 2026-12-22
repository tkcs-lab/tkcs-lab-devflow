## Why

The native runtime runs one implementation pass and stops at the first review problem. It cannot obtain an independent cloud review, correct findings within bounds, run the command roles existing repositories require, or show a run on the workflow timeline.

## What Changes

- An independent cloud review that exists only when a run asks for it, confirmed call by call, bound to one commit and one input.
- Bounded correction rounds with one set of counters and one attempt cap.
- The two command roles run under the native runtime.
- Two workers are settled and recovered safely.
- A native run always stops at verified; publication is a separate step.
- A finished run can be exported to the existing workflow trace helper.

## Capabilities

### New Capabilities

### Modified Capabilities

- `local-implementation`
- `local-worker-execution`
- `opencode-asset-install`

## Impact

The native route of the implement entry, its ledger and journal, two new agent assets and the operator guide. The default runtime and the Claude route are unchanged.
