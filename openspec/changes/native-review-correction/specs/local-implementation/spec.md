## ADDED Requirements

### Requirement: Cloud review is requested per run
A native run SHALL call a cloud model only when the run was started with the cloud review request, and each review invocation SHALL need its own operator confirmation that names the commit, the input digest, the model and the input size. No other model SHALL be substituted and no confirmation SHALL cover a second invocation. One invocation may send several provider requests.

#### Scenario: No cloud call without the request
- **WHEN** a native run is started without the cloud review request
- **THEN** no cloud model is called and the pull request text says that no cloud review was requested

#### Scenario: Each cloud call needs its own confirmation
- **WHEN** the reviewed commit changed or an earlier call did not end in a usable result
- **THEN** the operator is asked again before any further call, and a declined confirmation makes no call

### Requirement: Cloud review binding
A run that asked for a cloud review SHALL publish only with an accepted review of the exact final commit whose input can be rebuilt from that commit. A failed, cancelled, timed out, incomplete, malformed, declined or unknown review SHALL never count as acceptance.

#### Scenario: Only an accepted review of the final commit publishes
- **WHEN** publication is attempted and the accepted review names another commit or another input digest
- **THEN** publication is refused before any remote write

#### Scenario: A failed or unreadable review is never acceptance
- **WHEN** a review turn fails or its answer is not the required structure
- **THEN** the run records that outcome and does not become verified

#### Scenario: An interrupted cloud call is not repeated silently
- **WHEN** a run is resumed after a cloud call with no recorded end
- **THEN** the operator first acknowledges the possibly active call, which is recorded as unknown, and then separately confirms any new call

### Requirement: Bounded native correction
The native controller SHALL correct a blocking finding only within the edit paths approved for its phase, SHALL allow at most two correction rounds per phase, two final rounds per run and four attempts per phase, and SHALL derive these counts from the recorded attempts.

#### Scenario: A blocking finding outside the approved paths stops the run
- **WHEN** a blocking finding names a path outside its phase's edit list
- **THEN** no correction starts for any finding of that set and the run stops for a human decision

#### Scenario: The attempt budget takes precedence
- **WHEN** a correction or final round is still available but the phase has four recorded attempts
- **THEN** no attempt starts

#### Scenario: Rounds and attempts are bounded
- **WHEN** the rounds or the attempts of a phase are used up and blocking findings remain
- **THEN** the run stops for a human decision

#### Scenario: A rejected proposal is corrected with its findings
- **WHEN** verification or a blocking role rejects a proposal
- **THEN** the next attempt receives the failed checks and the finding text and is recorded as a correction of that attempt

### Requirement: Concurrent native workers
When two native workers run, the controller SHALL record what each one produced even when the other fails, and SHALL NOT start a replacement for a turn that may still be active without an operator decision.

#### Scenario: A failing worker does not lose its sibling's evidence
- **WHEN** one phase of a wave fails for good while the other has a finished proposal
- **THEN** the finished proposal is recorded and kept, and is not integrated

#### Scenario: A retry after a possibly active turn needs a decision
- **WHEN** a turn was cancelled, timed out, stalled or not confirmed and the phase would be retried
- **THEN** the operator is asked first, and a refusal leaves the run resumable

### Requirement: A native run stops at verified
A native run SHALL end at the verified state without any remote write. Publication SHALL be a separate command.

#### Scenario: Publication is a separate step
- **WHEN** a native run passes its final gates
- **THEN** it saves the pull request text with the verified state and performs no push

### Requirement: Role findings of a native run are shown to the operator
When the final or definition-of-done roles report findings but no blocking role blocks, a native run SHALL show the reports and record the operator's decision. A refusal SHALL stop the run.

#### Scenario: Non-blocking role findings wait for the operator
- **WHEN** a role of a native run reports only findings that do not block
- **THEN** the run continues only after the operator confirms them

### Requirement: Workflow timeline export
When an export helper is configured, a finished native run SHALL be exported once from recorded times, without prompts, source, command output or paths. Export SHALL never change a run's result.

#### Scenario: Only finished runs are exported
- **WHEN** a run is paused or interrupted
- **THEN** nothing is exported

#### Scenario: An export failure changes nothing
- **WHEN** the helper fails, is missing or does not answer in time
- **THEN** the run keeps its state and the failure is recorded once

#### Scenario: An interrupted export is not sent again
- **WHEN** the controller stopped after the export began and before its outcome was recorded
- **THEN** the outcome is recorded as unknown and the helper is not called again

#### Scenario: No timestamp is invented
- **WHEN** a turn or check has no recorded end
- **THEN** it is left out of the export and counted in the ledger

### Requirement: Resuming a native run
`--resume` SHALL continue a stopped or paused native run. It SHALL re-verify the approval, binding and feature ref, adopting a verified integration commit of an interrupted integration. It SHALL mark running attempts abandoned, keep their worktrees and sessions as evidence, and continue in fresh ones. A phase SHALL need a human decision after its fourth attempt.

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

#### Scenario: An interrupted final correction restarts in the same round
- **WHEN** a run was interrupted during a final correction and is resumed
- **THEN** the correction restarts in the same round, uses one more attempt and no further round

#### Scenario: A deterministic stop is not resumed
- **WHEN** a run ended with a human-required stop, a failed gate or used-up rounds
- **THEN** the resume refuses and names the reason

#### Scenario: A resume stops at a recovery gate for a turn that may still be active
- **WHEN** a native run is resumed and an earlier turn ended cancelled, timed out, stalled, at the output cap, incomplete or unconfirmed, or has no recorded end
- **THEN** the resume asks the operator to confirm the turn by session, worktree and outcome before it changes anything, refuses without that confirmation, and records the confirmation so that only newer turns are asked about later

### Requirement: Recovery of a damaged journal tail
Before appending, the controller SHALL recover an unterminated last journal line under the writer lock, keeping a complete record and preserving a truncated one as separate evidence.

#### Scenario: A complete last record without a newline is kept
- **WHEN** the last line is a complete record with no newline
- **THEN** the record is kept and the next record starts on its own line

#### Scenario: A truncated last record is preserved and cut off
- **WHEN** the last line is truncated
- **THEN** its bytes are saved beside the journal, the journal is cut back to the last complete line and remains readable

### Requirement: Shared Git baseline for a whole run
A native run SHALL record the shared Git configuration, attributes, excludes and hooks before its first turn and SHALL never replace that record. A difference SHALL stop turns, retries, integration and resume.

#### Scenario: Shared Git state changed between interruption and resume
- **WHEN** one of those entries changed while the run was stopped
- **THEN** the resume refuses, names the entry and writes nothing

## MODIFIED Requirements

### Requirement: Native role preflight
The native entry SHALL evaluate the roles the approved profile requires at the phase, final and definition-of-done points before any ledger exists, and SHALL refuse a role in edit mode, a role the native route cannot run, or the change report role without its configured pinned archive, without editing the profile.

#### Scenario: A profile that needs an unsupported role is refused
- **WHEN** the approved profile requires an edit-mode role, the refactorer or website maintenance role, or the change report role without its archive
- **THEN** the entry stops before it creates a ledger or a worktree and names what is missing

## REMOVED Requirements

### Requirement: Recovery of an interrupted native run
**Reason**: An interrupted correction no longer needs a human decision.
**Migration**: Replaced by "Resuming a native run".
