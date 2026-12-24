## Why

Native local workers cannot yet be judged fairly: verification cannot run in a fresh offline tree for this repository,
a worker is pointed at the whole plan, a turn that makes no progress runs until a deadline, and a failed compaction
loses the work of the attempt.

## What Changes

- An optional operator-provided, digest-pinned verification seed for offline checks and worker worktrees.
- A check that every model turn used a configured local model, and a stop for forbidden completed actions.
- A self-contained phase brief built from the approved plan.
- Progress supervision that records by default, with cumulative phase budgets once an operator enables limits.
- No new attempt until the earlier session is shown finished.
- A single-phase evaluation mode that never publishes.
- One retry seeded with the earlier changes after a compaction output-limit failure.
- A reliability report that separates delivery from containment.

## Capabilities

- `local-worker-execution`: modified (added requirements).
- `local-implementation`: modified (added requirements).

## Impact

Native runtime only. New optional native configuration keys. The legacy sandbox runtime and the Claude route do not change.
