## ADDED Requirements

### Requirement: Native OpenCode worker execution
When the native runtime is selected the controller SHALL run each implementation worker as one supervised `opencode run` process against the configured persistent server, started with the explicit server, model, agent and working directory and with standard input closed, inside a linked Git worktree that the controller created detached at the assigned commit outside the checkout. It SHALL run only models that the operator listed as local and SHALL NOT fall back to another model or provider.

#### Scenario: An implementation worker runs in a linked worktree
- **WHEN** an approved phase starts under the native runtime
- **THEN** the controller creates a detached linked worktree at the phase base commit, starts the worker there with the explicit server, model, agent and working directory, and records the worktree path and base

#### Scenario: A model that is not listed as local is refused
- **WHEN** the native configuration names a model for a worker level that the operator did not list as local
- **THEN** the controller stops before any worker starts and uses no other model

### Requirement: Native session identity
The controller SHALL take the session identifier of each native turn from the run's structured output and SHALL confirm it with the server after the turn. A turn without an identifier, or one the server does not confirm, SHALL fail the attempt and SHALL NOT yield a proposal.

#### Scenario: A confirmed session is recorded
- **WHEN** a native turn ends and the server confirms the session named in its output
- **THEN** the session identifier is recorded with the attempt before any proposal is accepted

#### Scenario: A missing or unconfirmed session fails the attempt
- **WHEN** a native turn ends without a session identifier, or the server does not confirm it
- **THEN** the attempt fails, no proposal is created, and the worktree and any identifier seen are kept

### Requirement: Native proposal extraction and invariants
The controller SHALL build a native proposal only from the worktree files it reads itself, against the recorded base commit, and only for regular text files inside the phase's literal edit scope. It SHALL reject the attempt when a tracked file outside the scope changed, when the worktree commit moved, when shared Git state changed, or when a file is a link, a special file, a binary, oversized or credential-like, and it SHALL keep the rejected worktree unmodified.

#### Scenario: A change outside the edit scope is rejected
- **WHEN** a worker changes a tracked file that its edit scope does not name
- **THEN** the attempt is rejected with a scope reason, no proposal is created and the worktree is kept

#### Scenario: A moved commit or changed shared Git state is rejected
- **WHEN** a worker commits, switches branch, or changes a branch, the Git configuration or a hook of the shared repository
- **THEN** the attempt is rejected with an invariants reason and the worktree is kept

#### Scenario: Generated files outside the scope are not proposed
- **WHEN** a worker leaves untracked or ignored files outside its edit scope, such as caches
- **THEN** they are listed in the attempt record, are never proposed and are never deleted

### Requirement: Native bounded execution
The controller SHALL bound each native turn by a deadline and by a stall limit without output, and SHALL stop the whole process group on timeout, stall or cancellation. A timed-out, stalled, cancelled or failed turn SHALL yield no proposal and SHALL keep its worktree and session identifier as evidence.

#### Scenario: A turn stalls
- **WHEN** a native process produces no output for the stall limit
- **THEN** it is stopped, the attempt is recorded with outcome stalled (process state timed out), the worktree is kept, and no proposal is created

#### Scenario: A turn is cancelled
- **WHEN** the operator interrupts the controller during a native turn
- **THEN** the process group is stopped, the attempt is recorded as cancelled, and the session is listed as possibly still active on the server

### Requirement: Native verification in a scratch copy
Under the native runtime the controller SHALL run each approved verification command exactly as listed, in a fresh scratch copy of the exact commit, in the approved directory, with a scrubbed environment, a deadline and an output limit, and SHALL accept it only when the command itself exits with the expected status. It SHALL document that this is not an operating-system sandbox.

#### Scenario: A verification command runs against the exact commit
- **WHEN** the controller verifies a phase commit natively
- **THEN** the command runs in a scratch copy of that commit with the approved working directory, and the record holds the commit, command, directory and exit

#### Scenario: A failed verification is never accepted
- **WHEN** a verification command exits with a status other than the expected one, times out, or changes its inputs
- **THEN** the check fails and the phase is not integrated
