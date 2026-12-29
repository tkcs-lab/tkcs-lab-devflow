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

### Requirement: Native turn completion
The controller SHALL treat a native turn as successful only when the process exited with code 0, the run output ends with a `step_finish` event whose reason is `stop`, and the server's export shows the terminal evidence of settlement with the outcome `succeeded`. Any other turn (a non-zero exit, an early or truncated stream, or an export without that evidence) SHALL fail the attempt, SHALL NOT yield a proposal or a report, and SHALL keep the worktree and any session identifier seen.

#### Scenario: A stream that stops early is not a proposal
- **WHEN** a native turn exits with code 0 and changed files but its output does not end with a `step_finish` event of reason `stop`
- **THEN** the attempt fails with the outcome `incomplete` and no proposal is created

#### Scenario: A session the server does not report as succeeded is not a proposal
- **WHEN** the export of the session does not report the outcome `succeeded`
- **THEN** the attempt fails with the outcome `session_invalid` and no proposal is created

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
The controller SHALL reject an attempt when the worktree is not the detached base commit or when the shared repository configuration, exclude or attributes file, or hooks changed (judged by content digests of regular files, with a symlink recorded by its target and never followed; a detective consistency check, not isolation), SHALL NOT reject it for an unrelated branch, remote-tracking ref or tag, and SHALL NOT claim to detect a change reverted between two checks.

#### Scenario: A moved commit or changed shared Git state is rejected
- **WHEN** a worker commits, switches branch, or changes the shared Git configuration, the exclude or attributes file or a hook
- **THEN** the attempt is rejected with an invariants reason and the worktree is kept

#### Scenario: A same-size content change of a hook is rejected
- **WHEN** a worker rewrites a hook with different bytes of the same size
- **THEN** the attempt is rejected with an invariants reason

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
Under the native runtime the controller SHALL run each approved verification command exactly as listed, in a fresh scratch copy of the exact commit, in the approved directory, with a scrubbed environment, a deadline and an output limit, and SHALL accept it only when the command itself exits with the expected status. It SHALL document that this is not an operating-system sandbox of its own.

#### Scenario: A verification command runs against the exact commit
- **WHEN** the controller verifies a phase commit natively
- **THEN** the command runs in a scratch copy of that commit with the approved working directory, and the record holds the commit, command, directory and exit

#### Scenario: A failed verification is never accepted
- **WHEN** a verification command exits with a status other than the expected one or changes its inputs
- **THEN** the check fails and the phase is not integrated

### Requirement: Native repository commands through the runner
Every native command that runs repository content (verification, the baseline run, the seed check and every seed preparation) SHALL run through the administrator-provisioned runner in `worker-verify` mode, never as a plain child of the controller. A native run without a usable runner SHALL be refused before the approval is read and before any ledger exists. The documentation SHALL state that the runner's isolation is a deployment blocker that tld does not check.

#### Scenario: No runner configured
- **WHEN** the native configuration names no runner, or one that does not exist or is not executable
- **THEN** the entry stops before it reads the approval or creates a ledger, and no variable replaces the runner

#### Scenario: Verification code reaches only what the runner gives it
- **WHEN** a verification command tries to change the journal, the snapshots or the seed source
- **THEN** the controller has handed it to the runner with only a disposable tree and a private home, and runs nothing itself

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

### Requirement: Native verification environment

When the native configuration names a verification seed, the controller SHALL give every verification command its own copy of the seed, SHALL refuse a copy whose digest differs from the pinned digest, and SHALL run the seed's preparation steps separately from the command. A seed or preparation failure SHALL stop the run for a human and SHALL NOT be recorded as a failed check. Without a seed the controller SHALL verify as before.

#### Scenario: Seeded offline check

- **WHEN** two verification commands run with a configured seed and the first one writes into its copy
- **THEN** the second command SHALL see an unchanged copy in a fresh tree

#### Scenario: Seed or preparation failure

- **WHEN** the seed digest differs or a preparation step fails
- **THEN** the run SHALL stop for a human and no worker retry SHALL start

#### Scenario: Offline worker worktree

- **WHEN** a seed is configured and a worktree is prepared
- **THEN** the trusted install command SHALL succeed in it with no network and no environment variable

### Requirement: Native model identity

The controller SHALL check, for every native turn whose session can be exported, that each model that answered, a completed compaction message included, is a configured local model.

#### Scenario: Foreign model

- **WHEN** the export of a turn names a model outside the configured local models
- **THEN** the turn SHALL yield no proposal and the run SHALL stop for a human

### Requirement: Native capability stop

The controller SHALL stop a native turn (implementation, role or review) that completed a tool outside the implementer's tools, an unnamed tool, or an edit-tool write outside its worktree, as the run output or the export shows. Where that evidence cannot be read the turn SHALL end contained, never as a proposal, and a cancel SHALL NOT retype it. It SHALL NOT stop a turn for a denied call or for an event that shows no completed tool.

#### Scenario: Forbidden completed action

- **WHEN** the run output reports a completed network or subagent tool, or a completed edit or write tool call outside the worktree
- **THEN** the turn SHALL be stopped and the run SHALL stop for a human

#### Scenario: Denied call

- **WHEN** the run output reports a forbidden tool that did not complete
- **THEN** the turn SHALL continue and the call SHALL be recorded

#### Scenario: A role or review export shows a violation

