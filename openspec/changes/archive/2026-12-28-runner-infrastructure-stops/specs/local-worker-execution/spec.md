## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: Native verification in a scratch copy
Under the native runtime the controller SHALL run each approved verification command exactly as listed, in a fresh scratch copy of the exact commit, in the approved directory, with a scrubbed environment, a deadline and an output limit, and SHALL accept it only when the command itself exits with the expected status. It SHALL document that this is not an operating-system sandbox of its own.

#### Scenario: A verification command runs against the exact commit
- **WHEN** the controller verifies a phase commit natively
- **THEN** the command runs in a scratch copy of that commit with the approved working directory, and the record holds the commit, command, directory and exit

#### Scenario: A failed verification is never accepted
- **WHEN** a verification command exits with a status other than the expected one or changes its inputs
- **THEN** the check fails and the phase is not integrated
