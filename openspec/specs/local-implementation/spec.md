# local-implementation Specification

## Purpose

Run an approved multi-phase plan with deterministic local scheduling, integration and publication.

## Requirements

### Requirement: Trusted implementation entry

The controller SHALL accept only a current authenticated local approval (planning or plan-file) bound to the repository, exact base, default branch, resolved profile, intended feature branch and plan bundle. It SHALL bind worker edit paths to literal paths inside the approved scopes and apply Phase 4 protections to all imports. Manual-before and phase gates SHALL require explicit attended confirmation.

#### Scenario: Modified approval or unsupported policy

- **WHEN** the approval is modified, stale or unauthenticated, an edit path exceeds approved scope, or configured policy requires an unsupported capability
- **THEN** the controller stops without publishing a branch or pull request.

### Requirement: Local phase execution and evidence

The controller SHALL use the dependency graph and manifest order to select and integrate phases. Ready phases with compatible read and edit paths SHALL run in parallel up to the configured capacity. The controller SHALL record the approval identity, phase states, dependencies, worker identities, bases, result and integration commits, role results, checks, findings and retry decisions in its private ledger. Ordinary coordination SHALL remain local.

#### Scenario: Parallel phase reduction

- **WHEN** two independent phases are ready on a common base and a third requires both
- **THEN** the controller runs the ready workers concurrently, accepts only scope-checked and verified results, integrates in manifest order and starts the dependent phase on the resulting head.

#### Scenario: Rejected proposal and bounded retry

- **WHEN** a result has an out-of-scope edit, cannot be replayed on the current head, or fails applicable checks or roles
- **THEN** it cannot advance the feature branch. The controller may retry once on the current controller head within the same authorization. Exhaustion stops downstream work and keeps unmerged proposals and diagnostics.

### Requirement: Final integrated gates

The controller SHALL use the existing archive and validation operations for declared OpenSpec and SysML changes. The final feature head SHALL pass fast checks, DoD commands, applicable final and DoD roles, docs-index checks where configured, independent final review and applicable operator judgement. A final repair SHALL stay within explicitly assigned paths in the approved phase and the complete final gate SHALL run again. Unsupported required gates SHALL stop publication.

#### Scenario: Approved change retirement

- **WHEN** a plan declares a specification or architecture change
- **THEN** retirement runs after its required predecessors, the active bundle is removed, the approved files are archived, outputs are validated and the controller checks the result against the approved retirement scope.

### Requirement: Single verified publication

After attended publication confirmation the controller SHALL publish only the verified feature head and open one pull request against the trusted default branch. It SHALL request human review and monitor CI by the exact published SHA. It SHALL neither approve the pull request nor merge it. Recovery SHALL reconcile a GitHub result with the ledger before taking further action.

#### Scenario: Interrupted PR creation or review

- **WHEN** a GitHub write has an uncertain outcome
- **THEN** the controller resumes only against the exact repository, branch and head in its ledger, and avoids issuing a second PR creation or review request.

### Requirement: Safe local cleanup

The controller SHALL remove only a controller-owned plumbing worktree containing no work files and phase refs whose expected tips are reachable from its integrated head. It SHALL leave failed, unmerged or unexpectedly changed state available to the operator.

#### Scenario: A phase needs investigation

- **WHEN** its verified proposal was never integrated
- **THEN** the proposal ref and private ledger remain available locally.

### Requirement: Plan-file approval
The controller SHALL accept an approval record of version 1 or 2 and reject any other version. A version 2 record with `source: plan-file` SHALL bind the plan commit, the SHA-256 of the plan file, the digest of its manifest, the trusted base, the resolved profile and the feature branch, sealed with the existing key. The controller SHALL refuse the record when the plan commit does not contain the bound plan file or is not a descendant of the base.

#### Scenario: Plan edited after approval
- **WHEN** the plan on the feature branch differs from the bound plan file or manifest digest, or the record itself was edited
- **THEN** the controller stops before any worker starts

#### Scenario: Plan commit not on the base
- **WHEN** the plan commit is not a descendant of the approved base
- **THEN** the approval is refused

#### Scenario: Version 1 record still valid
- **WHEN** an unmodified version 1 record of a locally planned candidate is loaded
- **THEN** it authenticates as before

#### Scenario: Unknown record version
- **WHEN** a record has a version other than 1 or 2
- **THEN** it is refused as unauthenticated

### Requirement: Start challenge and confirmed commands
The system SHALL create a plan-file approval only after the operator types the displayed `start <slug> <16 hex>` challenge, SHALL show every unknown verification command and every file of the plan bundle in it, and SHALL record each unknown command the operator confirmed there, verbatim.

