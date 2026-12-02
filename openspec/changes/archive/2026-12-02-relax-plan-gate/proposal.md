## Why

The plan gate's context sentence and opening list blocked operational asks: in a session started with `/tld:git-ops` the agent refused to delete a remote branch or clone another repository, although the hook blocks neither (#115).

## What Changes

- Every tld command and skill except ask and runtime opens the gate for the session.
- A new command `/tld:open` opens the session without a plan, for an operational or one-off task.
- In a closed session `git checkout <ref>` and `git checkout -b <new> [<start>]` are allowed when the one word named is plainly a ref and not a path.
- The context sentence and the deny text no longer say that every writing command is forbidden.
- The runtime map gains a `gh api` (REST) form for each GitHub action, for sessions without the GitHub MCP tools.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `repository-guardrails`: the requirement "Plan gate" is modified.

## Impact

`src/tld/guard/plan_gate.py`, `src/tld/guard/_writes.py`, the claude adapter (command, runtime map), `playbooks/open.md`, `playbooks/ask.md`, the docs that describe the gate.
