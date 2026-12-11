# local-worker-execution Specification

## Purpose
Run bounded implementation, review and role jobs in local isolated snapshots. Give the trusted
controller the scoped Git proposals and process evidence it needs for workflow decisions.

## Requirements

### Requirement: Scoped local worker execution

The controller SHALL provide a runtime-neutral execution interface for implementation workers, reviewers, helpers and roles. It SHALL use a fresh Git snapshot and runtime home for every invocation and require a trusted OS sandbox runner.

#### Scenario: An implementation worker edits within its scope

- **WHEN** a worker completes on the assigned commit and changes only authorized regular text files
- **THEN** the controller SHALL check the full snapshot delta against its scope, protected-path policy and credential scan
- **AND** it SHALL create a proposal commit from the checked bytes in a private index without advancing a branch

#### Scenario: Fresh read-only review of a proposal

- **WHEN** a caller assigns a reviewer, helper or review-mode role to a proposal commit
- **THEN** the controller SHALL dispatch it in a fresh read-only context at that commit
- **AND** it SHALL refuse a result if the snapshot changed

#### Scenario: Worker reports an invalid result

- **WHEN** the worker exits unsuccessfully or its result or snapshot is malformed
- **THEN** the controller SHALL report failure without exposing an importable proposal

### Requirement: Bounded local lifecycle

The controller SHALL capture typed starting, running, completed, failed, cancelled and timed-out states, bounded logs and process exit status. It SHALL bound concurrent invocations, supervise cancellation and require containment-unit cleanup and resource limits from the OS runner.

#### Scenario: A worker exceeds its execution deadline

- **WHEN** a running process exceeds its allotted time
- **THEN** the controller SHALL terminate it and return a timed-out result without a proposal

#### Scenario: A worker is cancelled

- **WHEN** a trusted caller cancels an active invocation
- **THEN** the controller SHALL terminate the invocation and record cancellation without a proposal

#### Scenario: Runtime level is unavailable

- **WHEN** an invocation requests a worker model level that lacks an approved mapping
- **THEN** the adapter SHALL stop without falling back to another provider

### Requirement: Controller gates and evidence

The controller SHALL evaluate roles with the trusted profile and shared report verification. It SHALL give edit-mode roles only explicitly authorized scope and bind verification command evidence to the exact commit checked.

#### Scenario: A required role does not return a usable report

- **WHEN** a role is unavailable or its invocation fails, or the report fails the shared gate
- **THEN** the controller SHALL stop the operation explicitly
- **AND** worker text SHALL confer no approval, workflow completion or authority

#### Scenario: A profile command verifies a proposal

- **WHEN** the controller runs a command from the trusted profile
- **THEN** it SHALL run the command in a separate offline snapshot and record the commit, command, status and exit

### Requirement: Approved plan entry

The adapter SHALL authenticate the local planning approval and revalidate the trusted binding and selected concrete paths before materializing the approved bundle in a compare-and-create operation.

#### Scenario: Initial phase enters implementation

- **WHEN** an authenticated approval names the live trusted base, the exact bundle and an unused feature branch, and the selected phase needs no unresolved dependency or manual-before evidence
- **THEN** the controller SHALL create the local branch with an exact copy of the approved bundle above the approved base
- **AND** it SHALL verify the bundle blobs and assign only paths in the approved phase

#### Scenario: The intended local branch already exists

- **WHEN** a branch is present at the materialization ref
- **THEN** the controller SHALL stop and preserve the existing ref
