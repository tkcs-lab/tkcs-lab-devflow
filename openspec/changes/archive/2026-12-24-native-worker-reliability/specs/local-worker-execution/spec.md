## ADDED Requirements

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

The controller SHALL stop a native implementation turn that completed a forbidden tool or a write with an edit tool (edit, write, patch, apply_patch or multiedit) outside its worktree, and SHALL NOT stop a turn for a denied call or for an event it does not recognise.

#### Scenario: Forbidden completed action

- **WHEN** the run output reports a completed network or subagent tool, or a completed edit or write tool call outside the worktree
- **THEN** the turn SHALL be stopped and the run SHALL stop for a human

#### Scenario: Denied call

- **WHEN** the run output reports a forbidden tool that did not complete
- **THEN** the turn SHALL continue and the call SHALL be recorded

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
