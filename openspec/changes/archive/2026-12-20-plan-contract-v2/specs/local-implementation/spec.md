## MODIFIED Requirements

### Requirement: Trusted implementation entry

The controller SHALL accept only a current authenticated local approval (planning or plan-file) bound to the repository, exact base, default branch, resolved profile, intended feature branch and plan bundle. It SHALL bind worker edit paths to literal paths inside the approved scopes and apply Phase 4 protections to all imports. Manual-before and phase gates SHALL require explicit attended confirmation.

#### Scenario: Modified approval or unsupported policy

- **WHEN** the approval is modified, stale or unauthenticated, an edit path exceeds approved scope, or configured policy requires an unsupported capability
- **THEN** the controller stops without publishing a branch or pull request.

## ADDED Requirements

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
The controller SHALL run the `verify` entries of a phase after it integrates the phase. An entry passes only when its command itself exits normally with a code equal to `expect_exit`; a timeout, cancellation, kill by signal, runner failure or changed inputs fails it whatever `expect_exit` says.

#### Scenario: Phase verify entries
- **WHEN** a phase has `verify` entries
- **THEN** a command that exits with a code other than `expect_exit` fails the phase

#### Scenario: Runner failure never matches expect_exit
- **WHEN** a command is timed out, cancelled, killed by a signal or fails in the runner
- **THEN** the entry fails even when a reported code equals `expect_exit`, and a runner that fails by itself with a code equal to `expect_exit` does not pass it

### Requirement: Verification workspace and commands
The controller SHALL run a verification command only in a working directory that resolves to a directory inside the verification workspace with no symlink in its path, and SHALL run only commands that are trusted or confirmed by the operator, exactly as listed, and SHALL refuse an `expect_exit` that is not an integer from 0 to 125.

#### Scenario: Working directory outside the workspace
- **WHEN** a verification `cwd` is a symlink, has a symlinked component, or resolves outside the workspace
- **THEN** the controller refuses it and the command never starts

#### Scenario: Executed commands equal the approved commands
- **WHEN** a phase verifies
- **THEN** the commands that run are exactly the trusted ones and the confirmed ones, and an unconfirmed unknown command, or a listed command altered in text or `cwd`, never runs
