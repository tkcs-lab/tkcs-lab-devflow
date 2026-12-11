# Local worker execution

## Why

A controller needs a shared execution contract for local workers, roles and verification.

## What Changes

The core owns process supervision, snapshot import and role gating. The OpenCode adapter configures
the pinned process and reads its events. A host-provisioned runner enforces OS containment.

## Impact

Add the local worker controller to Core and the OpenCode adapter and runner boundary to Adapter.
