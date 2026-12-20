# plan-manifest Specification

## Purpose
The implementation manifest validator checks the manifest of a plan document before /make-plan pushes it and before /implement starts, so that phases are well formed, ordered and free of write conflicts.

## Requirements

### Requirement: Locate the manifest
The system SHALL, for `tld plan validate-manifest PLAN`, read the first fenced yaml block under the `## Implementation manifest` heading when the file name ends in `.md`, and SHALL read any other file as the manifest yaml itself.

#### Scenario: Plan without manifest
- **WHEN** a Markdown plan has no `## Implementation manifest` heading
- **THEN** stderr says the command only runs plans that have a manifest and the exit code is 1

#### Scenario: Missing file or invalid YAML
- **WHEN** the file does not exist, or the manifest is not valid YAML
- **THEN** a `manifest:` message goes to stderr and the exit code is 1

### Requirement: Require and type-check top-level keys
The system SHALL require `plan_slug`, `feature_branch` and a non-empty `phases` list, SHALL reject unknown top-level keys with a message listing the known keys (legacy keys such as `worker_model` with a hint to the replacement), and SHALL require `max_parallel`, `tracking_issue` to be positive integers and `closes` to be a list of positive integers.

#### Scenario: Missing required key
- **WHEN** the manifest has no `feature_branch`
- **THEN** stderr contains `missing required key 'feature_branch'` and the exit code is 1

#### Scenario: Bad tracking issue
- **WHEN** `tracking_issue` is 0 or a non-integer
- **THEN** an error `tracking_issue must be a positive integer` is reported

#### Scenario: Closes repeats the tracking issue
- **WHEN** `closes` contains the `tracking_issue` number
- **THEN** a warning `closes contains tracking_issue` is printed and validation still passes

### Requirement: Check each phase
The system SHALL require each phase to have an `id`, `title`, `brief` and a non-empty `acceptance` list, SHALL reject duplicate ids and unknown phase keys, SHALL accept `complexity` only as S or M, and SHALL accept `worker_level` only as strong, standard or fast.

#### Scenario: Strong level needs a reason
- **WHEN** a phase has `worker_level: strong` and no `worker_level_reason`
- **THEN** an error says strong needs a worker_level_reason

#### Scenario: Fast level needs a small phase
- **WHEN** a phase has `worker_level: fast` and complexity other than S
- **THEN** an error says fast needs complexity S

#### Scenario: Complexity L
- **WHEN** a phase has `complexity: L`
- **THEN** an error says complexity must be S or M and the phase must be split

### Requirement: Check phase dependencies
The system SHALL report a `depends_on` entry that names an unknown phase, a phase that depends on itself, and a dependency cycle, and SHALL stop further checks after reporting a cycle.

#### Scenario: Cycle
- **WHEN** phase a depends on b and b depends on a
- **THEN** an error `dependency cycle:` followed by the path is printed and the exit code is 1

### Requirement: Detect write overlap between parallel phases
The system SHALL report an error when two phases that are not ordered by `depends_on` (directly or transitively) have `touches` entries that could name the same file, and SHALL warn about a phase with no `touches`.

#### Scenario: Overlap
- **WHEN** two independent phases both touch the same file
- **THEN** an error names both phases and both entries and asks for a depends_on edge or a split

#### Scenario: Overlap resolved by dependency
- **WHEN** one phase depends on the other, directly or through a third phase
- **THEN** no overlap error is reported

### Requirement: Protect plan records and protected paths
The system SHALL report an error for a `touches` entry that grants write scope over a plan's `plan.md` or `deviations.md` under the plan directory, and SHALL warn (not fail) for an entry that is, or could name, a protected path of the profile's protect list or the built-in default.

#### Scenario: Plan record touched
- **WHEN** a phase touches the plan file of its own plan
- **THEN** an error says a phase never edits a plan or its deviations file

#### Scenario: Protected path
- **WHEN** a phase touches a protected path
- **THEN** a warning says the phase never edits it, and the exit code is still 0

### Requirement: Fence spec and architecture changes to the last phase
The system SHALL, when `spec_change` or `sysml_change` is set, require its value to be lower-case words joined by hyphens, require the matching profile block when a profile is given, allow only the last phase to touch the fenced paths (`openspec/` for spec, `sysml/` and the architecture documents for sysml), require the last phase to touch them and to depend on every other phase, and warn when the value differs from `plan_slug`.

#### Scenario: Middle phase touches openspec
- **WHEN** `spec_change` is set and a non-last phase touches `openspec/`
- **THEN** an error says only the last phase may

#### Scenario: Sysml path without sysml_change
- **WHEN** a profile has a sysml block, the manifest has no `sysml_change` and a phase touches the architecture paths
- **THEN** an error asks to narrow the touches or set `sysml_change`

### Requirement: Check the profile and the plan ref
The system SHALL, with `--profile`, check that `feature_branch` starts with one of the profile's `git.branch_types`, and SHALL, with `--ref`, accept only the main branch, the manifest's own feature branch or the deprecated `plan/<slug>` branch (which prints a deprecation warning), exiting 1 for any other ref or an empty one.

#### Scenario: Valid manifest
- **WHEN** the manifest has no errors
- **THEN** stdout prints `manifest: OK (<slug>, <n> phases)` and the exit code is 0

#### Scenario: Wrong ref
- **WHEN** `--ref` names a branch that is neither main nor the feature branch
- **THEN** stderr says the plan may only be on main or on its feature branch and the exit code is 1

