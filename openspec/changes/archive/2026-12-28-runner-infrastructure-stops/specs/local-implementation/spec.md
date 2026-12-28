## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: Phase verify entries
The controller SHALL run the `verify` entries of a phase after it integrates the phase. An entry passes only when its command itself exits normally with a code equal to `expect_exit`; a cancellation, output beyond the limit or changed inputs fails it whatever `expect_exit` says. An entry whose call ends in a verification infrastructure stop neither passes nor fails: the run stops for a human.

#### Scenario: Phase verify entries
- **WHEN** a phase has `verify` entries
- **THEN** a command that exits with a code other than `expect_exit` fails the phase

#### Scenario: Runner failure never matches expect_exit
- **WHEN** a command is cancelled, or the runner ends by itself with a code equal to `expect_exit`
- **THEN** the entry does not pass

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
