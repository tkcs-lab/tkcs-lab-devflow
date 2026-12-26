# verify-runner

## Why

Issue 153 adds a deployable implementation of the administrator-provisioned runner that the local worker boundary
names.

## What Changes

- New part def `Delivery::VerificationRunner`: the runner client, host launcher and throwaway verifier containers.
- New dependency `Delivery::VerificationRunner` to `Adapter::WorkerSandbox`: it is one implementation of that sandbox.

## Impact

`sysml/model/delivery.sysml` and the drawn docs. Nothing is removed.
