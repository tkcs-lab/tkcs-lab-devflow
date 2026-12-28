# runner-infrastructure-stops

## Why

A verification runner that fails, does not return in time or cannot confirm its cleanup says nothing about the checked
work. Today the controller takes such a call for a failed check: it can use an implementation attempt, be stored as a
failing baseline and count against the model that did the work.

## What Changes

- A verification call that gives no result of the command stops the run for a person. The cases are the reserved runner
  status 197, a runner that cannot be executed or is killed, and no result within the time limit.
- Such a stop starts no retry and stores no baseline or check result. The record names it as an infrastructure failure
  and the reliability report gives it a class of its own.
- A verification command that runs into the time limit now stops the run. Before, it was a failed check.

## Capabilities

- `local-worker-execution`: modified.
- `local-implementation`: modified.

## Impact

The local controller on both routes, the reliability report and the guides. The runner itself does not change.
