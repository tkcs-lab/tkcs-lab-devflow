## ADDED Requirements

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