#### Scenario: Confirmed command recorded
- **WHEN** the operator confirms an unknown verification command at the challenge
- **THEN** the record holds that exact text and the controller asks again only for unknown commands that are not in it

#### Scenario: Wrong challenge
- **WHEN** the operator types anything but the displayed challenge
- **THEN** no record is written

### Requirement: Derived phase scopes
The controller SHALL, for a plan-file approval without a scope file, use the scopes that `tld plan scopes` derives from the approved manifest and apply to them the checks of a given scope file. For a version 2 manifest it SHALL refuse a scope file that differs from the derived scopes. It SHALL keep requiring and using a supplied scope file for a version 1 approval record, and for a version 1 manifest.

#### Scenario: No scope file
- **WHEN** the controller runs without a scope file for a version 2 plan
- **THEN** each phase receives its derived edit and read lists and an edit outside its `touches` is refused

#### Scenario: Different scope file for a plan-file approval
- **WHEN** a scope file differs from the derived scopes of a version 2 plan-file approval
- **THEN** the controller stops before any worker starts

#### Scenario: Version 1 route with manual scopes
- **WHEN** a version 1 approval record, or a version 1 plan with glob `touches`, runs with a supplied scope file
- **THEN** it behaves as before this change and no scope derivation runs for a version 1 record

### Requirement: Start from the approved plan commit
The controller SHALL, for a plan-file approval, start the feature branch from a child of the approved plan commit, SHALL refuse a plan commit that adds a file outside the plan and its approved change bundle (the bundle may hold `openspec/changes/<slug>/.openspec.yaml`), and SHALL accept an existing remote feature branch only when it equals that plan commit.

#### Scenario: Remote branch moved
- **WHEN** the remote feature branch no longer equals the approved plan commit
- **THEN** the controller stops without publishing

#### Scenario: Plan commit with an extra file
- **WHEN** the plan commit adds a file outside the plan and its approved change bundle
- **THEN** the controller stops before any worker starts

### Requirement: Publication by compare-and-swap
The controller SHALL publish a plan-file approval only as a fast-forward of the approved plan commit that git accepts only while the remote feature branch still equals that commit, and SHALL leave a changed remote branch as it found it.

#### Scenario: Publish from the plan commit
- **WHEN** the remote branch equals the plan commit and the run verifies
- **THEN** the controller pushes a fast-forward of that commit and opens one pull request

#### Scenario: Remote branch moved between inspection and push
- **WHEN** the remote feature branch becomes another commit, a descendant, an ancestor or is deleted after the last inspection and before the push
- **THEN** the push is refused, the remote branch is left as it was, and no pull request is opened

#### Scenario: Head not descending from the plan commit
- **WHEN** the head to publish does not descend from the approved plan commit
- **THEN** no push is attempted

### Requirement: Phase verify entries
The controller SHALL run the `verify` entries of a phase after it integrates the phase. An entry passes only when its command itself exits normally with a code equal to `expect_exit`; a cancellation, output beyond the limit or changed inputs fails it whatever `expect_exit` says. An entry whose call ends in a verification infrastructure stop neither passes nor fails: the run stops for a human.

#### Scenario: Phase verify entries
- **WHEN** a phase has `verify` entries
- **THEN** a command that exits with a code other than `expect_exit` fails the phase

#### Scenario: Runner failure never matches expect_exit
- **WHEN** a command is cancelled, or the runner ends by itself with a code equal to `expect_exit`
- **THEN** the entry does not pass

### Requirement: Verification workspace and commands
The controller SHALL run a verification command only in a working directory that resolves to a directory inside the verification workspace with no symlink in its path, and SHALL run only commands that are trusted or confirmed by the operator, exactly as listed, and SHALL refuse an `expect_exit` that is not an integer from 0 to 125.

#### Scenario: Working directory outside the workspace
- **WHEN** a verification `cwd` is a symlink, has a symlinked component, or resolves outside the workspace
- **THEN** the controller refuses it and the command never starts

#### Scenario: Executed commands equal the approved commands
- **WHEN** a phase verifies
- **THEN** the commands that run are exactly the trusted ones and the confirmed ones, and an unconfirmed unknown command, or a listed command altered in text or `cwd`, never runs

### Requirement: Explicit native runtime selection
The implement entry SHALL run the native runtime only when asked with `--runtime native`; without it the existing runtime SHALL run unchanged. The native runtime SHALL require an operator configuration outside the checkout and the controller state, SHALL refuse the sandbox and model options of the existing runtime, and SHALL refuse to start unless the installed tld, the installed OpenCode assets and the configured OpenCode version agree and the server answers.

