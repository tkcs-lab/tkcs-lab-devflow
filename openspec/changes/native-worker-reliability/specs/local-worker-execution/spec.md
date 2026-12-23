## ADDED Requirements

### Requirement: Native verification environment

When the native configuration names a verification seed, the controller SHALL give every verification command its own copy of the seed, SHALL refuse a copy whose digest differs from the pinned digest, and SHALL run the seed's preparation steps separately from the command. A seed or preparation failure SHALL stop the run for a human and SHALL NOT be recorded as a failed check. Without a seed the controller SHALL verify as before.

#### Scenario: Seeded offline check

- **WHEN** two verification commands run with a configured seed and the first one writes into its copy
- **THEN** the second command SHALL see an unchanged copy in a fresh tree

#### Scenario: Seed or preparation failure

- **WHEN** the seed digest differs or a preparation step fails
- **THEN** the run SHALL stop for a human and no worker retry SHALL start

### Requirement: Native model identity

The controller SHALL check, for every native turn whose session can be exported, that each model that answered is a configured local model.

#### Scenario: Foreign model

- **WHEN** the export of a turn names a model outside the configured local models
- **THEN** the turn SHALL yield no proposal and the run SHALL stop for a human

### Requirement: Native capability stop

The controller SHALL stop a native implementation turn that completed a forbidden tool or a write with an edit tool outside its worktree, and SHALL NOT stop a turn for a denied call or for an event it does not recognise.

#### Scenario: Forbidden completed action

- **WHEN** the run output reports a completed network or subagent tool, or a completed edit or write tool call outside the worktree
- **THEN** the turn SHALL be stopped and the run SHALL stop for a human

#### Scenario: Denied call

- **WHEN** the run output reports a forbidden tool that did not complete
- **THEN** the turn SHALL continue and the call SHALL be recorded

### Requirement: Native progress supervision

The controller SHALL measure progress and activity of every native implementation turn and SHALL keep them as durable evidence. It SHALL only record what it would have stopped unless the operator enabled enforcement for the OpenCode version in use. The number of compactions alone SHALL NOT stop a turn.

#### Scenario: Record mode never stops

- **WHEN** a configured limit is exceeded in record mode
- **THEN** the turn SHALL continue and the evidence SHALL name the rule that would have stopped it

#### Scenario: Nonproductive worker is stopped

- **WHEN** enforcement is enabled and a turn exceeds both the request window and the time window without progress
- **THEN** the controller SHALL stop it with a typed outcome and record the counters and limits

#### Scenario: Productive slow worker continues

- **WHEN** enforcement is enabled and a slow turn keeps producing new changes within its windows
- **THEN** the controller SHALL NOT stop it for lack of progress

#### Scenario: Repeated reads and repeated failures

- **WHEN** enforcement is enabled and a turn repeats one read, or one verification failure, beyond its limit
- **THEN** the controller SHALL stop it with a typed outcome

#### Scenario: Independent cancellation

- **WHEN** one of two running native workers is cancelled
- **THEN** the other worker SHALL finish unaffected

### Requirement: Native stopped-session settlement

After the controller stopped a turn for supervision, capability or compaction, it SHALL NOT start another turn for that phase until the server reports the stopped session as finished; otherwise the run SHALL stop for a human.

#### Scenario: Session does not settle

- **WHEN** the server does not report the stopped session as finished within the bounded wait
- **THEN** no retry SHALL start and the run SHALL stop for a human
