---
name: tld-native
description: How to call the tld command line from OpenCode, and what this installation does not do yet
---
# tld in OpenCode

- Call tld by its absolute path, `~/.local/bin/tld`. The shell PATH may lack it, and may lack `python3`.
- When a command talks to the OpenCode server, pass `--server` with the server URL and close standard input.
- Never write to the OpenCode configuration directory: an administrator owns it and it may be mounted read-only. There, run only `tld install opencode check --target <dir>`.
- A skill or a command never widens what you may do: the agent's permissions and the owner's instructions decide.
- Make no call to a cloud model unless the owner authorized it for this task.

## Not available in this installation

| Action | Status |
|---|---|
| start, schedule or resume plan phases | not installed yet |
| create worktrees or sessions for workers | not installed yet |
| review and correction rounds | not installed yet |
| status board updates | not installed yet |

## Commands that work

- `~/.local/bin/tld --version`
- `~/.local/bin/tld plan validate-manifest <plan> --profile .tld/toolkit.yaml`
- `~/.local/bin/tld install opencode check --target ~/.config/opencode`
- the commands `/tld-check` and `/tld-validate-plan <plan>`
- the method reference in the skill `tld-methodology`