#### Scenario: The default runtime is unchanged
- **WHEN** the entry is started without `--runtime`
- **THEN** it behaves exactly as before

#### Scenario: A mismatched installation is refused
- **WHEN** the tld version, the asset manifest version or the OpenCode version differs from the configuration
- **THEN** the entry stops before it creates a ledger or a worktree and names the mismatch

#### Scenario: An unavailable server is refused
- **WHEN** the configured server does not answer
- **THEN** the entry stops before it creates a ledger or a worktree

### Requirement: Recovery of an interrupted native run
The implement entry SHALL accept `--resume` for a native run whose controller stopped. It SHALL re-verify the approval, the binding and the feature ref (the recorded head, or the verified integration commit of an attempt interrupted during integration, which is adopted), mark each running attempt abandoned, record its session as an orphan, keep its worktree, and continue each unintegrated phase in a fresh worktree and session. A phase SHALL need a human decision after its fourth attempt.

#### Scenario: An interrupted run resumes without reusing a worktree
- **WHEN** a native run was interrupted during a phase and is resumed
- **THEN** the interrupted attempt is recorded as abandoned with its session and worktree kept, and the phase continues in a new worktree and a new session

#### Scenario: A resume refuses a moved feature ref
- **WHEN** the feature ref differs from the recorded head
- **THEN** the resume stops without starting a worker

#### Scenario: An integration that advanced the ref is adopted
- **WHEN** the controller was killed after the feature ref advanced to an attempt's integration commit and before the head was saved, and that commit has the expected parents and the same changed paths
- **THEN** the resume adopts the commit as the head, marks the attempt integrated and starts no new attempt for that phase

#### Scenario: The attempt budget is exhausted
- **WHEN** a phase has used four attempts, counting every recorded attempt including one interrupted during preparation
- **THEN** the run stops and asks for a human decision

#### Scenario: Interrupted worktrees are inventoried
- **WHEN** a native run is resumed
- **THEN** every recorded worktree is classified as absent, partial, idle, interrupted or ended, unrecorded directories under the run directory are listed, and none is reused, removed or cleaned

#### Scenario: An interrupted repair needs a human decision
- **WHEN** a run was interrupted during the single final-review repair
- **THEN** the resume refuses and asks for a human decision

#### Scenario: A deterministic stop is not resumed
- **WHEN** a run ended with a human-required stop, a failed gate or a bounded final-review stop
- **THEN** the resume refuses and names the reason

#### Scenario: A resume stops at a recovery gate for a turn that may still be active
- **WHEN** a native run is resumed and an earlier turn ended cancelled, timed out, stalled, at the output cap, incomplete or unconfirmed, or has no recorded end
- **THEN** the resume asks the operator to confirm the turn by session, worktree and outcome before it changes anything, refuses without that confirmation, and records the confirmation so that only newer turns are asked about later

### Requirement: Native execution evidence
For every native attempt the controller SHALL record in the ledger the attempt number, the base commit, the worktree path, the session identifier when one was observed, a typed outcome, the unexpected files and the orphaned sessions, and SHALL append the same correlation facts to an append-only journal beside the ledger before each state change. It SHALL never remove a failed, stale or abandoned worktree.

#### Scenario: Evidence survives a failed attempt
- **WHEN** a native attempt fails, times out or is rejected
- **THEN** the ledger and the journal hold its session when one was observed, its worktree, base and outcome, and the worktree still exists

#### Scenario: An orphan is found by its title
- **WHEN** a session identifier was never recorded for an attempt
- **THEN** the session title on the server starts with `tld-<run id>-<label>`, so the operator finds it by that prefix

### Requirement: Worktree provenance at provisioning time
The controller SHALL record each attempt's worktree label, deterministic path and base in the ledger before the worker is started, so that an attempt interrupted during preparation, execution, integration, final verification, final review or repair still has its record, and the resume SHALL continue automatically only for the cases the plan lists and SHALL require a human decision for every other case.

#### Scenario: Worktree provenance is recorded at provisioning time
- **WHEN** a native attempt is about to start
- **THEN** the ledger holds its planned worktree entry and the attempt's label, title and path before the worker is started

### Requirement: Native role preflight
The native entry SHALL evaluate the roles the approved profile requires at the phase, final and definition-of-done points before any ledger exists, and SHALL refuse a profile that needs a role in edit mode or a role the local route cannot run, without editing the profile.

#### Scenario: A profile that needs an unsupported role is refused
- **WHEN** the approved profile requires a command role or an edit-mode role
- **THEN** the entry stops before it creates a ledger or a worktree and names the role, the point and the mode

