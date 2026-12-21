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
The controller SHALL take the session identifier of each native turn from the run's structured output and SHALL confirm it with the server after the turn. A completed turn without a confirmed identifier SHALL fail the attempt and SHALL NOT yield a proposal. An identifier is optional for a failed or interrupted attempt and SHALL be recorded when one was observed.

#### Scenario: A confirmed session is recorded
- **WHEN** a native turn ends and the server confirms the session named in its output
- **THEN** the session identifier is recorded with the attempt before any proposal is accepted

#### Scenario: A missing or unconfirmed session fails the attempt
- **WHEN** a native turn ends without a session identifier, or the server does not confirm it
- **THEN** the attempt fails, no proposal is created, and the worktree and any identifier seen are kept

### Requirement: Native proposal from files, not from the worker's index
The controller SHALL build a native proposal only from files it reads itself in the worktree, using a controller-owned temporary index equal to the base tree, and SHALL NOT let the worker's own Git index decide which paths are proposed. It SHALL capture the worker's index view first, for evidence only.

#### Scenario: The worker's Git index does not decide
- **WHEN** a worker stages, unstages, adds, removes from the index or marks a file assume-unchanged
- **THEN** the proposal holds exactly the working-tree bytes that differ from the base inside the scope, and the worker's index view is recorded as evidence only

### Requirement: Native proposal scope rules
The controller SHALL propose only regular text files inside the phase's literal edit scope and SHALL reject the attempt when a path outside the scope changed or when a file is a link, a special file, a binary, oversized or credential-like.

#### Scenario: A change outside the edit scope is rejected
- **WHEN** a worker changes a tracked file that its edit scope does not name
- **THEN** the attempt is rejected with a scope reason, no proposal is created and the worktree is kept

#### Scenario: A symlink or a mode change is rejected
- **WHEN** a worker adds a link, replaces a tracked file with a link, or changes a file mode
- **THEN** the attempt is rejected with a scope reason and no proposal is created

#### Scenario: Generated files outside the scope are not proposed
- **WHEN** a worker leaves untracked or ignored files outside its edit scope, such as caches
- **THEN** they are listed in the attempt record, a cache directory counts as one entry, they are never proposed and are never deleted

### Requirement: Native shared-state comparison
The controller SHALL reject an attempt when the worktree is not the detached base commit or when the shared repository configuration, exclude or attributes file, or hooks changed, SHALL NOT reject it for an unrelated branch, remote-tracking ref or tag, and SHALL NOT claim to detect a change reverted between two checks.

#### Scenario: A moved commit or changed shared Git state is rejected
- **WHEN** a worker commits, switches branch, or changes the shared Git configuration, the exclude or attributes file or a hook
- **THEN** the attempt is rejected with an invariants reason and the worktree is kept

#### Scenario: An unrelated ref change is not a failure
- **WHEN** an unrelated local branch, remote-tracking ref or tag changes during a turn
- **THEN** the attempt is not rejected for that reason and the change is listed in the attempt's evidence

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

#### Scenario: Verification limits are seconds and output only
- **WHEN** a verification command starts a descendant that detaches with `setsid`
- **THEN** the descendant can outlive the timeout, because only seconds and output bytes are limited, and the network is not blocked

### Requirement: Native evidence by attempt class
The controller SHALL record evidence for completed, failed and interrupted attempts separately and SHALL NOT assert that an interrupted or failed-at-start attempt has a session identifier.

#### Scenario: Evidence of a completed attempt
- **WHEN** a native turn completes and is accepted for verification
- **THEN** the attempt holds a confirmed session, an existing worktree, and the journal holds worktree, turn start, session and turn end

#### Scenario: Evidence of a failed attempt
- **WHEN** a native process exits before producing any output
- **THEN** the attempt is recorded as failed with a null session, the worktree is kept, and the journal holds a turn start and a turn end

#### Scenario: Evidence of an interrupted attempt
- **WHEN** the controller is killed during a turn
- **THEN** the journal holds a turn start without a turn end and the ledger attempt is running with its planned worktree path

### Requirement: Native role support
Under the native runtime the controller SHALL run roles only as review turns with the local model, SHALL refuse any role requested in edit mode and every role the local route already refuses, and SHALL NOT claim full local role compatibility.

#### Scenario: An edit-mode role is refused
- **WHEN** a native job asks for a role in edit mode
- **THEN** the job is refused before any turn starts and the gate does not pass