### Requirement: Manifest version
The system SHALL read the optional top-level `manifest_version` as an integer, treat an absent value as 1, accept 1 and 2, and reject a larger value with a message that names the highest supported version. The keys `edit`, `read` and `verify` of a phase SHALL be accepted only when the manifest version is 2.

#### Scenario: Version 1 plan unchanged
- **WHEN** a manifest has no `manifest_version` and none of the version 2 keys
- **THEN** validation gives the same result as before this change

#### Scenario: Newer manifest version refused
- **WHEN** `manifest_version` is larger than the highest supported version
- **THEN** an error `manifest_version <n> is newer than this tld supports (2)` is reported and the exit code is 1

#### Scenario: Version 2 key in a version 1 plan
- **WHEN** a manifest without `manifest_version: 2` gives a phase an `edit`, `read` or `verify` key
- **THEN** an error says the key needs `manifest_version: 2`

### Requirement: Literal edit and read lists
The system SHALL, in a version 2 manifest, require each entry of a phase's `edit` and `read` lists to be a literal repository path (no wildcard, no non-printable character, no trailing slash, no `..`, not absolute) and every `edit` entry to be named by one of the phase's `touches` entries.

#### Scenario: Edit outside touches
- **WHEN** an `edit` entry is not named by any `touches` entry of its phase
- **THEN** an error `phase '<id>': edit '<path>' is outside touches` is reported

#### Scenario: Non-literal path
- **WHEN** an `edit` or `read` entry contains a wildcard or ends in a slash
- **THEN** an error `phase '<id>': edit '<path>' is not a literal path` (or `read`) is reported

#### Scenario: Overlapping edits without dependency
- **WHEN** two phases without a dependency path between them edit the same file
- **THEN** the existing overlap error names both phases and the exit code is 1

### Requirement: Explicit edit and read lists
The system SHALL require every phase of a version 2 manifest to give an `edit` list and a `read` list, SHALL accept an empty `read` list, and SHALL accept an empty `edit` list only in the retirement phase (the last phase of a plan with `spec_change` or `sysml_change`). It SHALL NOT default either list in version 2.

#### Scenario: Missing edit list
- **WHEN** a version 2 phase has no `edit` key
- **THEN** an error `phase '<id>': manifest_version 2 needs an edit list` is reported

#### Scenario: Missing read list
- **WHEN** a version 2 phase has no `read` key
- **THEN** an error `phase '<id>': manifest_version 2 needs a read list (it may be empty)` is reported

#### Scenario: Empty read list
- **WHEN** a version 2 phase has `read: []`
- **THEN** validation accepts it

### Requirement: Existing read files and read-write hazards
The system SHALL, when a base commit is given, require every `read` entry of a version 2 phase to exist at the base or to be edited by a phase the reading phase depends on, and SHALL warn when two phases without a dependency path between them are such that one reads a path the other edits.

#### Scenario: Missing read file
- **WHEN** a base commit is given and a `read` entry exists neither at the base, nor in the plan's own bundle, nor as an edit of a phase the reading phase depends on
- **THEN** an error `phase '<id>': read '<path>' does not exist at the base commit` is reported

#### Scenario: Read and write hazard
- **WHEN** two phases without a dependency path between them are such that one reads a path the other edits
- **THEN** a warning says the controller will serialize them and validation still passes

### Requirement: Mechanical acceptance
The system SHALL, in a version 2 manifest, require every phase to have a non-empty `verify` list whose entries are mappings with a non-empty single-line `run` command, an optional `cwd` (default `.`) that is a relative literal path inside the repository without `$`, backtick or `~` and an optional integer `expect_exit` from 0 to 125 (default 0), and SHALL reject unknown keys in an entry and the `dispatch` form.

#### Scenario: Missing verify
- **WHEN** a version 2 phase has no `verify` entry
- **THEN** an error `phase '<id>': manifest_version 2 needs at least one verify entry` is reported

#### Scenario: Empty verify command
- **WHEN** a `verify` entry has an empty or whitespace-only `run`
- **THEN** an error `phase '<id>': verify[<i>] needs a non-empty run command` is reported

#### Scenario: Dispatch in a verify entry
- **WHEN** a `verify` entry's `run` starts with `dispatch`
- **THEN** an error `phase '<id>': verify[<i>] must not use dispatch` is reported

#### Scenario: Unsafe working directory
- **WHEN** a `verify` entry has a `cwd` that is absolute or contains `..`
- **THEN** an error `phase '<id>': verify[<i>] cwd must be a relative path inside the repository` is reported

### Requirement: Derive phase scopes
The system SHALL, for `tld plan scopes PLAN [--base REF]`, print a JSON object that maps each phase id to its sorted, unique, literal `edit` and `read` lists. For a version 2 manifest the lists are the phase's own lists. For a version 1 manifest `edit` is the literal `touches` and `read` the literal paths of the `Read first:` line, as before.

#### Scenario: Version 2 explicit lists
- **WHEN** a version 2 phase has an `edit` list narrower than its `touches` and a `Read first:` line
- **THEN** its derived lists are exactly its `edit` and `read` lists

#### Scenario: Literal touches
- **WHEN** a version 1 phase has only literal `touches`
- **THEN** its derived `edit` list equals its `touches` entries, sorted

#### Scenario: Touches with a glob and no edit list
- **WHEN** a version 1 phase has a glob in `touches` and is not the retirement phase of a spec or architecture change
- **THEN** the command fails with `phase '<id>': touches '<entry>' is not a literal path; use --scopes or rewrite the plan as manifest_version 2` and exits 1

#### Scenario: Read first line
- **WHEN** a version 1 phase's brief starts with `Read first:` and names repository files
- **THEN** its derived `read` list holds those files that exist at the base
