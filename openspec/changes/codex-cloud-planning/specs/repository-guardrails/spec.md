## MODIFIED Requirements

### Requirement: Board gate
The system SHALL, unless `hooks.board_gate.enabled` is false in the resolved profile, block the end of a turn (Stop) at most once per event when a session started by a record-writing command has not written its status record, has changed things since the last record, or posted an ask and armed no timer without a valid explicit manual continuation for that attended planning ask, and SHALL never deny any other event.

#### Scenario: On by default
- **WHEN** a board is configured and the repository has a profile that does not set the gate and a session started by a record-writing command stops before any record write
- **THEN** the stop is blocked once

#### Scenario: No record written
- **WHEN** a board is configured and a session started by a record-writing command stops before any record write
- **THEN** the stop is blocked once with a message that says how to write the record

#### Scenario: Record written
- **WHEN** a successful record write was seen and nothing changed since
- **THEN** the stop is allowed

#### Scenario: Ask without a timer
- **WHEN** an ask was posted and neither a timer nor a valid explicit manual continuation covers it
- **THEN** the stop is blocked once, even with no board configured

#### Scenario: Fail open
- **WHEN** no timer obligation is outstanding and either no board is configured, the section is malformed or the state file is unreadable
- **THEN** the record check allows the stop

#### Scenario: Bound planning checkpoint
- **WHEN** a supported attended planning runtime explicitly declares manual continuation and validates a saved checkpoint for the current ask
- **THEN** only the timer obligation for that ask is satisfied and every applicable record check still runs

#### Scenario: No implicit exception
- **WHEN** a timer is missing and a checkpoint is for another ask, another command or a runtime without that declaration
- **THEN** the once-per-ask timer warning still applies
