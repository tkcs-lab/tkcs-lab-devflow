# Deterministic local implementation

## Why

Integrate checked phase proposals and finish approved plans through the controller.

## What Changes

Core gains a local implementation controller for scheduling, ledger, integration and final gates.
The adapter supplies the runtime, attended decisions and the GitHub publication service.

## Impact

Workers still receive disposable snapshots. Publication and the execution ledger stay in the trusted controller.
