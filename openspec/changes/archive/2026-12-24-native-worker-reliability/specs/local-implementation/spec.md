## ADDED Requirements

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

#### Scenario: Salvage passes every check

- **WHEN** the earlier changes break a scope, Git or shared-state invariant, a shared ref changed, or the model identity is not verified
- **THEN** nothing SHALL be seeded and the run SHALL stop for a human

### Requirement: Native reliability report

The system SHALL report every native attempt as delivered, integrated but undelivered, contained, interrupted or failed, and SHALL propose supervision limits from delivered attempts only.

#### Scenario: Contained is not delivered

- **WHEN** an attempt was stopped by the controller
- **THEN** the report SHALL class it as contained, also when a later attempt of the same phase was delivered

### Requirement: Native phase evaluation

The native entry SHALL offer a mode that runs one dependency-free phase through every phase gate and the definition-of-done commands, and SHALL never publish its result.

#### Scenario: Phase evaluation never publishes

- **WHEN** an evaluation run succeeds or publication is requested for it
- **THEN** no push or pull request SHALL be made