### Requirement: Native phase brief

For a native run the controller SHALL build one self-contained brief per phase from the approved plan, holding the phase steps, acceptance items, verification commands, edit and read paths, the plan subsections the steps name, the plan's cross-cutting requirements and the contracts of the phases it depends on. It SHALL give every attempt of the phase the same brief.

#### Scenario: Stable brief

- **WHEN** a phase is retried or an interrupted run is resumed
- **THEN** the worker SHALL receive a byte-identical brief and a changed stored brief SHALL stop the run

#### Scenario: Unresolved or oversized brief

- **WHEN** a brief names a plan section that does not exist, or does not fit the prompt limit
- **THEN** the run SHALL be refused before the approval is used and nothing SHALL be truncated

#### Scenario: Incomplete contract

- **WHEN** a plan lacks one cross-cutting requirements subsection, a dependency contract or a named scenario
- **THEN** the run SHALL be refused before the approval is used

### Requirement: Seeded compaction recovery

After a native turn failed because a compaction summary reached the output limit, the controller SHALL use the phase's one automatic retry with a new worktree that starts from the earlier authorized changes and the same brief. It SHALL keep the earlier worktree.

#### Scenario: Recovery succeeds

- **WHEN** the first attempt ends in a compaction output-limit failure and the seeded retry completes
- **THEN** the phase SHALL be accepted through the normal gates and both attempts SHALL remain recorded

#### Scenario: Recovery fails

- **WHEN** the seeded retry also fails
- **THEN** the run SHALL stop without a further automatic attempt

#### Scenario: Salvage fails a check

- **WHEN** the earlier changes break a scope, Git or shared-state invariant, a shared ref changed, or the model identity is not verified
- **THEN** nothing SHALL be seeded and the run SHALL stop for a human

### Requirement: Native reliability report

The system SHALL report every native attempt as delivered, integrated but undelivered, contained, interrupted, infrastructure or failed, and SHALL propose limits from delivered attempts only, counting an attempt's usage only from its own final supervision snapshot. An attempt that a verification infrastructure stop ended SHALL be reported as infrastructure with its cause, and one whose turn completed but was never judged as interrupted; neither SHALL count as failed.

#### Scenario: Contained is not delivered

- **WHEN** an attempt was stopped by the controller
- **THEN** the report SHALL class it as contained, also when a later attempt of the same phase was delivered

#### Scenario: Stale usage evidence

- **WHEN** an attempt's supervision snapshot has another version, run, attempt or session, or a stage other than the end of the turn
- **THEN** its usage SHALL be unknown and SHALL NOT count toward a proposed limit

#### Scenario: Infrastructure is not failed

- **WHEN** a verification infrastructure stop ended an attempt
- **THEN** the report SHALL class it as infrastructure, show its cause and SHALL NOT count it as failed

### Requirement: Native phase evaluation

The native entry SHALL offer a mode that runs one dependency-free phase through every phase gate and the definition-of-done commands, and SHALL never publish its result.

#### Scenario: Phase evaluation never publishes

- **WHEN** an evaluation run succeeds or publication is requested for it
- **THEN** no push or pull request SHALL be made

### Requirement: Infrastructure failures are not failures of the work
When a verification infrastructure stop ends a run, the controller SHALL start no retry and SHALL store no baseline and no check result of the interrupted gate. The run record SHALL name the cause, and an attempt that the stop ended SHALL be recorded as an infrastructure failure, not as a failed attempt. The run SHALL NOT be resumed.

#### Scenario: The runner fails during the baseline
- **WHEN** an infrastructure stop occurs while the phase commands run on the base
- **THEN** the run stops before any attempt or worker turn and the record holds no baseline for the phase

#### Scenario: The runner fails while a phase is checked
- **WHEN** an infrastructure stop occurs during a phase check, also in a phase evaluation
- **THEN** the run stops, no second attempt starts, and the attempt is recorded as an infrastructure failure with its cause

#### Scenario: The runner fails while a worktree is prepared
- **WHEN** an infrastructure stop occurs during the preparation of an implementation worktree
- **THEN** no worker turn starts and the attempt is recorded as an infrastructure failure with its cause

#### Scenario: The runner fails during the final checks
- **WHEN** an infrastructure stop occurs after every phase is integrated
- **THEN** the run stops with its cause recorded, no result of that gate is stored and the integrated phases stay integrated

#### Scenario: A run stopped by the infrastructure is not resumed
- **WHEN** a resume is asked for a run that an infrastructure stop ended, also when the controller died right after it recorded the attempt
- **THEN** the resume refuses and starts no worker
