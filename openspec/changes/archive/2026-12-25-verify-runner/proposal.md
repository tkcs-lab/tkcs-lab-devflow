# verify-runner

## Why

The native runtime sends every command that runs repository content through an administrator-provisioned runner, but
the repository ships none: a deployment whose controller container cannot create namespaces has no way to meet the
`worker-verify` contract.

## What Changes

- A deployable runner: a client the controller executes, a private Unix socket, a host launcher and one throwaway
  verifier container per invocation.
- Deployment files, install and rollback steps, an acceptance script and an adversarial procedure.
- This repository's test run removes the temporary files of passed tests, so its suite fits the default scratch limit,
  and its seed-tool tests use the interpreter that runs them.

## Capabilities

- `verification-runner`: added.

## Impact

New files under `deploy/verify-runner/`, tests, two CI jobs and one guide. The `tld` package and the Claude and
OpenCode adapters do not change.
