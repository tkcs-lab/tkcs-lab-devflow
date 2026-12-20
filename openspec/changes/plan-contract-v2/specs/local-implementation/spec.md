## MODIFIED Requirements

### Requirement: Trusted implementation entry

The controller SHALL accept only a current authenticated local planning approval bound to the repository, exact base, default branch, resolved profile, intended feature branch and plan bundle. It SHALL bind worker edit paths to literal paths inside the approved scopes and apply Phase 4 protections to all imports. Manual-before and phase gates SHALL require explicit attended confirmation. A plan-file approval is accepted only under the requirements Plan-file approval and Start from the approved plan commit.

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
The controller SHALL, when no scope file is given, use the scopes that `tld plan scopes` derives from the approved manifest at the approved base, SHALL apply to them the same checks as to a given scope file, and SHALL refuse a scope file for a plan-file approval unless it equals the derived scopes.

#### Scenario: No scope file
- **WHEN** the controller runs without a scope file for a version 2 plan
- **THEN** each phase receives its derived edit and read lists and an edit outside its `touches` is refused

#### Scenario: Different scope file for a plan-file approval
- **WHEN** a scope file differs from the derived scopes of a plan-file approval
- **THEN** the controller stops before any worker starts

### Requirement: Start from the approved plan commit
The controller SHALL, for a plan-file approval, start the feature branch from a child of the approved plan commit, SHALL refuse a plan commit that adds a file outside the plan and its approved change bundle, SHALL accept an existing remote feature branch only when it equals that plan commit, and SHALL publish by fast-forward from it.

#### Scenario: Remote branch moved
- **WHEN** the remote feature branch no longer equals the approved plan commit
- **THEN** the controller stops without publishing

#### Scenario: Plan commit with an extra file
- **WHEN** the plan commit adds a file outside the plan and its approved change bundle
- **THEN** the controller stops before any worker starts

#### Scenario: Publish from the plan commit
- **WHEN** the remote branch equals the plan commit and the run verifies
- **THEN** the controller pushes a fast-forward of that commit and opens one pull request

### Requirement: Phase verify entries
The controller SHALL run the `verify` entries of a phase after it integrates the phase, SHALL treat an exit code equal to `expect_exit` as a pass and any other exit as a failure, and SHALL never run an unknown command that the operator did not confirm.

#### Scenario: Phase verify entries
- **WHEN** a phase has `verify` entries
- **THEN** a command that exits with a code other than `expect_exit` fails the phase, and an unconfirmed unknown command is never run