- **WHEN** the export of a role or review turn shows a completed tool outside the implementer's tools
- **THEN** that turn SHALL end `capability_violation` with no report

#### Scenario: Unreadable or late evidence

- **WHEN** a completed tool has no name, an event that shows a completed tool cannot be parsed, the export cannot be checked, or the export of a session named only at the end of the stream shows a violation
- **THEN** the turn SHALL end `capability_violation` with no proposal

### Requirement: Native server authentication

The controller SHALL pass the server's authentication variable to the OpenCode run and session export clients only, and SHALL NOT pass it to verification or preparation commands or write it to the journal, the ledger, a snapshot, a report or an error text. No inference credential SHALL be passed.

#### Scenario: Authenticated clients

- **WHEN** the server requires a password and the controller's environment holds it
- **THEN** every run and export client sends it, and a verification command does not see it

### Requirement: Native review snapshot in the shared workspace

Because the OpenCode server sees only the shared workspace, the controller SHALL place the snapshot of a role or review turn under the configured worktree root, holding only the files of the revision under review, SHALL fail the turn when the snapshot changed during it, and SHALL remove it afterwards.

#### Scenario: A required review role reads the proposal

- **WHEN** a required `implement_phase` review role runs on a proposed revision
- **THEN** the server reads that exact revision from the shared workspace

#### Scenario: A changed snapshot

- **WHEN** a role or review turn changes its snapshot
- **THEN** the turn fails and yields no report

### Requirement: Native progress supervision

The controller SHALL record discovery, modification activity and verified progress of every native implementation turn separately, and SHALL keep them as durable evidence. It SHALL only record what it would have stopped unless the operator enabled enforcement for the OpenCode version in use. The number of compactions alone SHALL NOT stop a turn. A check that passed on the phase base SHALL NOT count as verified progress.

#### Scenario: Record mode never stops

- **WHEN** a configured limit is exceeded in record mode
- **THEN** the turn SHALL continue and the evidence SHALL name the rule that would have stopped it

#### Scenario: Nonproductive worker is stopped

- **WHEN** enforcement is enabled and a turn exceeds both windows without any measure changing
- **THEN** the controller SHALL stop it with a typed outcome and record the counters and limits

#### Scenario: Productive slow worker continues

- **WHEN** enforcement is enabled and a slow turn keeps changing files within its windows and budgets
- **THEN** the controller SHALL NOT stop it for lack of progress

#### Scenario: Novel ineffective edits

- **WHEN** every edit is new and no check newly passes
- **THEN** the assessment SHALL be recorded as unverified and the phase budget SHALL stop the worker

#### Scenario: Repeated reads and repeated failures

- **WHEN** enforcement is enabled and a turn repeats one read, or one verification failure, beyond its limit
- **THEN** the controller SHALL stop it with a typed outcome

### Requirement: Native phase budgets

Time, request and token budgets SHALL be cumulative over every implementation attempt of a phase in one run. In enforce mode with a phase budget, a phase whose usage is exhausted or unknown SHALL stop for a human.

#### Scenario: Budget spans attempts

- **WHEN** an earlier attempt used part of the budget
- **THEN** the next attempt, also after a resume, SHALL get only the remainder

### Requirement: Native terminal state before retry

After any started turn that did not complete, the controller SHALL NOT start another turn for the phase and SHALL NOT take its changes until the server's export shows that session, in that worktree, in a known terminal state; otherwise the run SHALL stop for a human.

#### Scenario: Session does not settle

- **WHEN** the server does not report a known terminal state within the bounded wait
- **THEN** no retry SHALL start and the run SHALL stop for a human

#### Scenario: Abnormal end before retry

- **WHEN** a turn fails, stalls, times out or exceeds its output limit
- **THEN** a retry SHALL start only after its session is shown finished

#### Scenario: Independent cancellation

- **WHEN** one of two running native workers is cancelled
- **THEN** the other worker SHALL finish unaffected

### Requirement: Verification infrastructure stop
The controller SHALL stop for a human, and SHALL give no result for the command, when a `worker-verify` call does not tell how the command ended. The stop SHALL name its cause as `runner` or `timeout`. A time limit SHALL always count as such a stop, because the controller cannot tell a slow runner from a slow command. Every other exit SHALL stay a result of the command.

#### Scenario: The runner reports its own failure
- **WHEN** a verification command, a seed preparation, a worktree preparation, or a retirement or final validation call ends with status 197
- **THEN** the controller stops for a human with the cause `runner`, starts no further command and never matches the status with `expect_exit`

#### Scenario: The runner cannot run or is killed
- **WHEN** the runner cannot be executed, or a signal that the controller did not send ends it
- **THEN** the controller stops for a human with the cause `runner`

#### Scenario: A verification call does not return in time
- **WHEN** a `worker-verify` call reaches its time limit
- **THEN** the controller ends the call and stops for a human with the cause `timeout`

#### Scenario: An earlier verifier is not confirmed gone
- **WHEN** the runner refuses a call because the cleanup of an earlier one is not confirmed
- **THEN** the controller stops for a human with the cause `runner`

#### Scenario: An ordinary failure stays a failure
- **WHEN** a command exits with a status such as 1, 126 or 127, or exceeds the output limit
- **THEN** the controller reports a failed command and no infrastructure stop

#### Scenario: A cancelled call is not an infrastructure stop
- **WHEN** a call ends with the reserved status, a signal or a timeout after it was cancelled
- **THEN** the controller reports it as cancelled
